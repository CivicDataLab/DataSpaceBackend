"""Who may change a member's role in an organisation.

Root cause: `assignOrganizationRole` only checked that the caller's role had
`can_change`. The editor role has it, so an editor could give anyone in the
organisation any role, admin included, and could promote themselves. Adding and
removing members already required an organisation admin.

Fix: `assignOrganizationRole` uses the same `HasOrganizationAdminRole` check as
`addUserToOrganization`/`removeUserFromOrganization` (organisation admin or
superuser) and refuses a change to the caller's own role.
"""

import types

import pytest
from django.contrib.auth.models import AnonymousUser

from api.models import Organization
from api.schema.schema import schema
from authorization.models import OrganizationMembership, Role, User

ASSIGN = """
mutation($input: AssignOrganizationRoleInput!) {
  assignOrganizationRole(input: $input) { success message }
}
"""


def assign(caller, org, user, role):
    ctx = types.SimpleNamespace(
        user=caller,
        context={"organization": org} if org else {},
        request=None,
        response=None,
    )
    return schema.execute_sync(
        ASSIGN,
        variable_values={"input": {"userId": str(user.id), "roleId": str(role.id)}},
        context_value=ctx,
    )


@pytest.fixture
def w(db):
    roles = {
        "admin": Role.objects.create(
            name="admin", can_view=True, can_add=True, can_change=True, can_delete=True
        ),
        "editor": Role.objects.create(name="editor", can_view=True, can_add=True, can_change=True),
        "viewer": Role.objects.create(name="viewer", can_view=True),
    }
    org = Organization.objects.create(name="Org", description="o", slug="org")
    other = Organization.objects.create(name="Other", description="o", slug="other")
    u = {
        n: User.objects.create(username=n, email=f"{n}@example.org", keycloak_id=n)
        for n in ["admin", "editor", "viewer", "outsider"]
    }
    u["superuser"] = User.objects.create(username="su", keycloak_id="su", is_superuser=True)
    for name, role, o in [
        ("admin", "admin", org),
        ("editor", "editor", org),
        ("viewer", "viewer", org),
        ("outsider", "admin", other),
    ]:
        OrganizationMembership.objects.create(user=u[name], organization=o, role=roles[role])
    return types.SimpleNamespace(org=org, other=other, roles=roles, u=u)


def role_of(w, name):
    return OrganizationMembership.objects.get(user=w.u[name], organization=w.org).role.name


def assert_refused(result):
    assert result.errors, "the change should have been refused"
    assert result.data is None or result.data.get("assignOrganizationRole") is None


def test_editor_cannot_make_themselves_admin(w):
    assert_refused(assign(w.u["editor"], w.org, w.u["editor"], w.roles["admin"]))
    assert role_of(w, "editor") == "editor"


def test_editor_cannot_make_someone_else_admin(w):
    assert_refused(assign(w.u["editor"], w.org, w.u["viewer"], w.roles["admin"]))
    assert role_of(w, "viewer") == "viewer"


def test_viewer_cannot_change_roles(w):
    assert_refused(assign(w.u["viewer"], w.org, w.u["editor"], w.roles["viewer"]))
    assert role_of(w, "editor") == "editor"


def test_admin_of_another_organisation_cannot_change_roles(w):
    assert_refused(assign(w.u["outsider"], w.org, w.u["viewer"], w.roles["admin"]))
    assert role_of(w, "viewer") == "viewer"


def test_anonymous_cannot_change_roles(w):
    assert_refused(assign(AnonymousUser(), w.org, w.u["viewer"], w.roles["admin"]))
    assert role_of(w, "viewer") == "viewer"


def test_admin_changes_a_members_role(w):
    result = assign(w.u["admin"], w.org, w.u["viewer"], w.roles["editor"])
    assert result.errors is None
    assert result.data["assignOrganizationRole"]["success"] is True
    assert role_of(w, "viewer") == "editor"


def test_admin_can_demote_an_editor(w):
    result = assign(w.u["admin"], w.org, w.u["editor"], w.roles["viewer"])
    assert result.errors is None
    assert role_of(w, "editor") == "viewer"


def test_admin_cannot_change_their_own_role(w):
    result = assign(w.u["admin"], w.org, w.u["admin"], w.roles["viewer"])
    assert_refused(result)
    assert result.errors[0].message == "You cannot change your own role."
    assert role_of(w, "admin") == "admin"


def test_own_id_written_differently_is_still_the_callers_own_role(w):
    ctx = types.SimpleNamespace(
        user=w.u["admin"], context={"organization": w.org}, request=None, response=None
    )
    result = schema.execute_sync(
        ASSIGN,
        variable_values={
            "input": {"userId": f"0{w.u['admin'].id}", "roleId": str(w.roles["viewer"].id)}
        },
        context_value=ctx,
    )
    assert_refused(result)
    assert result.errors[0].message == "You cannot change your own role."
    assert role_of(w, "admin") == "admin"


def test_id_that_is_not_a_number_gets_a_fixed_message(w):
    ctx = types.SimpleNamespace(
        user=w.u["admin"], context={"organization": w.org}, request=None, response=None
    )
    result = schema.execute_sync(
        ASSIGN,
        variable_values={"input": {"userId": "abc", "roleId": str(w.roles["viewer"].id)}},
        context_value=ctx,
    )
    assert_refused(result)
    assert result.errors[0].message == "Unknown user or role."


def test_superuser_changes_a_members_role(w):
    result = assign(w.u["superuser"], w.org, w.u["viewer"], w.roles["admin"])
    assert result.errors is None
    assert role_of(w, "viewer") == "admin"


def test_superuser_without_organisation_header_is_refused(w):
    result = assign(w.u["superuser"], None, w.u["viewer"], w.roles["admin"])
    assert_refused(result)
    assert result.errors[0].message == "Organization not found."
    assert role_of(w, "viewer") == "viewer"
