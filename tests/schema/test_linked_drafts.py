"""Nobody can read another organisation's draft by linking it (GHSA-g2vp-m7hp-fcvv).

Root cause: the link mutations (`addDatasetToCollaborative`,
`addUsecaseToCollaborative`, `addDatasetToUseCase`, `updateCollaborativeDatasets`,
`updateCollaborativeUseCases`, `updateUsecaseDatasets`) checked only the
collaborative or use case being changed and loaded the linked item by id alone.
The linked lists (`datasets`/`useCases` on the item, `datasetByCollaborative`,
`datasetByUseCase`, search results) returned every linked item. Any signed-in
user could link another organisation's draft into their own collaborative and
read its title, status and fields back there; use case ids are sequential.

Fix: `api/utils/linked_items.py`. Linking accepts only items the caller may see
(same rules as `getDataset` and `useCase(pk)`); anything else answers like a
missing id. Every list shows a reader only the linked items they may see, which
also hides links made before the check. Search entries carry published linked
items only. Replacing a list keeps the links the caller cannot see.
"""

import types

import pytest
from django.contrib.auth.models import AnonymousUser

from api.models import Collaborative, Dataset, Organization, UseCase
from api.schema.schema import schema
from api.utils.enums import CollaborativeStatus, DatasetStatus, UseCaseStatus
from authorization.models import OrganizationMembership, Role, User
from search.documents import CollaborativeDocument, UseCaseDocument


def run(user, query, **variables):
    ctx = types.SimpleNamespace(user=user, context={}, request=None, response=None)
    return schema.execute_sync(query, variable_values=variables, context_value=ctx)


def refused(result):
    """Refused by the resolver; a query that fails validation never counts."""
    if result.errors:
        assert all(e.path for e in result.errors), result.errors  # resolver, not validation
        return True
    payload = next(iter(result.data.values()))
    return payload.get("__typename") == "OperationInfo"


@pytest.fixture
def w(db):
    """Org A owns drafts; B (no shared organisation) owns a draft use case and collaborative."""
    viewer = Role.objects.create(name="viewer", can_view=True)
    editor = Role.objects.create(name="editor", can_view=True, can_add=True, can_change=True)
    org_a = Organization.objects.create(name="A", description="o", slug="a")
    a = User.objects.create(username="a", keycloak_id="a")
    a_member = User.objects.create(username="am", keycloak_id="am")
    a_editor = User.objects.create(username="ae", keycloak_id="ae")
    b = User.objects.create(username="b", keycloak_id="b")
    OrganizationMembership.objects.create(user=a_member, organization=org_a, role=viewer)
    OrganizationMembership.objects.create(user=a_editor, organization=org_a, role=editor)
    return types.SimpleNamespace(
        a=a,
        a_member=a_member,
        a_editor=a_editor,
        b=b,
        superuser=User.objects.create(username="su", keycloak_id="su", is_superuser=True),
        draft_ds=Dataset.objects.create(title="secret ds", user=a, organization=org_a),
        published_ds=Dataset.objects.create(
            title="open ds", user=a, organization=org_a, status=DatasetStatus.PUBLISHED
        ),
        draft_uc=UseCase.objects.create(
            title="secret uc", user=a, organization=org_a, status=UseCaseStatus.DRAFT
        ),
        published_uc=UseCase.objects.create(
            title="open uc", user=a, organization=org_a, status=UseCaseStatus.PUBLISHED
        ),
        b_uc=UseCase.objects.create(title="b uc", user=b, status=UseCaseStatus.DRAFT),
        b_co=Collaborative.objects.create(title="b co", user=b, status=CollaborativeStatus.DRAFT),
    )


ADD = {
    "addDatasetToCollaborative": ("collaborativeId", "b_co"),
    "addDatasetToUseCase": ("useCaseId", "b_uc"),
}
UNION = "{ __typename ... on OperationInfo { messages { message } } }"


def add_dataset(w, user, mutation, dataset):
    arg, target = ADD[mutation]
    query = (
        f"mutation($id: String!, $ds: UUID!) {{ {mutation}({arg}: $id, datasetId: $ds) {UNION} }}"
    )
    return run(user, query, id=str(getattr(w, target).id), ds=str(dataset.id))


def add_use_case(w, user, use_case_id):
    query = (
        "mutation($co: String!, $uc: String!) "
        f"{{ addUsecaseToCollaborative(collaborativeId: $co, usecaseId: $uc) {UNION} }}"
    )
    return run(user, query, co=str(w.b_co.id), uc=str(use_case_id))


def error_text(result):
    if result.errors:
        return [e.message for e in result.errors]
    return [m["message"] for m in next(iter(result.data.values()))["messages"]]


# --- linking ---------------------------------------------------------------


@pytest.mark.parametrize("mutation", list(ADD))
def test_outsider_cannot_link_another_organisations_draft_dataset(w, mutation):
    result = add_dataset(w, w.b, mutation, w.draft_ds)

    assert refused(result)
    assert not w.b_co.datasets.exists() and not w.b_uc.datasets.exists()


@pytest.mark.parametrize("mutation", list(ADD))
def test_hidden_draft_dataset_answers_like_a_missing_one(w, mutation):
    hidden = error_text(add_dataset(w, w.b, mutation, w.draft_ds))
    missing_id = Dataset(id="00000000-0000-4000-8000-000000000000")
    missing = error_text(add_dataset(w, w.b, mutation, missing_id))

    assert hidden == [m.replace(str(missing_id.id), str(w.draft_ds.id)) for m in missing]


def test_outsider_cannot_link_another_organisations_draft_use_case(w):
    hidden = add_use_case(w, w.b, w.draft_uc.id)
    missing = add_use_case(w, w.b, 999999)

    assert refused(hidden)
    assert error_text(hidden) == [
        m.replace("999999", str(w.draft_uc.id)) for m in error_text(missing)
    ]
    assert not w.b_co.use_cases.exists()


@pytest.mark.parametrize("mutation", list(ADD))
def test_published_and_own_datasets_can_still_be_linked(w, mutation):
    own = Dataset.objects.create(title="b ds", user=w.b)

    for dataset in (w.published_ds, own):
        assert not refused(add_dataset(w, w.b, mutation, dataset))

    target = w.b_co if "Collaborative" in mutation else w.b_uc
    assert set(target.datasets.values_list("title", flat=True)) == {"open ds", "b ds"}


def test_published_use_case_can_still_be_linked(w):
    assert not refused(add_use_case(w, w.b, w.published_uc.id))
    assert list(w.b_co.use_cases.all()) == [w.published_uc]


def test_organisation_member_can_link_its_organisations_draft(w):
    member_co = Collaborative.objects.create(
        title="m co", user=w.a_member, status=CollaborativeStatus.DRAFT
    )
    query = (
        "mutation($co: String!, $ds: UUID!) "
        f"{{ addDatasetToCollaborative(collaborativeId: $co, datasetId: $ds) {UNION} }}"
    )

    result = run(w.a_member, query, co=str(member_co.id), ds=str(w.draft_ds.id))

    assert not refused(result)
    assert list(member_co.datasets.all()) == [w.draft_ds]


LISTS = [
    ("updateCollaborativeDatasets", "collaborativeId: $id, datasetIds: $ids", "co", "ds"),
    ("updateUsecaseDatasets", "useCaseId: $id, datasetIds: $ids", "uc", "ds"),
    ("updateCollaborativeUseCases", "collaborativeId: $id, useCaseIds: $ids", "co", "uc"),
]


def replace_list(w, user, mutation, args, target, ids):
    id_type = "[UUID!]!" if "datasetIds" in args else "[String!]!"
    query = f"mutation($id: String!, $ids: {id_type}) {{ {mutation}({args}) {UNION} }}"
    item = w.b_co if target == "co" else w.b_uc
    return run(user, query, id=str(item.id), ids=[str(i) for i in ids])


@pytest.mark.parametrize("mutation,args,target,kind", LISTS)
def test_list_replace_refuses_a_hidden_draft_like_a_missing_id(w, mutation, args, target, kind):
    hidden = w.draft_ds if kind == "ds" else w.draft_uc
    published = w.published_ds if kind == "ds" else w.published_uc

    result = replace_list(w, w.b, mutation, args, target, [published.id, hidden.id])

    assert result.errors, result.data
    assert f"ids do not exist: {hidden.id}" in result.errors[0].message
    item = w.b_co if target == "co" else w.b_uc
    linked = item.datasets if kind == "ds" else item.use_cases
    assert not linked.exists()


@pytest.mark.parametrize("mutation,args,target,kind", LISTS)
def test_list_replace_still_takes_visible_items(w, mutation, args, target, kind):
    published = w.published_ds if kind == "ds" else w.published_uc

    result = replace_list(w, w.b, mutation, args, target, [published.id])

    assert not result.errors and not refused(result), result
    item = w.b_co if target == "co" else w.b_uc
    linked = item.datasets if kind == "ds" else item.use_cases
    assert list(linked.all()) == [published]


def test_list_replace_keeps_links_the_editor_cannot_see(w):
    """An editor only receives the items they may see, so their list cannot name the others."""
    w.b_co.datasets.add(w.draft_ds)  # e.g. linked before this check existed

    result = replace_list(
        w, w.b, "updateCollaborativeDatasets", LISTS[0][1], "co", [w.published_ds.id]
    )

    assert not result.errors
    assert set(w.b_co.datasets.all()) == {w.published_ds, w.draft_ds}


def test_superuser_list_replace_can_remove_any_link(w):
    w.b_co.datasets.add(w.draft_ds)

    result = replace_list(w, w.superuser, "updateCollaborativeDatasets", LISTS[0][1], "co", [])

    assert not result.errors
    assert not w.b_co.datasets.exists()


# --- reading links made before the check ---------------------------------------


@pytest.fixture
def old_links(w):
    """B's published collaborative and use case already link A's drafts (pre-fix links)."""
    for item in (w.b_co, w.b_uc):
        item.datasets.add(w.draft_ds, w.published_ds)
    w.b_co.use_cases.add(w.draft_uc, w.published_uc)
    Collaborative.objects.filter(pk=w.b_co.pk).update(status=CollaborativeStatus.PUBLISHED)
    UseCase.objects.filter(pk=w.b_uc.pk).update(status=UseCaseStatus.PUBLISHED)
    return w


READS = """query($co: ID!, $uc: ID!, $cos: String!, $ucs: String!) {
  collaborative(pk: $co) { datasets { title } useCases { title } datasetCount useCaseCount
                            publishers { name } }
  useCase(pk: $uc) { datasets { title } datasetCount publishers { name } }
  datasetByCollaborative(collaborativeId: $cos) { title }
  datasetByUseCase(useCaseId: $ucs) { title }
}"""


def titles(rows, key="title"):
    return sorted(row[key] for row in rows)


def read(w, user):
    ids = {"co": str(w.b_co.id), "uc": str(w.b_uc.id)}
    result = run(user, READS, cos=ids["co"], ucs=ids["uc"], **ids)
    assert not result.errors, result.errors
    co, uc = result.data["collaborative"], result.data["useCase"]
    return {
        "co datasets": titles(co["datasets"]),
        "co use cases": titles(co["useCases"]),
        "co counts": (co["datasetCount"], co["useCaseCount"]),
        "co publishers": titles(co["publishers"], "name"),
        "uc datasets": titles(uc["datasets"]),
        "uc count": uc["datasetCount"],
        "uc publishers": titles(uc["publishers"], "name"),
        "by co": titles(result.data["datasetByCollaborative"]),
        "by uc": titles(result.data["datasetByUseCase"]),
    }


@pytest.mark.parametrize("who", ["b", "anonymous"])
def test_old_links_to_drafts_are_hidden_from_outsiders(old_links, who):
    user = AnonymousUser() if who == "anonymous" else old_links.b

    assert read(old_links, user) == {
        "co datasets": ["open ds"],
        "co use cases": ["open uc"],
        "co counts": (1, 1),
        "co publishers": ["A"],
        "uc datasets": ["open ds"],
        "uc count": 1,
        "uc publishers": ["A"],
        "by co": ["open ds"],
        "by uc": ["open ds"],
    }


@pytest.mark.parametrize("who", ["a", "a_editor", "superuser"])
def test_people_with_rights_still_see_linked_drafts(old_links, who):
    seen = read(old_links, getattr(old_links, who))

    assert seen["co datasets"] == seen["by co"] == ["open ds", "secret ds"]
    assert seen["co use cases"] == ["open uc", "secret uc"]
    assert seen["co counts"] == (2, 2)
    assert seen["uc datasets"] == seen["by uc"] == ["open ds", "secret ds"]


def test_view_only_member_sees_linked_draft_datasets_but_not_draft_use_cases(old_links):
    seen = read(old_links, old_links.a_member)

    assert seen["co datasets"] == ["open ds", "secret ds"]
    assert seen["co use cases"] == ["open uc"]
    assert seen["co counts"] == (2, 1)


def test_publishers_leave_out_owners_of_hidden_drafts(old_links):
    """An organisation whose only linked dataset is hidden must not show as a publisher."""
    other_org = Organization.objects.create(name="Hidden owner", description="o", slug="h")
    for item in (old_links.b_co, old_links.b_uc):
        item.datasets.add(
            Dataset.objects.create(title="other draft", user=old_links.a, organization=other_org)
        )

    seen = read(old_links, AnonymousUser())

    assert seen["co publishers"] == seen["uc publishers"] == ["A"]


def test_search_entries_carry_published_linked_items_only(old_links):
    co_doc, uc_doc = CollaborativeDocument(), UseCaseDocument()

    assert [d["title"] for d in co_doc.prepare_datasets(old_links.b_co)] == ["open ds"]
    assert [u["title"] for u in co_doc.prepare_use_cases(old_links.b_co)] == ["open uc"]
    assert co_doc.prepare_dataset_count(old_links.b_co) == 1
    assert [d["title"] for d in uc_doc.prepare_datasets(old_links.b_uc)] == ["open ds"]
