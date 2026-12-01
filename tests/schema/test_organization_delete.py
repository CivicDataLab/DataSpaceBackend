"""Organization admins can delete their own organization (#342).

Root cause: `deleteOrganization` compared the membership's `role` (a foreign key
to `Role`) with the string "admin". A `Role` object never equals a string, so
every caller who was not a superuser was refused, including the organization's
own admins.

Fix: compare the role's name, `user_org.role.name != "admin"`.
"""

import types

import pytest
from django.test import RequestFactory

from api.models import Organization
from api.schema.schema import schema
from authorization.models import OrganizationMembership, Role, User

DELETE = "mutation ($id: String!) { deleteOrganization(organizationId: $id) }"
REFUSED = "You don't have permission to delete this organization"


def run(user, org_id):
    request = RequestFactory().post("/api/graphql")
    request.user = user
    request.context = {}
    ctx = types.SimpleNamespace(request=request, user=user, context={}, response=None)
    return schema.execute_sync(DELETE, variable_values={"id": str(org_id)}, context_value=ctx)


@pytest.fixture
def world(db):
    def role(name, delete):
        return Role.objects.create(
            name=name, can_view=True, can_add=True, can_change=True, can_delete=delete
        )

    admin_role, owner_role, editor_role = (
        role("admin", True),
        role("owner", True),
        role("editor", False),
    )
    org = Organization.objects.create(name="Org A", description="a")
    other = Organization.objects.create(name="Org B", description="b")

    def member(name, organization, r):
        user = User.objects.create(username=name, keycloak_id=name)
        OrganizationMembership.objects.create(user=user, organization=organization, role=r)
        return user

    return types.SimpleNamespace(
        org=org,
        admin=member("admin", org, admin_role),
        owner=member("owner", org, owner_role),
        editor=member("editor", org, editor_role),
        other_admin=member("other_admin", other, admin_role),
        superuser=User.objects.create(username="su", keycloak_id="su", is_superuser=True),
    )


def test_admin_deletes_own_organization(world):
    result = run(world.admin, world.org.id)

    assert result.errors is None
    assert result.data == {"deleteOrganization": True}
    assert not Organization.objects.filter(id=world.org.id).exists()


def test_superuser_deletes_any_organization(world):
    result = run(world.superuser, world.org.id)

    assert result.errors is None
    assert not Organization.objects.filter(id=world.org.id).exists()


@pytest.mark.parametrize("who", ["owner", "editor", "other_admin"])
def test_others_are_refused(world, who):
    result = run(getattr(world, who), world.org.id)

    assert result.errors, result.data
    assert Organization.objects.filter(id=world.org.id).exists()


def test_owner_gets_the_resolver_message(world):
    # Owner passes the can_delete permission class; the resolver keeps delete for admins.
    result = run(world.owner, world.org.id)

    assert result.errors[0].message == REFUSED
