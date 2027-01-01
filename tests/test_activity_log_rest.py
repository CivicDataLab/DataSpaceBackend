"""Downloads, and the auditor routes members change the organisation through."""

import json
from datetime import timedelta
from typing import Any
from unittest import mock

import pytest
from django.http import HttpResponseRedirect
from django.test import Client, RequestFactory
from django.utils import timezone

from api.models import Dataset, OrgActivity, Resource
from api.views.download_view import _as_link, get_chart_image_response, log_chart_download
from authorization.models import Role
from tests import activity_kit
from tests import review_kit as kit
from tests.test_resource_download_presigned import resource_with_file  # noqa: F401


@pytest.fixture(autouse=True)
def log_on(settings: Any) -> None:
    settings.ORG_ACTIVITY_LOG_ENABLED = True


@pytest.fixture
def resource(people: Any, resource_with_file: Resource) -> Resource:  # noqa: F811
    Dataset.objects.filter(pk=resource_with_file.dataset_id).update(organization=people.org)
    return resource_with_file


def download(resource: Resource, user: Any = None) -> None:
    client = Client()
    if user:
        client.force_login(user)
    response = client.get(f"/api/download/resource/{resource.id}")
    assert response.status_code == 302, response.content


def test_a_member_is_named(people: Any, resource: Resource) -> None:
    download(resource, people.viewer)

    (row,) = activity_kit.rows()
    assert (row.action, row.item_type, row.item_id) == (
        "DOWNLOAD",
        "DATASET",
        str(resource.dataset_id),
    )
    assert (row.actor, row.actor_name, row.organization) == (people.viewer, "viewer", people.org)


@pytest.mark.parametrize("who", [None, "stranger", "other_admin", "superuser"])
def test_anyone_else_is_not_named(people: Any, resource: Resource, who: Any) -> None:
    download(resource, who and getattr(people, who))

    (row,) = activity_kit.rows()
    assert (row.actor, row.actor_name) == (None, "Outside the organisation")


def test_outsiders_are_one_row_per_day(people: Any, resource: Resource) -> None:
    download(resource)
    download(resource, people.stranger)
    (row,) = activity_kit.rows()
    assert row.count == 2

    OrgActivity.objects.update(created_at=timezone.now() - timedelta(days=1))
    download(resource)

    assert [row.count for row in activity_kit.rows()] == [2, 1]


@pytest.mark.parametrize("who", [None, "viewer"])
@pytest.mark.parametrize("method", ["create", "save"])
def test_a_download_survives_a_logging_failure(
    people: Any, resource: Resource, who: Any, method: str
) -> None:
    target = OrgActivity.objects if method == "create" else OrgActivity
    with mock.patch.object(target, method, side_effect=RuntimeError("boom")):
        download(resource, who and getattr(people, who))

    resource.refresh_from_db()
    assert resource.download_count == 1


def test_a_download_survives_an_activity_stream_failure(people: Any, resource: Resource) -> None:
    tracker = "api.activities.resource.track_resource_downloaded"
    with mock.patch(tracker, side_effect=RuntimeError("boom")):
        download(resource, people.viewer)


def test_flag_off(people: Any, resource: Resource, settings: Any) -> None:
    settings.ORG_ACTIVITY_LOG_ENABLED = False

    download(resource, people.viewer)

    assert activity_kit.rows() == []


def test_chart_and_chart_image(people: Any) -> None:
    image = kit.make("chart_image", people.admin, people.org)
    image.image = "charts/a.png"
    image.save()
    chart = kit.make("chart", people.admin, people.org)
    request = RequestFactory().get("/")
    request.user = people.admin

    # The async wrappers' plain functions, so the test stays on one database connection
    with mock.patch("django.db.models.fields.files.FieldFile.open", return_value=iter([b"x"])):
        get_chart_image_response.func(image, request)
    log_chart_download.func(chart, request)

    assert [(row.item_type, row.item_id) for row in activity_kit.rows()] == [
        ("CHART_IMAGE", str(image.pk)),
        ("CHART", str(chart.pk)),
    ]


def test_a_chart_image_shown_on_a_page_is_not_a_download(people: Any) -> None:
    image = kit.make("chart_image", people.admin, people.org)
    image.image = "charts/a.png"
    image.save()
    request = RequestFactory().get("/", HTTP_SEC_FETCH_DEST="image")
    request.user = people.admin

    with mock.patch("django.db.models.fields.files.FieldFile.open", return_value=iter([b"x"])):
        get_chart_image_response.func(image, request)

    assert activity_kit.rows() == []


def test_metadata_export(people: Any) -> None:
    dataset = kit._dataset(people.admin, people.org, "PUBLISHED")
    url = f"/api/datasets/{dataset.pk}/export/"

    assert Client().get(url).status_code == 200
    assert Client().get(url, {"report": "1"}).status_code == 200  # a preview
    assert Client().get(url, {"standard": "nope"}).status_code == 400

    (row,) = activity_kit.rows()
    assert (row.action, row.item_id, row.count) == ("DOWNLOAD", str(dataset.pk), 1)


def test_publication_file(people: Any, settings: Any) -> None:
    publication = kit.make("publication", people.admin, people.org, live=True)
    from django.core.files.base import ContentFile

    from api.models import PublicationBlock

    block = PublicationBlock.objects.create(
        publication=publication,
        block_type="FILE",
        file=ContentFile(b"%PDF-1.4", name="a.pdf"),
        youtube_url=None,
    )

    response = Client().get(f"/api/publications/blocks/{block.pk}/download/")

    assert response.status_code == 200
    assert [(row.item_type, row.item_id) for row in activity_kit.rows()] == [
        ("PUBLICATION", str(publication.pk))
    ]


def test_auditor_added_and_removed(people: Any) -> None:
    Role.objects.create(name="auditor", can_view=True)
    client = Client()
    client.force_login(people.admin)
    url = f"/api/organizations/{people.org.pk}/auditors/"

    added = client.post(url, {"user_id": people.stranger.pk}, content_type="application/json")
    removed = client.delete(url, {"user_id": people.stranger.pk}, content_type="application/json")
    refused = client.post(url, {"user_id": people.admin.pk}, content_type="application/json")

    assert (added.status_code, removed.status_code, refused.status_code) == (201, 200, 400)
    assert [(row.action, row.item_type, row.item_id) for row in activity_kit.rows()] == [
        ("MEMBER_ADD", "MEMBER", str(people.stranger.pk)),
        ("MEMBER_REMOVE", "MEMBER", str(people.stranger.pk)),
    ]


@pytest.mark.parametrize("query,status", [("", 302), ("?link=1", 200)])
def test_a_caller_can_ask_for_the_download_link(query: str, status: int) -> None:
    redirect = HttpResponseRedirect("https://storage.example/file.csv")

    response = _as_link(redirect, RequestFactory().get(f"/{query}"))

    assert response.status_code == status
    if query:
        assert json.loads(response.content) == {"url": "https://storage.example/file.csv"}
