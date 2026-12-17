"""Fixtures shared by the whole test suite. See tests/README.md."""

import types
from typing import Any

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache

from api.models import Organization
from authorization.models import OrganizationMembership, Role, User

# Callers who must be refused anything that changes `people.org`. Parametrize
# denied-caller tests over these so every new mutation checks the same matrix.
OUTSIDERS = ["anonymous", "stranger", "other_admin"]


@pytest.fixture(autouse=True)
def empty_cache() -> Any:
    """Tests share one in-memory cache; don't let cached search results leak between them."""
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def people(db: Any) -> types.SimpleNamespace:
    """The standard cast for permission tests: one organization and who can touch it.

    - org, other_org: two organizations (slugs "org" and "other-org")
    - roles: {"admin", "editor", "viewer"} with the usual can_* flags
    - admin / editor / viewer: members of `org` with that role
    - other_admin: admin of `other_org` only (the cross-organization case)
    - stranger: signed in, no membership
    - superuser, anonymous
    """
    roles = {
        "admin": Role.objects.create(
            name="admin", can_view=True, can_add=True, can_change=True, can_delete=True
        ),
        "editor": Role.objects.create(name="editor", can_view=True, can_add=True, can_change=True),
        "viewer": Role.objects.create(name="viewer", can_view=True),
    }
    org = Organization.objects.create(name="Org", description="o", slug="org")
    other_org = Organization.objects.create(name="Other Org", description="o", slug="other-org")

    def user(name: str, **fields: Any) -> User:
        return User.objects.create(
            username=name, email=f"{name}@example.org", keycloak_id=name, **fields
        )

    cast = types.SimpleNamespace(
        org=org,
        other_org=other_org,
        roles=roles,
        admin=user("admin"),
        editor=user("editor"),
        viewer=user("viewer"),
        other_admin=user("other_admin"),
        stranger=user("stranger"),
        superuser=user("superuser", is_superuser=True),
        anonymous=AnonymousUser(),
    )
    for member, organization, role in [
        (cast.admin, org, "admin"),
        (cast.editor, org, "editor"),
        (cast.viewer, org, "viewer"),
        (cast.other_admin, other_org, "admin"),
    ]:
        OrganizationMembership.objects.create(
            user=member, organization=organization, role=roles[role]
        )
    return cast
