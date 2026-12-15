"""List mutations refuse unknown ids instead of dropping them (DataSpaceBackend#350).

Root cause: the replace-the-list mutations (contributors, organisation
relationships, datasets, use cases, publications of a use case or
collaborative) looked ids up with ``filter(id__in=ids)``, which silently leaves
out ids that do not exist, then saved the shorter list and reported success; a
list of only unknown ids emptied it. The organisation-relationship mutations
also deleted the existing links before looking anything up.
``updateFileResourceSchema`` skipped column ids that are not columns of the
resource, also reporting success.

Fix: ``require_all`` in ``api/utils/id_lookup.py`` looks up every id and raises
one error naming the missing ones before anything is saved; the relationship
mutations look up both lists first and replace the links in one transaction.
Draft publications are still left out of publication links on purpose.
"""

import types
import uuid
from datetime import date

import pytest
from django.test import RequestFactory

from api.models import (
    Collaborative,
    CollaborativeOrganizationRelationship,
    Dataset,
    Organization,
    Publication,
    Resource,
    ResourceSchema,
    ResourceType,
    UseCase,
    UseCaseOrganizationRelationship,
)
from api.schema.schema import schema
from api.utils.enums import (
    CollaborativeStatus,
    OrganizationRelationshipType,
    PublicationStatus,
    UseCaseStatus,
)
from api.utils.id_lookup import require_all
from authorization.models import User

UNKNOWN_INT = "999999999"
UNKNOWN_UUID = str(uuid.UUID(int=999999999))


def run(user, query, **variables):
    request = RequestFactory().post("/api/graphql")
    request.user = user
    request.context = {}
    ctx = types.SimpleNamespace(request=request, user=user, context={}, response=None)
    return schema.execute_sync(query, variable_values=variables, context_value=ctx)


def refused(result, text="ids do not exist"):
    """Refused either as a top-level GraphQL error or a handled OperationInfo."""
    messages = [str(e.message) for e in result.errors or []]
    for value in (result.data or {}).values():
        for message in (value or {}).get("messages", []) if isinstance(value, dict) else []:
            messages.append(message["message"])
    return any(text in m for m in messages)


def publication(owner, status=PublicationStatus.PUBLISHED, title="p"):
    return Publication.objects.create(
        title=title,
        description="d",
        authors=["A"],
        publication_date=date(2024, 1, 1),
        license="CC_BY_4_0_ATTRIBUTION",
        resource_type=ResourceType.objects.get_or_create(name="Report")[0],
        user=owner,
        status=status,
    )


@pytest.fixture
def w(db):
    owner = User.objects.create(username="owner", keycloak_id="owner")
    friend = User.objects.create(username="friend", keycloak_id="friend")
    org = Organization.objects.create(name="Org", description="o", slug="org")
    partner = Organization.objects.create(name="Partner", description="o", slug="partner")
    usecase = UseCase.objects.create(title="uc", user=owner, status=UseCaseStatus.DRAFT)
    collaborative = Collaborative.objects.create(
        title="co", user=owner, status=CollaborativeStatus.DRAFT
    )
    dataset = Dataset.objects.create(title="ds", user=owner)
    for item in (usecase, collaborative):
        item.contributors.set([friend])
        item.datasets.set([dataset])
    collaborative.use_cases.set([usecase])
    UseCaseOrganizationRelationship.objects.create(
        usecase=usecase,
        organization=partner,
        relationship_type=OrganizationRelationshipType.PARTNER,
    )
    CollaborativeOrganizationRelationship.objects.create(
        collaborative=collaborative,
        organization=partner,
        relationship_type=OrganizationRelationshipType.PARTNER,
    )
    return types.SimpleNamespace(
        owner=owner,
        friend=friend,
        org=org,
        partner=partner,
        usecase=usecase,
        collaborative=collaborative,
        dataset=dataset,
        publication=publication(owner),
    )


UC = "... on TypeUseCase { id }"
CO = "... on TypeCollaborative { id }"
ERR = "... on OperationInfo { messages { message } }"


def mutation(name, args, selection):
    return f"mutation {{ {name}({args}) {{ {selection} {ERR} }} }}"


def ids(values):
    return "[" + ", ".join(f'"{v}"' for v in values) + "]"


# --- contributors -------------------------------------------------------------


@pytest.mark.parametrize("module", ["usecase", "collaborative"])
def test_unknown_contributor_is_refused_and_nothing_changes(w, module):
    item = getattr(w, module)
    name, key, sel = (
        ("updateUsecaseContributors", "useCaseId", UC)
        if module == "usecase"
        else ("updateCollaborativeContributors", "collaborativeId", CO)
    )
    result = run(
        w.owner,
        mutation(name, f'{key}: "{item.id}", userIds: {ids([w.owner.id, UNKNOWN_INT])}', sel),
    )

    assert refused(result, f"These user ids do not exist: {UNKNOWN_INT}.")
    assert list(item.contributors.all()) == [w.friend]


@pytest.mark.parametrize("module", ["usecase", "collaborative"])
def test_only_unknown_contributors_no_longer_empty_the_list(w, module):
    item = getattr(w, module)
    name, key, sel = (
        ("updateUsecaseContributors", "useCaseId", UC)
        if module == "usecase"
        else ("updateCollaborativeContributors", "collaborativeId", CO)
    )
    result = run(w.owner, mutation(name, f'{key}: "{item.id}", userIds: ["{UNKNOWN_INT}"]', sel))

    assert refused(result)
    assert item.contributors.count() == 1


@pytest.mark.parametrize("module", ["usecase", "collaborative"])
def test_known_contributors_still_replace_the_list(w, module):
    item = getattr(w, module)
    name, key, sel = (
        ("updateUsecaseContributors", "useCaseId", UC)
        if module == "usecase"
        else ("updateCollaborativeContributors", "collaborativeId", CO)
    )
    result = run(w.owner, mutation(name, f'{key}: "{item.id}", userIds: ["{w.owner.id}"]', sel))

    assert not result.errors and not refused(result, "")
    assert list(item.contributors.all()) == [w.owner]


@pytest.mark.parametrize("module", ["usecase", "collaborative"])
def test_empty_contributor_list_still_clears(w, module):
    item = getattr(w, module)
    name, key, sel = (
        ("updateUsecaseContributors", "useCaseId", UC)
        if module == "usecase"
        else ("updateCollaborativeContributors", "collaborativeId", CO)
    )
    result = run(w.owner, mutation(name, f'{key}: "{item.id}", userIds: []', sel))

    assert not result.errors
    assert item.contributors.count() == 0


def test_malformed_id_counts_as_unknown(w):
    result = run(
        w.owner,
        mutation("updateUsecaseContributors", f'useCaseId: "{w.usecase.id}", userIds: ["abc"]', UC),
    )

    assert refused(result, "These user ids do not exist: abc.")
    assert w.usecase.contributors.count() == 1


# --- organisation relationships -------------------------------------------------


@pytest.mark.parametrize("module", ["usecase", "collaborative"])
@pytest.mark.parametrize("bad_list", ["supporterOrganizationIds", "partnerOrganizationIds"])
def test_unknown_organization_keeps_existing_relationships(w, module, bad_list):
    item = getattr(w, module)
    name, key, sel, links = (
        (
            "updateUsecaseOrganizationRelationships",
            "useCaseId",
            UC,
            UseCaseOrganizationRelationship.objects.filter(usecase=item),
        )
        if module == "usecase"
        else (
            "updateCollaborativeOrganizationRelationships",
            "collaborativeId",
            CO,
            CollaborativeOrganizationRelationship.objects.filter(collaborative=item),
        )
    )
    lists = {"supporterOrganizationIds": [w.org.id], "partnerOrganizationIds": [w.org.id]}
    lists[bad_list] = [w.org.id, UNKNOWN_INT]
    args = f'{key}: "{item.id}", ' + ", ".join(f"{k}: {ids(v)}" for k, v in lists.items())

    result = run(w.owner, mutation(name, args, sel))

    assert refused(result, f"These organization ids do not exist: {UNKNOWN_INT}.")
    assert [(link.organization, link.relationship_type) for link in links] == [
        (w.partner, OrganizationRelationshipType.PARTNER)
    ]


@pytest.mark.parametrize("module", ["usecase", "collaborative"])
def test_known_organizations_still_replace_relationships(w, module):
    item = getattr(w, module)
    name, key, sel, links = (
        (
            "updateUsecaseOrganizationRelationships",
            "useCaseId",
            UC,
            UseCaseOrganizationRelationship.objects.filter(usecase=item),
        )
        if module == "usecase"
        else (
            "updateCollaborativeOrganizationRelationships",
            "collaborativeId",
            CO,
            CollaborativeOrganizationRelationship.objects.filter(collaborative=item),
        )
    )
    args = (
        f'{key}: "{item.id}", supporterOrganizationIds: ["{w.org.id}"], '
        "partnerOrganizationIds: []"
    )

    result = run(w.owner, mutation(name, args, sel))

    assert not result.errors and not refused(result, "")
    assert [(link.organization, link.relationship_type) for link in links] == [
        (w.org, OrganizationRelationshipType.SUPPORTER)
    ]


# --- datasets, use cases ---------------------------------------------------------


@pytest.mark.parametrize("module", ["usecase", "collaborative"])
def test_unknown_dataset_is_refused(w, module):
    item = getattr(w, module)
    name, key, sel = (
        ("updateUsecaseDatasets", "useCaseId", UC)
        if module == "usecase"
        else ("updateCollaborativeDatasets", "collaborativeId", CO)
    )
    args = f'{key}: "{item.id}", datasetIds: {ids([w.dataset.id, UNKNOWN_UUID])}'

    result = run(w.owner, mutation(name, args, sel))

    assert refused(result, f"These dataset ids do not exist: {UNKNOWN_UUID}.")
    assert list(item.datasets.all()) == [w.dataset]


def test_known_datasets_still_replace_the_list(w):
    other = Dataset.objects.create(title="other", user=w.owner)
    args = f'useCaseId: "{w.usecase.id}", datasetIds: ["{other.id}"]'

    result = run(w.owner, mutation("updateUsecaseDatasets", args, UC))

    assert not result.errors and not refused(result, "")
    assert list(w.usecase.datasets.all()) == [other]


def test_unknown_use_case_is_refused(w):
    args = (
        f'collaborativeId: "{w.collaborative.id}", useCaseIds: {ids([w.usecase.id, UNKNOWN_INT])}'
    )

    result = run(w.owner, mutation("updateCollaborativeUseCases", args, CO))

    assert refused(result, f"These use case ids do not exist: {UNKNOWN_INT}.")
    assert list(w.collaborative.use_cases.all()) == [w.usecase]


# --- publications ---------------------------------------------------------------


@pytest.mark.parametrize("module", ["usecase", "collaborative"])
def test_unknown_publication_is_refused(w, module):
    item = getattr(w, module)
    item.publications.set([w.publication])
    name, key, sel = (
        ("updateUsecasePublications", "useCaseId", UC)
        if module == "usecase"
        else ("updateCollaborativePublications", "collaborativeId", CO)
    )
    args = f'{key}: "{item.id}", publicationIds: {ids([UNKNOWN_UUID])}'

    result = run(w.owner, mutation(name, args, sel))

    assert refused(result, f"These publication ids do not exist: {UNKNOWN_UUID}.")
    assert list(item.publications.all()) == [w.publication]


@pytest.mark.parametrize("module", ["usecase", "collaborative"])
def test_draft_publication_is_still_left_out_quietly(w, module):
    item = getattr(w, module)
    draft = publication(w.owner, status=PublicationStatus.DRAFT, title="draft")
    name, key, sel = (
        ("updateUsecasePublications", "useCaseId", UC)
        if module == "usecase"
        else ("updateCollaborativePublications", "collaborativeId", CO)
    )
    args = f'{key}: "{item.id}", publicationIds: {ids([w.publication.id, draft.id])}'

    result = run(w.owner, mutation(name, args, sel))

    assert not result.errors and not refused(result, "")
    assert list(item.publications.all()) == [w.publication]


# --- resource columns -----------------------------------------------------------

SCHEMA_UPDATE = """mutation ($res: UUID!, $col: String!) {
  updateFileResourceSchema(schemaUpdateInput: {
    resource: $res, updates: [{id: $col, description: "changed", format: STRING}]
  }) { ... on TypeResource { id } ... on OperationInfo { messages { message } } }
}"""


@pytest.fixture
def columns(w):
    resource = Resource.objects.create(name="r.csv", dataset=w.dataset)
    other = Resource.objects.create(name="o.csv", dataset=w.dataset)
    return types.SimpleNamespace(
        resource=resource,
        mine=ResourceSchema.objects.create(
            resource=resource, field_name="a", format="STRING", description="old"
        ),
        theirs=ResourceSchema.objects.create(
            resource=other, field_name="b", format="STRING", description="old"
        ),
    )


def test_unknown_column_is_refused(w, columns):
    result = run(w.owner, SCHEMA_UPDATE, res=str(columns.resource.id), col=UNKNOWN_INT)

    assert refused(result, f"These column ids do not exist: {UNKNOWN_INT}.")


def test_column_of_another_resource_is_refused_and_not_changed(w, columns):
    result = run(w.owner, SCHEMA_UPDATE, res=str(columns.resource.id), col=str(columns.theirs.id))

    assert refused(result, "These column ids do not exist")
    columns.theirs.refresh_from_db()
    assert columns.theirs.description == "old"


def test_known_column_is_still_updated(w, columns):
    result = run(w.owner, SCHEMA_UPDATE, res=str(columns.resource.id), col=str(columns.mine.id))

    assert not result.errors and not refused(result, "")
    columns.mine.refresh_from_db()
    assert columns.mine.description == "changed"


# --- helper ---------------------------------------------------------------------


def test_helper_lists_at_most_five_missing_ids(db):
    missing = [str(n) for n in range(900001, 900008)]

    with pytest.raises(ValueError) as error:
        require_all(User.objects.all(), missing, "user")

    assert str(error.value) == (
        "These user ids do not exist: 900001, 900002, 900003, 900004, 900005 and 2 more."
    )


def test_helper_ignores_repeated_ids(w):
    rows = require_all(User.objects.all(), [w.owner.id, str(w.owner.id)], "user")

    assert rows == [w.owner]
