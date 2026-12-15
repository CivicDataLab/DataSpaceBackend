"""Only callers who can add auditors may look up a user by email.

Root cause: ``GET /api/users/search-by-email/?email=<address>``
(``SearchUserByEmailView``) only required a signed-in account. Any account,
with no role anywhere, could check whether an address is registered and read
that person's id, username, name and picture.

Fix: the route answers only superusers and members whose role can change at
least one organisation, the same right needed to list or add auditors (the
route has no organisation of its own). Everyone else gets 403, whether or not
the address exists. Allowed callers get exactly the answer they got before:
the SDK's ``auditors.search_user_by_email`` and services built on it read it.
"""

from typing import Optional

import pytest
from rest_framework.test import APIRequestFactory, force_authenticate

from api.models import Organization
from api.views.auditor import SearchUserByEmailView
from authorization.models import OrganizationMembership, Role, User

pytestmark = pytest.mark.django_db

URL = "/api/users/search-by-email/"


@pytest.fixture
def target() -> User:
    return User.objects.create(
        username="target-user",
        keycloak_id="kc-target",
        email="target@example.com",
        first_name="Tara",
        last_name="Get",
    )


def make_user(name: str, role: Optional[Role] = None, superuser: bool = False) -> User:
    user = User.objects.create(
        username=name, keycloak_id=f"kc-{name}", email=f"{name}@example.com", is_superuser=superuser
    )
    if role is not None:
        organization = Organization.objects.create(name=f"Org of {name}")
        OrganizationMembership.objects.create(user=user, organization=organization, role=role)
    return user


def role(name: str, can_change: bool) -> Role:
    return Role.objects.create(name=name, can_view=True, can_change=can_change, can_delete=False)


def search(caller: Optional[User], email: str):
    request = APIRequestFactory().get(URL, {"email": email})
    if caller is not None:
        force_authenticate(request, user=caller)
    return SearchUserByEmailView.as_view()(request)


@pytest.mark.parametrize("email", ["target@example.com", "nobody@example.com"])
def test_signed_in_user_without_a_role_is_refused(target: User, email: str) -> None:
    # Same answer whether or not the address exists: nothing to learn.
    response = search(make_user("plain"), email)

    assert response.status_code == 403
    assert "user" not in response.data and "found" not in response.data


def test_role_that_cannot_change_is_refused(target: User) -> None:
    response = search(make_user("viewer", role("viewer", can_change=False)), target.email)

    assert response.status_code == 403


def test_anonymous_is_refused(target: User) -> None:
    response = search(None, target.email)

    assert response.status_code in (401, 403)


@pytest.mark.parametrize("role_name", ["admin", "editor"])
def test_member_who_can_change_an_organisation_gets_the_same_answer(
    target: User, role_name: str
) -> None:
    caller = make_user(role_name, role(role_name, can_change=True))

    response = search(caller, target.email)

    assert response.status_code == 200
    assert response.data == {
        "found": True,
        "user": {
            "id": target.id,
            "username": "target-user",
            "email": "target@example.com",
            "first_name": "Tara",
            "last_name": "Get",
            "profile_picture": None,
        },
    }


def test_superuser_without_membership_is_allowed(target: User) -> None:
    response = search(make_user("root", superuser=True), target.email)

    assert response.status_code == 200
    assert response.data["found"] is True


def test_unknown_email_answer_is_unchanged_for_allowed_callers() -> None:
    caller = make_user("admin", role("admin", can_change=True))

    response = search(caller, "nobody@example.com")

    assert response.status_code == 200
    assert response.data == {
        "found": False,
        "message": "No user found with email nobody@example.com",
    }


def test_missing_email_is_still_400_for_allowed_callers() -> None:
    caller = make_user("admin", role("admin", can_change=True))
    request = APIRequestFactory().get(URL)
    force_authenticate(request, user=caller)

    response = SearchUserByEmailView.as_view()(request)

    assert response.status_code == 400
