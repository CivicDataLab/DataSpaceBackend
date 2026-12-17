"""Deleting a record deletes its files from storage.

Root cause: Django keeps a file when its row is deleted, and only publications and
assets cleaned up after themselves. Deleted datasets, use cases, collaboratives,
organizations, charts and users left their files in S3 for good.

Fix: post_delete handlers (api/signals/media_signals.py) remove the files, and the
images the frontend uploaded for the item, once the delete commits.
"""

from typing import Any, Callable
from unittest.mock import patch

import pytest
from django.apps import apps
from django.core.files.base import ContentFile
from django.db import models, transaction

from api.models import (
    Asset,
    Collaborative,
    Dataset,
    Organization,
    PublicationBlock,
    Resource,
    ResourceChartImage,
    ResourceFileDetails,
    UseCase,
)
from api.signals.media_signals import FILE_OWNERS
from api.utils.enums import AssetStatus
from api.utils.storage import private_storage, public_storage
from authorization.models import User

pytestmark = pytest.mark.django_db


def _file(name: str = "a.png") -> ContentFile:
    return ContentFile(b"bytes", name=name)


@pytest.fixture
def owner() -> User:
    return User.objects.create(username="owner", keycloak_id="owner", profile_picture=_file())


@pytest.fixture
def delete(django_capture_on_commit_callbacks: Any) -> Callable[[Any], None]:
    def run(instance: Any) -> None:
        with django_capture_on_commit_callbacks(execute=True):
            instance.delete()

    return run


def _dataset_with_file() -> ResourceFileDetails:
    dataset = Dataset.objects.create(title="Census")
    resource = Resource.objects.create(dataset=dataset, name="population")
    return ResourceFileDetails.objects.create(resource=resource, file=_file("census.csv"))


def _asset(used_in: str, name: str, organization: Any = None) -> Asset:
    return Asset.objects.create(
        used_in=used_in,
        name=name,
        organization=organization,
        file=_file(),
        status=AssetStatus.READY,
    )


def test_every_model_with_files_is_covered() -> None:
    with_files = {
        model
        for model in apps.get_models()
        if any(isinstance(field, models.FileField) for field in model._meta.concrete_fields)
    }
    assert with_files == {*FILE_OWNERS, Asset, PublicationBlock}


def test_dataset_takes_its_files_and_chart_images(delete: Callable[[Any], None]) -> None:
    details = _dataset_with_file()
    dataset = details.resource.dataset
    chart = ResourceChartImage.objects.create(name="c", dataset=dataset, image=_file())
    other = _dataset_with_file()

    delete(dataset)

    assert not private_storage().exists(details.file.name)
    assert not private_storage().exists(chart.image.name)
    assert private_storage().exists(other.file.name)


def test_file_on_the_old_layout_is_removed_too(delete: Callable[[Any], None]) -> None:
    details = _dataset_with_file()
    name = private_storage().save("resources/old-layout.csv", _file())
    ResourceFileDetails.objects.filter(pk=details.pk).update(file=name)

    delete(Dataset.objects.get(pk=details.resource.dataset_id))

    assert not private_storage().exists(name)


def test_collaborative_takes_logo_and_cover(owner: User, delete: Callable[[Any], None]) -> None:
    item = Collaborative.objects.create(
        title="Flood", user=owner, logo=_file(), cover_image=_file()
    )
    delete(item)

    assert not public_storage().exists(item.logo.name)
    assert not public_storage().exists(item.cover_image.name)


def test_use_case_takes_only_its_own_uploaded_images(
    owner: User, delete: Callable[[Any], None]
) -> None:
    item = UseCase.objects.create(title="Old title", user=owner, logo=_file())
    other = UseCase.objects.create(title="Old title", user=owner)
    mine = _asset("USE_CASES", item.url_slug)
    theirs = _asset("USE_CASES", other.url_slug)
    elsewhere = _asset("DATASETS", item.url_slug)
    item.title = "Renamed since the upload"
    item.save()

    delete(item)

    assert set(Asset.objects.all()) == {theirs, elsewhere}
    assert not public_storage().exists(mine.file.name)
    assert not public_storage().exists(item.logo.name)
    assert public_storage().exists(theirs.file.name)


def test_organization_takes_its_use_cases_files_but_not_its_datasets(
    owner: User, delete: Callable[[Any], None]
) -> None:
    org = Organization.objects.create(name="Acme", description="d", logo=_file())
    use_case = UseCase.objects.create(title="U", user=owner, organization=org, logo=_file())
    details = _dataset_with_file()
    Dataset.objects.filter(pk=details.resource.dataset_id).update(organization=org)
    image = _asset("ORGANIZATIONS", "acme", org)
    similar = _asset("ORGANIZATIONS", "not-acme")

    delete(org)

    for name in (org.logo.name, use_case.logo.name, image.file.name):
        assert not public_storage().exists(name)
    assert list(Asset.objects.all()) == [similar]
    # Datasets outlive their organization, so their files must too.
    assert private_storage().exists(details.file.name)


def test_organization_images_follow_the_organization_not_its_name(
    delete: Callable[[Any], None],
) -> None:
    """Images were matched by slug: deleting an organization that took over a renamed
    one's old name deleted the renamed one's images, and its own delete missed them."""
    renamed = Organization.objects.create(name="Acme", description="d")
    image = _asset("ORGANIZATIONS", "acme", renamed)
    dataset_image = _asset("DATASETS", "census-k3x9m2qa7b1z", renamed)
    renamed.name = "Acme Foundation"
    renamed.save()
    newcomer = Organization.objects.create(name="Acme", description="d")

    delete(newcomer)
    assert Asset.objects.filter(pk=image.pk).exists()
    assert public_storage().exists(image.file.name)

    delete(renamed)
    assert list(Asset.objects.all()) == [dataset_image]
    assert not public_storage().exists(image.file.name)


def test_user_takes_their_profile_picture(owner: User, delete: Callable[[Any], None]) -> None:
    delete(owner)
    assert not public_storage().exists(owner.profile_picture.name)


def test_a_file_another_row_still_uses_is_kept(delete: Callable[[Any], None]) -> None:
    first = Organization.objects.create(name="First", description="d", logo=_file())
    Organization.objects.create(name="Second", description="d", logo=first.logo.name)

    delete(first)

    assert public_storage().exists(first.logo.name)


def test_a_storage_error_does_not_fail_the_delete(delete: Callable[[Any], None]) -> None:
    org = Organization.objects.create(name="Acme", description="d", logo=_file())
    with patch.object(public_storage(), "delete", side_effect=OSError("denied")):
        delete(org)
    assert not Organization.objects.filter(pk=org.pk).exists()


@pytest.mark.django_db(transaction=True)
def test_a_rolled_back_delete_keeps_the_file() -> None:
    org = Organization.objects.create(name="Acme", description="d", logo=_file())
    with pytest.raises(RuntimeError):
        with transaction.atomic():
            Organization.objects.get(pk=org.pk).delete()
            raise RuntimeError("boom")
    assert Organization.objects.filter(pk=org.pk).exists()
    assert public_storage().exists(org.logo.name)
