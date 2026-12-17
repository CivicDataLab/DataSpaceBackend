"""Replacing an organization logo failed, and a profile picture could not be removed.

Root causes (DataSpaceFrontend#578):
- `updateOrganization` copied the input values into the activity record, so an
  uploaded logo reached a JSON column and the mutation answered "Object of type
  InMemoryUploadedFile is not JSON serializable" for anyone with activity
  tracking on.
- `updateUser` skipped a null `profilePicture`, so "remove" looked the same as
  "not sent".

Fix: the activity records which fields changed, not their values, and an explicit
null clears the profile picture while leaving it out keeps it.
"""

import io
import json
from typing import Any, Dict, Optional

import pytest
from actstream.models import Action
from django.contrib.auth.models import AnonymousUser
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory
from PIL import Image
from strawberry.django.views import GraphQLView

from api.models import Organization
from api.schema.schema import schema
from authorization.models import User

UPDATE_ORG = """
mutation ($input: OrganizationInputPartial!) {
  updateOrganization(input: $input) {
    ... on TypeOrganization { logo { name } }
    ... on OperationInfo { messages { message } }
  }
}
"""
UPDATE_USER = """
mutation ($input: UpdateUserInput!) {
  updateUser(input: $input) { profilePicture { name } }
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
def superuser(db: None) -> User:
    return User.objects.create(username="su", keycloak_id="su", is_superuser=True)


@pytest.fixture
def user_with_picture(db: None) -> User:
    user = User.objects.create(username="u1", keycloak_id="kc-1")
    user.profile_picture.save("old.png", png("old.png"))
    return user


def test_replacing_a_logo_succeeds_with_activity_tracking_on(superuser: User) -> None:
    org = Organization.objects.create(name="Org", description="o", organization_types="NGO")
    org.logo.save("old.png", png("old.png"))
    old_name = org.logo.name

    # The dashboard sends the organization type along with the new logo
    result = send(
        superuser,
        UPDATE_ORG,
        {"input": {"id": str(org.id), "organizationTypes": "NGO", "logo": None}},
        upload="variables.input.logo",
        file=png("new.png"),
    )

    assert "errors" not in result, result
    org.refresh_from_db()
    assert org.logo.name != old_name
    assert org.logo.storage.exists(org.logo.name)
    action = Action.objects.get(verb="updated")
    assert action.data["data"]["updated_fields"] == {"logo": True, "organization_types": True}


def test_null_removes_the_profile_picture(user_with_picture: User) -> None:
    result = send(user_with_picture, UPDATE_USER, {"input": {"profilePicture": None}})

    assert result == {"data": {"updateUser": {"profilePicture": None}}}
    user_with_picture.refresh_from_db()
    assert not user_with_picture.profile_picture


def test_leaving_the_profile_picture_out_keeps_it(user_with_picture: User) -> None:
    saved = user_with_picture.profile_picture.name

    result = send(user_with_picture, UPDATE_USER, {"input": {"bio": "Hello"}})

    assert "errors" not in result, result
    user_with_picture.refresh_from_db()
    assert user_with_picture.profile_picture.name == saved


def test_uploading_replaces_the_profile_picture(user_with_picture: User) -> None:
    old_name = user_with_picture.profile_picture.name

    result = send(
        user_with_picture,
        UPDATE_USER,
        {"input": {"profilePicture": None}},
        upload="variables.input.profilePicture",
        file=png("new.png"),
    )

    assert "errors" not in result, result
    user_with_picture.refresh_from_db()
    picture = user_with_picture.profile_picture
    assert picture.name != old_name
    assert picture.storage.exists(picture.name)


def test_anonymous_cannot_remove_a_profile_picture(user_with_picture: User) -> None:
    result = send(AnonymousUser(), UPDATE_USER, {"input": {"profilePicture": None}})

    assert result["errors"]
    user_with_picture.refresh_from_db()
    assert user_with_picture.profile_picture
