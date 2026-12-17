"""Remove on a collaborative's logo/cover image or a use case's logo did nothing.

Root cause (#361): ``CollaborativeInputPartial`` and ``UseCaseInputPartial``
defaulted ``logo``/``cover_image`` to None, and the update resolvers skipped
None, so an explicit null (the dashboard's Remove) looked the same as "not
sent" and the image stayed.

Fix: the fields default to UNSET, same as ``profilePicture`` in #382. A file
replaces the image, null removes it, leaving the field out keeps it.
"""

import io
import json
from typing import Any, Dict, Optional

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory
from PIL import Image
from strawberry.django.views import GraphQLView

from api.models import Collaborative, UseCase
from api.schema.schema import schema
from api.utils.enums import CollaborativeStatus, UseCaseStatus
from authorization.models import User

UPDATE_COLLABORATIVE = """
mutation ($data: CollaborativeInputPartial!) {
  updateCollaborative(data: $data) { logo { name } coverImage { name } }
}
"""
UPDATE_USE_CASE = """
mutation ($data: UseCaseInputPartial!) {
  updateUseCase(data: $data) { logo { name } }
}
"""


def png(name: str) -> SimpleUploadedFile:
    buffer = io.BytesIO()
    Image.new("RGB", (3, 2)).save(buffer, format="PNG")
    return SimpleUploadedFile(name, buffer.getvalue(), content_type="image/png")


def send(
    user: Any,
    query: str,
    variables: Dict[str, Any],
    upload: Optional[str] = None,
    file: Optional[SimpleUploadedFile] = None,
) -> Dict[str, Any]:
    """Post to the GraphQL view; `upload` is the variable path the file fills."""
    factory = RequestFactory()
    operations = json.dumps({"query": query, "variables": variables})
    if upload:
        request = factory.post(
            "/api/graphql",
            {"operations": operations, "map": json.dumps({"0": [upload]}), "0": file},
        )
    else:
        request = factory.post("/api/graphql", operations, content_type="application/json")
    request.user = user
    request.context = {}
    request.has_activity_consent = True
    view = GraphQLView.as_view(schema=schema, get_context=lambda r, *a, **k: r)
    return json.loads(view(request).content)


@pytest.fixture
def owner(db: None) -> User:
    return User.objects.create(username="owner", keycloak_id="kc-owner")


@pytest.fixture
def collaborative(owner: User) -> Collaborative:
    item = Collaborative.objects.create(
        title="With images", user=owner, status=CollaborativeStatus.DRAFT
    )
    item.logo.save("old-logo.png", png("old-logo.png"))
    item.cover_image.save("old-cover.png", png("old-cover.png"))
    return item


@pytest.fixture
def use_case(owner: User) -> UseCase:
    item = UseCase.objects.create(title="With logo", user=owner, status=UseCaseStatus.DRAFT)
    item.logo.save("old-logo.png", png("old-logo.png"))
    return item


# --------------------------------------------------------------------------- #
# Collaborative logo and cover image
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("field, input_name", [("logo", "logo"), ("cover_image", "coverImage")])
def test_null_removes_a_collaborative_image(
    owner: User, collaborative: Collaborative, field: str, input_name: str
) -> None:
    result = send(
        owner, UPDATE_COLLABORATIVE, {"data": {"id": str(collaborative.id), input_name: None}}
    )

    assert "errors" not in result, result
    assert result["data"]["updateCollaborative"][input_name] is None
    collaborative.refresh_from_db()
    assert not getattr(collaborative, field)
    # Only the image sent as null goes
    other = "cover_image" if field == "logo" else "logo"
    assert getattr(collaborative, other)


def test_leaving_collaborative_images_out_keeps_them(
    owner: User, collaborative: Collaborative
) -> None:
    result = send(
        owner, UPDATE_COLLABORATIVE, {"data": {"id": str(collaborative.id), "title": "Renamed"}}
    )

    assert "errors" not in result, result
    collaborative.refresh_from_db()
    assert collaborative.title == "Renamed"
    assert collaborative.logo and collaborative.cover_image


def test_uploading_replaces_a_collaborative_logo(owner: User, collaborative: Collaborative) -> None:
    old_name = collaborative.logo.name

    result = send(
        owner,
        UPDATE_COLLABORATIVE,
        {"data": {"id": str(collaborative.id), "logo": None}},
        upload="variables.data.logo",
        file=png("new-logo.png"),
    )

    assert "errors" not in result, result
    collaborative.refresh_from_db()
    assert collaborative.logo.name != old_name
    assert collaborative.logo.storage.exists(collaborative.logo.name)


def test_anonymous_cannot_remove_a_collaborative_logo(collaborative: Collaborative) -> None:
    result = send(
        AnonymousUser(), UPDATE_COLLABORATIVE, {"data": {"id": str(collaborative.id), "logo": None}}
    )

    assert result.get("errors")
    collaborative.refresh_from_db()
    assert collaborative.logo


# --------------------------------------------------------------------------- #
# Use case logo
# --------------------------------------------------------------------------- #
def test_null_removes_a_use_case_logo(owner: User, use_case: UseCase) -> None:
    result = send(owner, UPDATE_USE_CASE, {"data": {"id": str(use_case.id), "logo": None}})

    assert "errors" not in result, result
    assert result["data"]["updateUseCase"]["logo"] is None
    use_case.refresh_from_db()
    assert not use_case.logo


def test_leaving_the_use_case_logo_out_keeps_it(owner: User, use_case: UseCase) -> None:
    result = send(owner, UPDATE_USE_CASE, {"data": {"id": str(use_case.id), "title": "Renamed"}})

    assert "errors" not in result, result
    use_case.refresh_from_db()
    assert use_case.title == "Renamed"
    assert use_case.logo


def test_uploading_replaces_a_use_case_logo(owner: User, use_case: UseCase) -> None:
    old_name = use_case.logo.name

    result = send(
        owner,
        UPDATE_USE_CASE,
        {"data": {"id": str(use_case.id), "logo": None}},
        upload="variables.data.logo",
        file=png("new-logo.png"),
    )

    assert "errors" not in result, result
    use_case.refresh_from_db()
    assert use_case.logo.name != old_name
    assert use_case.logo.storage.exists(use_case.logo.name)


def test_anonymous_cannot_remove_a_use_case_logo(use_case: UseCase) -> None:
    result = send(
        AnonymousUser(), UPDATE_USE_CASE, {"data": {"id": str(use_case.id), "logo": None}}
    )

    assert result.get("errors")
    use_case.refresh_from_db()
    assert use_case.logo
