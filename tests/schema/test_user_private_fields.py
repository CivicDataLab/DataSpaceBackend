"""Who can read a user's email address and other private profile fields.

Root cause: `user(id|username)` had no check and returned every field of any
user to anyone, and the same `TypeUser` is returned by `userById` (public
publisher page), by every published dataset, use case and collaborative
(`user`, `contributors`) and by `getPublishers`. User ids are sequential and
login names are often email addresses, so anyone could walk the ids and collect
every email address, last login and organisation membership. `fullName` fell
back to the login name, so it leaked the address too.

Fix: `api/utils/user_privacy.py` + resolvers on `TypeUser`. `email`, an
email-shaped `username` and `lastLogin` are only for the user, superusers and
members of a shared organisation whose role can view it; others get "" / null,
`fullName` falls back to the part before "@", and `organizationMemberships`
lists only organisations the caller may list (all for the user and superusers).
`user(id|username)` answers only for the caller's own account (superusers: any),
so it no longer tells whether an address has an account. Public profile fields
(name, picture, bio, links, location) stay public.
"""

import types

import pytest
from django.contrib.auth.models import AnonymousUser
from django.utils import timezone

from api.models import Dataset, Organization
from api.schema.schema import schema
from authorization.models import OrganizationMembership, Role, User

FIELDS = (
    "id username email lastLogin fullName bio organizationMemberships { organization { name } }"
)


def run(caller, query, org=None, **variables):
    ctx = types.SimpleNamespace(
        user=caller, context={"organization": org} if org else {}, request=None, response=None
    )
    return schema.execute_sync(query, variable_values=variables, context_value=ctx)


def user_by_id(caller, target):
    result = run(
        caller, f"query($id: ID!) {{ userById(userId: $id) {{ {FIELDS} }} }}", id=target.id
    )
    assert result.errors is None, result.errors
    return result.data["userById"]


def user_query(caller, **arg):
    ((name, value),) = arg.items()
    kind = "ID" if name == "id" else "String"
    result = run(caller, f"query($v: {kind}) {{ user({name}: $v) {{ {FIELDS} }} }}", v=str(value))
    assert result.errors is None, result.errors
    return result.data["user"]


@pytest.fixture
def w(db):
    viewer = Role.objects.create(name="viewer", can_view=True)
    no_view = Role.objects.create(name="guest", can_view=False)
    org = Organization.objects.create(name="Org", description="o", slug="org")
    other = Organization.objects.create(name="Other", description="o", slug="other")
    third = Organization.objects.create(name="Third", description="o", slug="third")
    alice = User.objects.create(
        username="alice@example.org",
        email="alice@example.org",
        keycloak_id="alice",
        bio="Researcher",
        last_login=timezone.now(),
    )
    u = types.SimpleNamespace(
        alice=alice,
        colleague=User.objects.create(username="col", email="col@example.org", keycloak_id="col"),
        guest=User.objects.create(username="guest", email="g@example.org", keycloak_id="guest"),
        outsider=User.objects.create(username="out", email="o@example.org", keycloak_id="out"),
        superuser=User.objects.create(username="su", keycloak_id="su", is_superuser=True),
    )
    for user, organization, role in [
        (alice, org, viewer),
        (alice, third, viewer),
        (u.colleague, org, viewer),
        (u.guest, org, no_view),
        (u.outsider, other, viewer),
    ]:
        OrganizationMembership.objects.create(user=user, organization=organization, role=role)
    return types.SimpleNamespace(org=org, other=other, third=third, u=u)


def assert_private_hidden(row):
    assert row["email"] == ""
    assert row["username"] == ""
    assert row["lastLogin"] is None
    assert row["organizationMemberships"] == []
    assert row["fullName"] == "alice"  # never the address itself
    assert row["bio"] == "Researcher"  # public profile stays public


# --- user(id | username) ----------------------------------------------------


def test_user_query_answers_nobody_anonymous(w):
    assert user_query(AnonymousUser(), id=w.u.alice.id) is None
    assert user_query(AnonymousUser(), username="alice@example.org") is None


def test_user_query_does_not_tell_others_whether_an_address_has_an_account(w):
    assert user_query(w.u.outsider, id=w.u.alice.id) is None
    assert user_query(w.u.outsider, username="alice@example.org") is None
    assert user_query(w.u.outsider, username="nobody@example.org") is None


def test_user_query_returns_the_callers_own_account(w):
    row = user_query(w.u.alice, id=w.u.alice.id)
    assert row["email"] == "alice@example.org"
    assert row["username"] == "alice@example.org"
    assert row["lastLogin"] is not None


def test_user_query_returns_anyone_for_a_superuser(w):
    assert user_query(w.u.superuser, username="alice@example.org")["email"] == "alice@example.org"


# --- the same type everywhere else (userById is the public publisher page) --


def test_anonymous_gets_only_the_public_profile(w):
    assert_private_hidden(user_by_id(AnonymousUser(), w.u.alice))


def test_member_of_another_organisation_gets_only_the_public_profile(w):
    assert_private_hidden(user_by_id(w.u.outsider, w.u.alice))


def test_member_whose_role_cannot_view_gets_only_the_public_profile(w):
    assert_private_hidden(user_by_id(w.u.guest, w.u.alice))


def test_colleague_sees_email_and_only_shared_memberships(w):
    row = user_by_id(w.u.colleague, w.u.alice)
    assert row["email"] == "alice@example.org"
    assert row["username"] == "alice@example.org"
    assert row["lastLogin"] is not None
    assert [m["organization"]["name"] for m in row["organizationMemberships"]] == ["Org"]


def test_user_and_superuser_see_every_membership(w):
    for caller in (w.u.alice, w.u.superuser):
        row = user_by_id(caller, w.u.alice)
        assert row["email"] == "alice@example.org"
        names = sorted(m["organization"]["name"] for m in row["organizationMemberships"])
        assert names == ["Org", "Third"]


def test_a_login_name_that_is_not_an_address_stays_public(w):
    row = user_by_id(AnonymousUser(), w.u.colleague)
    assert row["username"] == "col"
    assert row["fullName"] == "col"
    assert row["email"] == ""


def test_published_dataset_does_not_show_its_creators_email(w):
    dataset = Dataset.objects.create(
        title="Rain", slug="rain", description="d", status="PUBLISHED", user=w.u.alice
    )
    result = run(
        AnonymousUser(),
        "query($id: UUID!) { getDataset(datasetId: $id) { user { email username fullName } } }",
        id=str(dataset.id),
    )
    assert result.errors is None, result.errors
    assert result.data["getDataset"]["user"] == {"email": "", "username": "", "fullName": "alice"}


def test_organisation_member_list_keeps_emails_for_its_members(w):
    query = """{ userByOrganization {
        username email organizationMemberships { organization { name } }
    } }"""
    result = run(w.u.colleague, query, org=w.org)
    assert result.errors is None, result.errors
    rows = {row["username"]: row for row in result.data["userByOrganization"]}
    assert rows["alice@example.org"]["email"] == "alice@example.org"
    assert rows["guest"]["email"] == "g@example.org"
    assert [
        m["organization"]["name"] for m in rows["alice@example.org"]["organizationMemberships"]
    ] == ["Org"]


# --- REST search results are public too -------------------------------------


def test_publisher_search_results_carry_no_email_or_address_login_name(w):
    from api.views.search_publisher import PublisherDocumentSerializer

    serializer = PublisherDocumentSerializer()
    assert "email" not in serializer.fields
    assert serializer.get_username({"username": "alice@example.org"}) == ""
    assert serializer.get_username({"username": "col"}) == "col"
    assert serializer.get_username({}) == ""


def test_publisher_search_does_not_match_on_email_or_login_name(w):
    import json

    from api.views.search_publisher import SearchPublisher

    query = json.dumps(SearchPublisher().build_query("alice@example.org").to_dict())
    assert '"email"' not in query
    assert '"username"' not in query


def test_unified_search_results_carry_no_address_login_name(w):
    from api.views.search_unified import UnifiedSearchResultSerializer

    serializer = UnifiedSearchResultSerializer()
    assert "email" not in serializer.fields
    assert serializer.get_username({"username": "alice@example.org"}) == ""
    assert serializer.get_username({"username": "col"}) == "col"


def test_publisher_search_document_stores_no_address(w):
    from search.documents.publisher_document import UserPublisherDocument

    document = UserPublisherDocument()
    alice = w.u.alice
    assert document.prepare_email(alice) == ""
    assert document.prepare_username(alice) == ""
    assert "@" not in document.prepare_name(alice)
    assert document.prepare_full_name(alice) == "alice"
    assert document.prepare_username(w.u.colleague) == "col"


# --- searchUsers: picking a person must not collect addresses --------------

SEARCH = "query($t: String!, $n: Int) { searchUsers(searchTerm: $t, limit: $n) { id email } }"


def search(caller, term, limit=10):
    result = run(caller, SEARCH, t=term, n=limit)
    assert result.errors is None, result.errors
    return result.data["searchUsers"]


def test_search_never_matches_part_of_an_address_login_name(w):
    for term in ["@example.org", "example.org", "alice@", "e@example.org"]:
        assert search(w.u.outsider, term) == [], term


def test_search_still_finds_a_whole_address_and_names(w):
    assert [r["id"] for r in search(w.u.outsider, "alice@example.org")] == [str(w.u.alice.id)]
    assert search(w.u.outsider, "alice@example.org")[0]["email"] == ""
    assert [r["id"] for r in search(w.u.outsider, "co")] == [str(w.u.colleague.id)]


def test_search_returns_at_most_twenty(w):
    for n in range(25):
        User.objects.create(username=f"maker{n}", keycloak_id=f"k{n}")
    assert len(search(w.u.outsider, "maker", limit=1000)) == 20


def test_export_and_ai_model_detail_never_show_an_address_as_the_name(w):
    from api.services.metadata_export.adapter import dataset_to_record
    from api.views.aimodel_detail import AIModelDetailSerializer

    obj = types.SimpleNamespace(user=w.u.alice)
    assert AIModelDetailSerializer().get_user(obj)["name"] == "alice"

    dataset = Dataset.objects.create(
        title="Rain", slug="rain2", description="d", status="PUBLISHED", user=w.u.alice
    )
    assert "alice@example.org" not in str(dataset_to_record(dataset))
