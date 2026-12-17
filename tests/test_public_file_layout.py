"""Public files live at assets/<place>/<slug>/<kind>_<id>.<ext>.

Root cause: each model had its own folder scheme built from names (two organizations
renamed into each other's name shared a folder, collaboratives were filed under use cases,
profile pictures exposed the Keycloak id), and user filenames could be reused for new
content, so nothing could be cached.

Fix: one layout with a new id for each upload. Old files stay readable where they are.
"""

import re
from typing import Any

import pytest
from django.core.files.base import ContentFile

from api.models import (
    Catalog,
    Collaborative,
    DataSpace,
    Organization,
    Publication,
    PublicationBlock,
    UseCase,
)
from api.utils.enums import PublicationBlockType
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
