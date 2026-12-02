"""Profile name edits are not undone by the sign-in token (#343).

Root cause: every authenticated request passes the Keycloak token's claims to
`sync_user_from_keycloak`, which copied `given_name`/`family_name` onto the user.
A token keeps the name it was issued with (Keycloak introspection answers with
the token's own claims), so after a profile edit the next request made with a
token from before the edit put the old name back. On dev: `updateUser` set the
first name, one REST request with the same token, and `me` showed the old name.

Fix: names come from Keycloak only while ours are empty (new users, or users
whose name was never set). Everything else is still synced on every request.
"""

import types
from unittest import mock

import pytest
from django.test import RequestFactory

from api.schema.schema import schema
from api.utils.keycloak_utils import keycloak_manager
from authorization.authentication import KeycloakAuthentication
from authorization.models import User

UPDATE = 'mutation { updateUser(input: {firstName: "New", lastName: "Surname"}) { firstName } }'


def claims(given="Old", family="Name", **extra):
    """What `validate_token` returns for a token issued with these names."""
    return {
        "sub": "kc-1",
        "preferred_username": "u1",
        "email": "u1@example.org",
        "given_name": given,
        "family_name": family,
        **extra,
    }


def names(user):
    user.refresh_from_db()
    return (user.first_name, user.last_name)


@pytest.fixture
def user(db):
    return User.objects.create(
        username="u1",
        email="u1@example.org",
        keycloak_id="kc-1",
        first_name="Old",
        last_name="Name",
    )


def rest_request_with(token_claims):
    """One REST request authenticated by a Keycloak token carrying these claims."""
    km = "authorization.authentication.keycloak_manager"
    request = types.SimpleNamespace(META={"HTTP_AUTHORIZATION": "Bearer kc-token"})
    with mock.patch(f"{km}.validate_token", return_value=token_claims), mock.patch(
        f"{km}.get_user_roles", return_value=[]
    ), mock.patch(f"{km}.get_user_organizations", return_value=[]):
        return KeycloakAuthentication().authenticate(request)[0]


def edit_profile(user):
    request = RequestFactory().post("/api/graphql")
    request.user = user
    ctx = types.SimpleNamespace(request=request, user=user, context={}, response=None)
    with mock.patch(
        "authorization.schema.mutation.keycloak_manager.update_user_in_keycloak",
        return_value=True,
    ):
        result = schema.execute_sync(UPDATE, context_value=ctx)
    assert result.errors is None, result.errors


def test_edit_survives_a_request_with_a_token_from_before_the_edit(user):
    edit_profile(user)
    assert names(user) == ("New", "Surname")

    rest_request_with(claims("Old", "Name"))

    assert names(user) == ("New", "Surname")


def test_sync_keeps_existing_names(user):
    keycloak_manager.sync_user_from_keycloak(claims("Other", "Person"), roles=[])

    assert names(user) == ("Old", "Name")


def test_empty_names_are_filled_from_keycloak(user):
    User.objects.filter(id=user.id).update(first_name="", last_name="")

    keycloak_manager.sync_user_from_keycloak(claims("Given", "Family"), roles=[])

    assert names(user) == ("Given", "Family")


def test_new_user_gets_names_from_keycloak(db):
    created = keycloak_manager.sync_user_from_keycloak(claims("Given", "Family"), roles=[])

    assert names(created) == ("Given", "Family")


def test_other_fields_still_sync(user):
    keycloak_manager.sync_user_from_keycloak(
        claims(email="new@example.org", preferred_username="u1-new"), roles=["admin"]
    )

    user.refresh_from_db()
    assert (user.email, user.username, user.is_superuser) == ("new@example.org", "u1-new", True)
