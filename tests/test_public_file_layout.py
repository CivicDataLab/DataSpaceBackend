"""Public files live at assets/<place>/<slug>/<kind>_<id>.<ext>, and
move_media_to_new_layout copies files from the older layouts there.

Root cause: each model had its own folder scheme built from names (two organizations
renamed into each other's name shared a folder, collaboratives were filed under use cases,
profile pictures exposed the Keycloak id), and user filenames could be reused for new
content, so nothing could be cached.

Fix: one layout with a new id for each upload. Old files stay readable where they are;
the command copies them, switches the rows and deletes nothing.
"""

import io
import re
import uuid
from typing import Any
from unittest.mock import patch

import pytest
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.core.management.base import CommandError

from api.models import (
    Catalog,
    Collaborative,
    Dataset,
    DataSpace,
    Organization,
    Publication,
    PublicationBlock,
    Resource,
    ResourceFileDetails,
    UseCase,
)
from api.utils.enums import PublicationBlockType
from api.utils.storage import private_storage, public_storage
from authorization.models import User

pytestmark = pytest.mark.django_db

ID = "[0-9a-f]{12}"


def _file(name: str = "My Photo (1).PNG", content: bytes = b"new") -> ContentFile:
    return ContentFile(content, name=name)


def _block(publication: Publication, file: Any) -> PublicationBlock:
    return PublicationBlock.objects.create(
        publication=publication,
        position=1,
        block_type=PublicationBlockType.FILE,
        file=file,
        file_name="Annual Report.pdf",
    )


@pytest.fixture
def owner() -> User:
    return User.objects.create(username="owner", keycloak_id="owner")


class TestNewUploads:
    def test_organization_logo(self) -> None:
        org = Organization.objects.create(name="Civic Data Lab", description="d", logo=_file())
        assert re.fullmatch(f"assets/organizations/{org.slug}/logo_{ID}.png", org.logo.name)

    def test_use_case_logo_uses_the_page_slug(self, owner: User) -> None:
        use_case = UseCase.objects.create(title="FY26-27 Budget", user=owner, logo=_file())
        assert use_case.public_id in use_case.url_slug
        assert re.fullmatch(
            f"assets/use_cases/{use_case.url_slug}/logo_{ID}.png", use_case.logo.name
        )

    def test_collaborative_logo_and_cover_have_their_own_folder(self, owner: User) -> None:
        item = Collaborative.objects.create(
            title="Flood", user=owner, logo=_file(), cover_image=_file()
        )
        folder = f"assets/collaboratives/{item.url_slug}"
        assert re.fullmatch(f"{folder}/logo_{ID}.png", item.logo.name)
        assert re.fullmatch(f"{folder}/cover_{ID}.png", item.cover_image.name)

    def test_publication_file_gets_a_long_unguessable_id(self) -> None:
        publication = Publication.objects.create(title="Report")
        block = _block(publication, _file("Annual Report.pdf"))
        folder = f"assets/publications/{publication.url_slug}"
        assert re.fullmatch(f"{folder}/file_[0-9a-f]{{32}}.pdf", block.file.name)

    def test_profile_picture_does_not_identify_the_user(self) -> None:
        user = User.objects.create(username="asha", keycloak_id="kc-1", profile_picture=_file())
        assert re.fullmatch(f"assets/users/profile_{ID}.png", user.profile_picture.name)

    @pytest.mark.parametrize("model, place", [(DataSpace, "dataspaces"), (Catalog, "catalogs")])
    def test_long_slugs_fit_the_short_logo_columns(self, model: Any, place: str) -> None:
        item = model.objects.create(name="n" * 75, logo=_file("logo.jpeg"))
        assert re.fullmatch(f"assets/{place}/n{{50}}/logo_{ID}.jpeg", item.logo.name)
        assert len(item.logo.name) <= 100

    def test_replacing_a_logo_gives_a_new_url(self) -> None:
        org = Organization.objects.create(name="Acme", description="d", logo=_file("logo.png"))
        first = org.logo.name
        org.logo = _file("logo.png")
        org.save()
        assert org.logo.name != first


class TestMoveMediaToNewLayout:
    @pytest.fixture
    def org(self) -> Organization:
        name = f"organizations/{uuid.uuid4().hex}/png/logo.png"
        public_storage().save(name, ContentFile(b"logo-bytes"))
        return Organization.objects.create(name="Acme", description="d", logo=name)

    @pytest.fixture
    def details(self) -> ResourceFileDetails:
        dataset = Dataset.objects.create(title="Census")
        resource = Resource.objects.create(dataset=dataset, name="population")
        name = private_storage().save(
            f"resources/census-{uuid.uuid4().hex}.csv", ContentFile(b"a\n1\n")
        )
        return ResourceFileDetails.objects.create(resource=resource, file=name, format="CSV")

    def _run(self, *args: str) -> str:
        out = io.StringIO()
        call_command("move_media_to_new_layout", *args, stdout=out)
        return out.getvalue()

    def test_dry_run_changes_nothing(self, org: Organization) -> None:
        old = org.logo.name
        with patch.object(public_storage(), "save") as save:
            output = self._run()

        assert "Dry run: moved=1" in output and old in output
        save.assert_not_called()
        org.refresh_from_db()
        assert org.logo.name == old

    def test_copies_the_file_switches_the_row_and_keeps_the_original(
        self, org: Organization
    ) -> None:
        old = org.logo.name
        output = self._run("--execute")

        org.refresh_from_db()
        assert re.fullmatch(f"assets/organizations/acme/logo_{ID}.png", org.logo.name)
        assert f"{old} -> {org.logo.name}" in output
        with org.logo.open("rb") as moved:
            assert moved.read() == b"logo-bytes"
        assert public_storage().exists(old)

    def test_dataset_file_stays_private_and_keeps_its_name_and_hash(
        self, details: ResourceFileDetails
    ) -> None:
        old, sha256, resource = details.file.name, details.sha256, details.resource
        self._run("--execute")

        details.refresh_from_db()
        filename = old.rsplit("/", 1)[-1]
        assert details.file.name == f"resources/{resource.dataset_id}/{resource.id}/{filename}"
        assert details.sha256 == sha256
        assert private_storage().exists(details.file.name)
        assert not public_storage().exists(details.file.name)

    def test_second_run_moves_nothing(
        self, org: Organization, details: ResourceFileDetails
    ) -> None:
        self._run("--execute")
        assert "Done: already_moved=2" in self._run("--execute")

    def test_missing_file_keeps_its_row(self) -> None:
        org = Organization.objects.create(name="Gone", description="d", logo="organizations/x.png")
        assert "missing=1" in self._run("--execute")
        org.refresh_from_db()
        assert org.logo.name == "organizations/x.png"

    def test_a_file_replaced_during_the_copy_is_kept(self, org: Organization) -> None:
        storage, real_save = public_storage(), public_storage().save
        copies = []

        def save_while_user_replaces(name: str, content: Any, max_length: Any = None) -> str:
            copies.append(real_save(name, content, max_length=max_length))
            Organization.objects.filter(pk=org.pk).update(logo="assets/organizations/acme/new.png")
            return copies[-1]

        with patch.object(storage, "save", side_effect=save_while_user_replaces):
            assert "changed_meanwhile=1" in self._run("--execute")

        org.refresh_from_db()
        assert org.logo.name == "assets/organizations/acme/new.png"
        assert not storage.exists(copies[0])

    def test_a_failed_copy_exits_non_zero_and_keeps_the_row(self, org: Organization) -> None:
        old = org.logo.name
        with patch.object(public_storage(), "save", side_effect=OSError("denied")):
            with pytest.raises(CommandError):
                self._run("--execute")
        org.refresh_from_db()
        assert org.logo.name == old

    def test_only_and_limit_narrow_the_run(
        self, org: Organization, details: ResourceFileDetails
    ) -> None:
        assert "moved=1" in self._run("--only", "organization", "--execute")
        details.refresh_from_db()
        assert details.file.name.count("/") == 1  # still on the old layout
        assert "moved=1" in self._run("--limit", "1")

    def test_unknown_model_is_an_error(self) -> None:
        with pytest.raises(CommandError):
            self._run("--only", "resourcechartimage")
