"""Who may add, change and remove external contributors.

Root cause: the external contributor mutations only required sign-in and the
record did not say who added it, so any user could edit, approve or delete
anyone's contributor.

Fix: `ExternalContributor.created_by` is set from the caller on creation, and
`ManageExternalContributorPermission` lets only that user or a superuser change
or delete the record. Crediting a contributor on an item follows the item's own
change rights.
"""

import types

import pytest
from django.contrib.auth.models import AnonymousUser

from api.models import Collaborative, ExternalContributor, Publication, UseCase
from api.schema.schema import schema
from authorization.models import User

CREATE = """mutation { createExternalContributor(input: {name: "New", email: "new@example.org"}) {
    __typename ... on OperationInfo { messages { message } } } }"""
UPDATE = """mutation($id: Int!) { updateExternalContributor(input: {id: $id, name: "Changed"}) {
    __typename ... on OperationInfo { messages { message } } } }"""
DELETE = "mutation($id: Int!) { deleteExternalContributor(externalContributorId: $id) }"
LINK = {
    UseCase: """mutation($id: String!, $ids: [Int!]) {
        updateUseCase(data: {id: $id, externalContributorIds: $ids}) { id } }""",
    Collaborative: """mutation($id: String!, $ids: [Int!]) {
        updateCollaborative(data: {id: $id, externalContributorIds: $ids}) { id } }""",
    Publication: """mutation($id: UUID!, $ids: [Int!]) {
        updatePublication(input: {id: $id, externalContributorIds: $ids}) { success } }""",
}


def run(user, query, **variables):
    ctx = types.SimpleNamespace(user=user, context={}, request=None, response=None)
    return schema.execute_sync(query, variable_values=variables, context_value=ctx)


@pytest.fixture
def users(db):
    found = {
        name: User.objects.create(username=name, email=f"{name}@example.org", keycloak_id=name)
        for name in ("creator", "outsider")
    }
    found["superuser"] = User.objects.create(username="su", keycloak_id="su", is_superuser=True)
    found["anonymous"] = AnonymousUser()
    return found


@pytest.fixture
def contributor(users):
    return ExternalContributor.objects.create(
        name="Ext", email="ext@example.org", created_by=users["creator"]
    )


def test_creating_records_the_caller(users):
    run(users["creator"], CREATE)
    assert ExternalContributor.objects.get().created_by == users["creator"]


def test_anonymous_cannot_create(users):
    run(users["anonymous"], CREATE)
    assert not ExternalContributor.objects.exists()


@pytest.mark.parametrize("name", ["creator", "superuser"])
def test_creator_and_superuser_can_change_and_delete(users, contributor, name):
    run(users[name], UPDATE, id=contributor.id)
    contributor.refresh_from_db()
    assert contributor.name == "Changed"

    result = run(users[name], DELETE, id=contributor.id)
    assert result.errors is None
    assert not ExternalContributor.objects.exists()


@pytest.mark.parametrize("name", ["outsider", "anonymous"])
def test_others_cannot_change_or_delete(users, contributor, name):
    run(users[name], UPDATE, id=contributor.id)
    assert run(users[name], DELETE, id=contributor.id).errors
    contributor.refresh_from_db()
    assert contributor.name == "Ext"


def test_contributor_without_creator_is_for_superusers_only(users, contributor):
    ExternalContributor.objects.update(created_by=None)
    for name in ("creator", "anonymous"):
        assert run(users[name], DELETE, id=contributor.id).errors
    assert run(users["superuser"], DELETE, id=contributor.id).errors is None


def test_missing_id_answers_like_a_forbidden_one(users, contributor):
    missing = run(users["outsider"], DELETE, id=contributor.id + 1).errors[0].message
    assert run(users["outsider"], DELETE, id=contributor.id).errors[0].message == missing


@pytest.mark.parametrize("model", LINK)
@pytest.mark.parametrize(
    "name, allowed",
    [("creator", True), ("superuser", True), ("outsider", False), ("anonymous", False)],
)
def test_crediting_on_an_item_needs_rights_on_it(users, contributor, model, name, allowed):
    item = model.objects.create(title="Item", user=users["creator"])

    run(users[name], LINK[model], id=str(item.pk), ids=[contributor.id])
    assert item.external_contributors.exists() is allowed

    item.external_contributors.set([contributor])
    run(users[name], LINK[model], id=str(item.pk), ids=[])
    assert item.external_contributors.exists() is not allowed
