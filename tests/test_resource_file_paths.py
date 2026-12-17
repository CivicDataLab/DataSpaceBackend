"""Dataset files are stored per dataset; older flat files keep working.

Root cause: every dataset file went to one flat ``resources/`` folder, so nothing in
storage said which dataset a file belonged to.

Fix: new uploads go to ``resources/<dataset id>/<filename>``. Files already at
``resources/<filename>`` are not moved: the row stores the full name.
"""

from typing import Any

import pytest
from django.core.files.base import ContentFile
from django.test import Client

from api.models import Dataset, Resource, ResourceFileDetails
from api.utils.storage import private_storage

pytestmark = pytest.mark.django_db


@pytest.fixture
def resource() -> Resource:
    dataset = Dataset.objects.create(title="Census")
    return Resource.objects.create(dataset=dataset, name="population", slug="population")


def _folder(resource: Resource) -> str:
    return f"resources/{resource.dataset_id}"


def _old_layout_details(resource: Resource) -> ResourceFileDetails:
    name = private_storage().save("resources/old.csv", ContentFile(b"a,b\n1,2\n"))
    return ResourceFileDetails.objects.create(resource=resource, file=name, format="csv")


def test_new_file_is_grouped_by_dataset(resource: Resource) -> None:
    details = ResourceFileDetails.objects.create(
        resource=resource, file=ContentFile(b"a\n1\n", name="census.csv")
    )

    details.refresh_from_db()
    assert details.file.name == f"{_folder(resource)}/census.csv"
    assert private_storage().exists(details.file.name)


def test_same_filename_in_one_dataset_keeps_both_files(
    resource: Resource, django_capture_on_commit_callbacks: Any
) -> None:
    """A dataset's resources share a folder, so one must not overwrite or delete another's file."""
    other = Resource.objects.create(dataset=resource.dataset, name="households")
    first = ResourceFileDetails.objects.create(
        resource=resource, file=ContentFile(b"first", name="data.csv")
    )
    second = ResourceFileDetails.objects.create(
        resource=other, file=ContentFile(b"second", name="data.csv")
    )
    assert first.file.name != second.file.name

    with django_capture_on_commit_callbacks(execute=True):
        other.delete()

    assert not private_storage().exists(second.file.name)
    with private_storage().open(first.file.name) as stored:
        assert stored.read() == b"first"


def test_a_long_filename_still_fits_the_column(resource: Resource) -> None:
    details = ResourceFileDetails.objects.create(
        resource=resource, file=ContentFile(b"a\n1\n", name="x" * 290 + ".csv")
    )

    assert len(details.file.name) <= 300
    assert details.file.name.startswith(f"{_folder(resource)}/x")
    assert details.file.name.endswith(".csv")


def test_old_layout_file_is_still_read_and_downloaded(client: Client, resource: Resource) -> None:
    details = _old_layout_details(resource)
    details.refresh_from_db()

    response: Any = client.get(f"/api/download/resource/{resource.id}")

    with details.file.open("rb") as stored:
        assert stored.read() == b"a,b\n1,2\n"
    assert response.status_code == 302
    assert response["Location"] == details.file.url


def test_saving_an_old_row_does_not_move_its_file(resource: Resource) -> None:
    details = _old_layout_details(resource)
    old_name = details.file.name

    details.format = "CSV"
    details.save()

    details.refresh_from_db()
    assert details.file.name == old_name


def test_replacing_an_old_file_uses_the_new_layout(resource: Resource) -> None:
    details = _old_layout_details(resource)

    details.file = ContentFile(b"a\n2\n", name="new.csv")
    details.save()

    details.refresh_from_db()
    assert details.file.name == f"{_folder(resource)}/new.csv"
