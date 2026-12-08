"""Dataset file downloads need a login and hand out a presigned S3 URL.

Root cause: ``/api/download/resource/<id>`` streamed the file with
``FileResponse(file.open("rb"))``, so every byte went S3 -> app worker ->
client. Moving to a 302 to a presigned URL fixed that, but the endpoint still
took anonymous calls: anyone with a resource id got a fresh signed URL, so the
5-minute expiry only limited how long a copied S3 link worked.

Fix: the endpoint answers 401 without a Keycloak token, checked before the
lookup so ids can't be probed. A signed-in caller gets JSON ``{url, filename}``
rather than a redirect: the token travels in the Authorization header, so
clients call with fetch(), and a followed redirect would buffer the whole file
in JS. The client navigates to ``url`` and the browser downloads from S3. The
filename is signed in as ``ResponseContentDisposition``; the response is
``no-store`` because the URL expires and every call counts as a download.
Chart images are small and still stream.
"""

import json
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import pytest
from asgiref.sync import async_to_sync
from django.core.files.base import ContentFile
from django.http.response import HttpResponseBase
from django.test import Client, RequestFactory
from storages.backends.s3 import S3Storage

from api.models import Dataset, Resource, ResourceFileDetails
from api.utils.enums import DataType
from api.utils.storage import attachment_url
from api.views.download_view import download
from authorization.models import User
from DataSpace import settings as project_settings

FAKE_KEYS = {"access_key": "AKIAEXAMPLEKEY000000", "secret_key": "not-a-real-secret"}
UNKNOWN_UUID = "00000000-0000-4000-8000-000000000000"


@pytest.fixture
def resource_with_file() -> Resource:
    dataset = Dataset.objects.create(title="Big data")
    resource = Resource.objects.create(dataset=dataset, name="census", slug="census")
    ResourceFileDetails.objects.create(
        resource=resource, file=ContentFile(b"a,b\n1,2\n", name="census.csv")
    )
    return resource


def _signed_in_get(resource_id: object) -> HttpResponseBase:
    # Call the view as a Keycloak-authenticated request would reach it: the
    # middleware (dropped in test settings) leaves a real User on request.user.
    request = RequestFactory().get(f"/api/download/resource/{resource_id}")
    request.user = User.objects.create(username="reader", keycloak_id="reader")
    return async_to_sync(download)(request, "resource", resource_id)


@pytest.mark.django_db
class TestAnonymousDownloadIsRefused:
    def test_existing_resource_is_401_and_not_counted(
        self, client: Client, resource_with_file: Resource
    ) -> None:
        response = client.get(f"/api/download/resource/{resource_with_file.id}")

        assert response.status_code == 401
        assert "url" not in response.json()
        resource_with_file.refresh_from_db()
        assert resource_with_file.download_count == 0

    def test_unknown_id_is_also_401(self, client: Client) -> None:
        # Same answer as for a real id, so anonymous callers learn nothing.
        response = client.get(f"/api/download/resource/{UNKNOWN_UUID}")

        assert response.status_code == 401


@pytest.mark.django_db
class TestSignedInDownload:
    def test_returns_the_storage_url_and_filename_uncached(
        self, resource_with_file: Resource
    ) -> None:
        response = _signed_in_get(resource_with_file.id)

        assert response.status_code == 200
        assert json.loads(response.content) == {
            "url": resource_with_file.resourcefiledetails.file.url,
            # In-memory storage outlives each test, so the stored name may carry a suffix.
            "filename": resource_with_file.resourcefiledetails.file.name.split("/")[-1],
        }
        assert response["Cache-Control"] == "no-store"

    def test_counts_the_download(self, resource_with_file: Resource) -> None:
        _signed_in_get(resource_with_file.id)

        resource_with_file.refresh_from_db()
        assert resource_with_file.download_count == 1

    def test_records_the_download_in_the_activity_feed(self, resource_with_file: Resource) -> None:
        # _track_download used asyncio.create_task() from a thread with no event
        # loop: once callers had to sign in, every download answered 500.
        with patch("api.activities.resource.track_resource_downloaded") as track:
            response = _signed_in_get(resource_with_file.id)

        assert response.status_code == 200
        track.assert_called_once()
        assert track.call_args.args[1] == resource_with_file

    def test_external_resource_returns_its_source_url(self) -> None:
        dataset = Dataset.objects.create(title="Linked")
        resource = Resource.objects.create(
            dataset=dataset,
            name="hf",
            slug="hf",
            type=DataType.EXTERNAL,
            url="https://huggingface.co/datasets/x/y",
        )

        response = _signed_in_get(resource.id)

        assert response.status_code == 200
        assert json.loads(response.content) == {
            "url": "https://huggingface.co/datasets/x/y",
            "filename": None,
        }

    def test_resource_without_a_file_is_404(self) -> None:
        dataset = Dataset.objects.create(title="Empty")
        resource = Resource.objects.create(dataset=dataset, name="empty", slug="empty")

        response = _signed_in_get(resource.id)

        assert response.status_code == 404

    def test_unknown_id_is_404(self) -> None:
        response = _signed_in_get(UNKNOWN_UUID)

        assert response.status_code == 404


class TestAttachmentUrl:
    def _private_s3_file(self, name: str) -> ResourceFileDetails:
        # Presigning is a local operation; no request reaches AWS.
        storage = S3Storage(**{**project_settings._S3_PRIVATE_OPTIONS, **FAKE_KEYS})
        details = ResourceFileDetails(file=name)
        details.file.storage = storage
        return details

    def test_private_file_gets_a_presigned_url_that_names_the_download(self) -> None:
        details = self._private_s3_file("resources/census.csv")

        url = attachment_url(details.file, "census.csv")

        query = parse_qs(urlparse(url).query)
        assert f"/{project_settings.STORAGE_ENV}/private/resources/census.csv" in url
        assert "X-Amz-Signature" in query
        assert query["X-Amz-Expires"] == ["300"]
        assert query["response-content-disposition"] == ['attachment; filename="census.csv"']

    def test_non_ascii_filename_is_encoded(self) -> None:
        details = self._private_s3_file("resources/données.csv")

        url = attachment_url(details.file, "données.csv")

        disposition = parse_qs(urlparse(url).query)["response-content-disposition"][0]
        assert disposition == "attachment; filename*=utf-8''donn%C3%A9es.csv"
