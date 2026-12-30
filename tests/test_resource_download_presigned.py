"""Dataset file downloads go through a presigned S3 URL, not through the app.

Root cause: ``/api/download/resource/<id>`` streamed the file with
``FileResponse(file.open("rb"))``. Every byte of a dataset went S3 -> app
worker -> client, so a large download tied up a worker for its whole length
and paid for the transfer twice.

Fix: the view redirects (302) to a short-lived presigned URL for the private
object. The filename is signed into the URL as ``ResponseContentDisposition``
so the browser still saves it under its own name. The redirect is ``no-store``
because the URL expires and every request counts as a download. Chart images
are small and still stream.
"""

from urllib.parse import parse_qs, urlparse

import pytest
from django.core.files.base import ContentFile
from django.test import Client
from storages.backends.s3 import S3Storage

from api.models import Dataset, Resource, ResourceFileDetails
from api.utils.storage import attachment_url
from DataSpace import settings as project_settings

FAKE_KEYS = {"access_key": "AKIAEXAMPLEKEY000000", "secret_key": "not-a-real-secret"}


@pytest.fixture
def resource_with_file() -> Resource:
    dataset = Dataset.objects.create(title="Big data")
    resource = Resource.objects.create(dataset=dataset, name="census", slug="census")
    ResourceFileDetails.objects.create(
        resource=resource, file=ContentFile(b"a,b\n1,2\n", name="census.csv")
    )
    return resource


@pytest.mark.django_db
class TestResourceDownloadRedirect:
    def test_redirects_to_the_storage_url_without_caching(
        self, client: Client, resource_with_file: Resource
    ) -> None:
        response = client.get(f"/api/download/resource/{resource_with_file.id}")

        assert response.status_code == 302
        assert response["Location"] == resource_with_file.resourcefiledetails.file.url
        assert response["Cache-Control"] == "no-store"

    def test_counts_the_download(self, client: Client, resource_with_file: Resource) -> None:
        client.get(f"/api/download/resource/{resource_with_file.id}")

        resource_with_file.refresh_from_db()
        assert resource_with_file.download_count == 1

    def test_resource_without_a_file_is_404(self, client: Client) -> None:
        dataset = Dataset.objects.create(title="Empty")
        resource = Resource.objects.create(dataset=dataset, name="empty", slug="empty")

        response = client.get(f"/api/download/resource/{resource.id}")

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
