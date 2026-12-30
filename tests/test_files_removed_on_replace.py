"""Replacing or clearing a file deletes the old one, but never a file still in use.

Root cause: assigning a new file to a Django FileField leaves the previous one in
storage, so every changed logo, picture or dataset file stayed in S3 for good.

Fix: saves are compared with the stored row and the old file goes on commit
(api/signals/media_signals.py). ``updateFileResource`` used to save the new file before
checking its type; it now rolls back, so a refused upload can't cost the old file.
"""

import io
import types
from typing import Any, Callable
from unittest.mock import patch

import pytest
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import transaction

from api.models import (
    Collaborative,
    Dataset,
    Organization,
    Resource,
    ResourceFileDetails,
)
from api.schema import resource_schema
from api.utils.storage import private_storage, public_storage
from authorization.models import User
from tests.kit import assert_ok, assert_refused, run_graphql

pytestmark = pytest.mark.django_db

REPLACE = """mutation ($id: UUID!, $file: Upload) {
  updateFileResource(fileResourceInput: {id: $id, file: $file}) {
    ... on TypeResource { id }
    ... on OperationInfo { messages { message } }
  }
}"""


def _file(content: bytes = b"bytes", name: str = "logo.png") -> ContentFile:
    return ContentFile(content, name=name)


@pytest.fixture
def save(django_capture_on_commit_callbacks: Any) -> Callable[..., None]:
    def run(instance: Any, **kwargs: Any) -> None:
        with django_capture_on_commit_callbacks(execute=True):
            instance.save(**kwargs)

    return run


@pytest.fixture
def org() -> Organization:
    return Organization.objects.create(name="Acme", description="d", logo=_file(b"old"))


@pytest.fixture
def details() -> ResourceFileDetails:
    dataset = Dataset.objects.create(title="Census")
    resource = Resource.objects.create(dataset=dataset, name="population")
    return ResourceFileDetails.objects.create(
        resource=resource, file=_file(b"a,b\n1,2\n", "old.csv"), format="CSV"
    )


def test_a_new_logo_removes_the_old_one(org: Organization, save: Callable[..., None]) -> None:
    old = org.logo.name
    org.logo = _file(b"new")
    save(org)

    assert not public_storage().exists(old)
    assert public_storage().exists(org.logo.name)


def test_clearing_a_picture_removes_it(save: Callable[..., None]) -> None:
    user = User.objects.create(username="u", keycloak_id="u", profile_picture=_file())
    old = user.profile_picture.name
    user.profile_picture = None
    save(user)

    assert not public_storage().exists(old)


def test_a_new_cover_leaves_the_logo_alone(save: Callable[..., None]) -> None:
    owner = User.objects.create(username="u", keycloak_id="u")
    item = Collaborative.objects.create(
        title="Flood", user=owner, logo=_file(), cover_image=_file()
    )
    old_cover = item.cover_image.name
    item.cover_image = _file(b"new")
    save(item)

    assert not public_storage().exists(old_cover)
    assert public_storage().exists(item.logo.name)


def test_saving_other_changes_keeps_the_file(org: Organization, save: Callable[..., None]) -> None:
    org.description = "changed"
    save(org)
    assert public_storage().exists(org.logo.name)


def test_a_save_that_skips_the_file_field_keeps_the_file(
    org: Organization, save: Callable[..., None]
) -> None:
    old = org.logo.name
    org.logo = _file(b"not saved")
    save(org, update_fields=["description"])
    assert public_storage().exists(old)


def test_a_rolled_back_replacement_keeps_the_old_file(
    org: Organization, django_capture_on_commit_callbacks: Any
) -> None:
    old = org.logo.name
    with django_capture_on_commit_callbacks(execute=True):
        with pytest.raises(RuntimeError), transaction.atomic():
            org.logo = _file(b"new")
            org.save()
            raise RuntimeError("boom")
    assert public_storage().exists(old)


def test_the_move_command_still_keeps_originals(django_capture_on_commit_callbacks: Any) -> None:
    old = public_storage().save("organizations/Keep/png/logo.png", _file())
    Organization.objects.create(name="Keep", description="d", logo=old)
    with django_capture_on_commit_callbacks(execute=True):
        call_command("move_media_to_new_layout", "--execute", stdout=io.StringIO())
    assert public_storage().exists(old)


class TestReplaceDatasetFile:
    def _replace(self, people: types.SimpleNamespace, resource: Resource, file: Any) -> Any:
        # Indexing needs the data database and is not what is tested here.
        with patch.object(resource_schema, "_create_file_resource_schema"):
            return run_graphql(REPLACE, people.superuser, id=str(resource.id), file=file)

    def test_accepted_file_replaces_the_old_one(
        self,
        people: types.SimpleNamespace,
        details: ResourceFileDetails,
        django_capture_on_commit_callbacks: Any,
    ) -> None:
        old = details.file.name
        with django_capture_on_commit_callbacks(execute=True):
            assert_ok(
                self._replace(
                    people, details.resource, SimpleUploadedFile("new.csv", b"a,b\n3,4\n5,6\n")
                )
            )

        details.refresh_from_db()
        assert details.file.name.endswith("/new.csv")
        assert private_storage().exists(details.file.name)
        assert not private_storage().exists(old)

    def test_refused_file_leaves_the_old_one_in_place(
        self,
        people: types.SimpleNamespace,
        details: ResourceFileDetails,
        django_capture_on_commit_callbacks: Any,
    ) -> None:
        old, sha256 = details.file.name, details.sha256
        bad = SimpleUploadedFile("bad.csv", b"\x7fELF\x02\x01\x01" + b"\x00" * 200)
        with django_capture_on_commit_callbacks(execute=True):
            assert_refused(self._replace(people, details.resource, bad))

        details.refresh_from_db()
        assert (details.file.name, details.sha256) == (old, sha256)
        folder = old.rsplit("/", 1)[0]
        assert private_storage().listdir(folder)[1] == ["old.csv"]  # the refused file is gone

    def test_first_file_for_an_empty_resource(
        self, people: types.SimpleNamespace, django_capture_on_commit_callbacks: Any
    ) -> None:
        dataset = Dataset.objects.create(title="Empty")
        resource = Resource.objects.create(dataset=dataset, name="empty")
        with django_capture_on_commit_callbacks(execute=True):
            assert_ok(
                self._replace(people, resource, SimpleUploadedFile("first.csv", b"a,b\n1,2\n"))
            )
        stored = ResourceFileDetails.objects.get(resource=resource)
        assert private_storage().exists(stored.file.name)
