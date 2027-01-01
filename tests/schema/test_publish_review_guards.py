"""Only organisation admins and owners publish; live or pending items are locked.

Every mutation in the schema is listed in tests/review_kit.py, as guarded or as
exempt with a reason, so a new one cannot slip past the review rules.
"""

import types
from typing import Any

import pytest

from api.schema.schema import schema
from api.utils.publish_access import LOCKED, NOT_PUBLISHER
from authorization.models import DatasetPermission, OrganizationMembership
from tests import review_kit as kit
from tests.kit import error_messages

PUBLISHERS = ["admin", "org_owner", "superuser"]
EDITORS = ["editor", "org_manager"]
OUTSIDE = ["viewer", "other_admin", "stranger", "anonymous"]
DATASET_FAMILY = ["dataset", "prompt", "chart", "chart_image"]
GUARD_MESSAGES = {NOT_PUBLISHER, LOCKED}


@pytest.fixture
def cast(people: Any) -> types.SimpleNamespace:
    return kit.add_publishers(people)


def refused_by_guard(result: Any) -> bool:
    """A top-level error from the review rules, which the frontend cannot read as success."""
    return bool(
        result.errors
        and len(result.errors) == 1
        and result.errors[0].path
        and result.errors[0].message in GUARD_MESSAGES
    )


def test_every_mutation_is_guarded_or_exempt() -> None:
    listed = set(kit.GUARDED) | kit.EXEMPT
    mutations = set(schema._schema.mutation_type.fields)

    assert mutations - listed == set(), "new mutations: guard them or list why not"
    assert listed - mutations == set()
    assert not set(kit.GUARDED) & kit.EXEMPT


@pytest.mark.parametrize("mutation", list(kit.GUARDED))
def test_editor_is_refused_while_pending(cast: Any, mutation: str) -> None:
    kind, arguments = kit.GUARDED[mutation]
    # Their own item: creating it must not get round the review
    item = kit.make(kind, cast.org_manager, cast.org)
    c = kit.children(kind, item, cast.org_manager)
    kit.set_pending(kind, item, cast.org_manager)
    before = kit.name_of(item)

    arguments = arguments.format(c=c)
    variables, declared = {}, ""
    if "$file" in arguments:
        variables = {"file": kit.upload()}
        declared = "$file: Upload!"
    result = kit.call(
        f"{mutation}({arguments})", cast.org_manager, cast.org, variables, types_=declared
    )

    assert refused_by_guard(result), (result.errors, result.data)
    assert type(item).objects.filter(pk=item.pk).exists()
    assert kit.name_of(item) == before
    assert not kit.is_published(item)


# Publishing and unpublishing


@pytest.mark.parametrize("creator", ["editor", "admin"])
@pytest.mark.parametrize("who", PUBLISHERS + EDITORS + OUTSIDE)
@pytest.mark.parametrize("kind", kit.KINDS)
def test_publish(cast: Any, kind: str, who: str, creator: str) -> None:
    item = kit.make(kind, getattr(cast, creator), cast.org)

    result = kit.act(kind, "publish", item, getattr(cast, who))

    if who in PUBLISHERS:
        assert kit.went_through(result), (result.errors, result.data)
        assert kit.is_published(item)
    else:
        assert not kit.went_through(result), result.data
        assert not kit.is_published(item)


@pytest.mark.parametrize("who", PUBLISHERS + EDITORS + OUTSIDE)
@pytest.mark.parametrize("kind", kit.KINDS)
def test_unpublish(cast: Any, kind: str, who: str) -> None:
    item = kit.make(kind, cast.editor, cast.org, live=True)

    result = kit.act(kind, "unpublish", item, getattr(cast, who))

    if who in PUBLISHERS:
        assert kit.went_through(result), (result.errors, result.data)
        assert not kit.is_published(item)
    else:
        assert not kit.went_through(result), result.data
        assert kit.is_published(item)


@pytest.mark.parametrize("who", EDITORS)
@pytest.mark.parametrize("kind", kit.KINDS)
def test_editor_publish_refusal_says_permission(cast: Any, kind: str, who: str) -> None:
    item = kit.make(kind, getattr(cast, who), cast.org)

    result = kit.act(kind, "publish", item, getattr(cast, who))

    assert refused_by_guard(result), (result.errors, result.data)
    assert "permission" in result.errors[0].message


@pytest.mark.parametrize("who", ["stranger", "other_admin", "viewer"])
@pytest.mark.parametrize("action", ["publish", "unpublish"])
@pytest.mark.parametrize("kind", ["dataset", "use_case", "collaborative"])
def test_a_refusal_does_not_tell_whether_an_id_exists(
    cast: Any, kind: str, action: str, who: str
) -> None:
    item = kit.make(kind, cast.admin, cast.org, live=action == "unpublish")
    missing = "00000000-0000-0000-0000-000000000000" if kind == "dataset" else 999999

    def answer(item_id: Any) -> list:
        mutation = kit.ACTIONS[kind][action].format(id=item_id)
        result = kit.call(mutation, getattr(cast, who), cast.org)
        return error_messages(result)

    assert answer(item.pk) == answer(missing) != []


@pytest.mark.parametrize("org", ["org", "other_org", None])
@pytest.mark.parametrize("mutation", ["assignOrganizationRole", "addUserToOrganization"])
def test_editor_cannot_become_a_publisher(cast: Any, mutation: str, org: Any) -> None:
    for target in (cast.editor, cast.stranger):
        role = cast.roles["admin"].pk
        kit.call(
            f"{mutation}(input: {{userId: {target.pk}, roleId: {role}}})",
            cast.editor,
            org and getattr(cast, org),
        )

        assert not OrganizationMembership.objects.filter(user=target, role_id=role).exists()


# Editing and deleting


@pytest.mark.parametrize("creator", ["editor", "admin"])
@pytest.mark.parametrize("who", PUBLISHERS + EDITORS + OUTSIDE)
@pytest.mark.parametrize("kind", kit.KINDS)
def test_edit_draft(cast: Any, kind: str, who: str, creator: str) -> None:
    """Drafts that are not in review are edited by the same people as before."""
    item = kit.make(kind, getattr(cast, creator), cast.org)
    before = kit.name_of(item)

    result = kit.act(kind, "edit", item, getattr(cast, who))

    editors = EDITORS
    if kind in DATASET_FAMILY:
        # Datasets are edited by role name, or by their creator
        editors = ["editor"] + ([who] if who == creator else [])
    if who in PUBLISHERS + editors:
        assert kit.went_through(result), (result.errors, result.data)
        assert kit.name_of(item) == "changed"
    else:
        assert not kit.went_through(result), result.data
        assert kit.name_of(item) == before


@pytest.mark.parametrize("state", ["pending", "live"])
@pytest.mark.parametrize("creator", EDITORS + ["admin"])
@pytest.mark.parametrize("who", PUBLISHERS + EDITORS)
@pytest.mark.parametrize("action", ["edit", "delete"])
@pytest.mark.parametrize("kind", kit.KINDS)
def test_locked(cast: Any, kind: str, action: str, who: str, creator: str, state: str) -> None:
    author = getattr(cast, creator)
    item = kit.make(kind, author, cast.org, live=state == "live")
    if state == "pending":
        kit.set_pending(kind, item, author)
    before = kit.name_of(item)

    result = kit.act(kind, action, item, getattr(cast, who))

    if who in PUBLISHERS:
        # These are edited after unpublishing, as before
        published_is_frozen = (
            state == "live"
            and action == "edit"
            and kind in ("dataset", "prompt", "use_case", "collaborative")
        )
        assert kit.went_through(result) != published_is_frozen, (result.errors, result.data)
    else:
        assert not kit.went_through(result), result.data
        assert type(item).objects.filter(pk=item.pk).exists()
        assert kit.name_of(item) == before


# Neither creating a dataset nor a grant on it lets anyone else publish it


def test_dataset_grant_does_not_allow_publishing(cast: Any) -> None:
    dataset = kit.make("dataset", cast.admin, cast.org)
    DatasetPermission.objects.create(user=cast.stranger, dataset=dataset, role=cast.roles["admin"])

    result = kit.act("dataset", "publish", dataset, cast.stranger)

    assert refused_by_guard(result), (result.errors, result.data)
    assert not kit.is_published(dataset)


def test_creator_who_left_the_organisation_cannot_publish(cast: Any) -> None:
    for kind in ("publication", "event", "dataset", "use_case"):
        item = kit.make(kind, cast.stranger, cast.org)

        result = kit.act(kind, "publish", item, cast.stranger)

        assert refused_by_guard(result), (kind, result.errors, result.data)


# Individual items are not reviewed


@pytest.mark.parametrize("action", ["publish", "edit", "delete"])
@pytest.mark.parametrize("kind", [k for k in kit.KINDS if k not in ("chart", "chart_image")])
def test_individual_items_are_unchanged(cast: Any, kind: str, action: str) -> None:
    item = kit.make(kind, cast.stranger, None)

    result = kit.call(kit.ACTIONS[kind][action].format(id=item.pk), cast.stranger, None)

    assert kit.went_through(result), (result.errors, result.data)


@pytest.mark.parametrize("kind", ["chart", "chart_image"])
def test_individual_charts_are_unchanged(cast: Any, kind: str) -> None:
    item = kit.make(kind, cast.stranger, None)
    ids = {"id": item.pk}

    result = kit.call(kit.ACTIONS[kind]["publish"].format(**ids), cast.stranger, None)

    assert kit.went_through(result), (result.errors, result.data)
    assert kit.is_published(item)


# Charts follow their own state, on a published dataset too


def test_editor_adds_a_chart_to_a_published_dataset_but_cannot_publish_it(cast: Any) -> None:
    dataset = kit.make("dataset", cast.editor, cast.org, live=True)
    resource = dataset.resources.first()

    added = kit.call(f'addResourceChart(resource: "{resource.pk}")', cast.editor, cast.org)
    assert kit.went_through(added), (added.errors, added.data)
    chart = resource.resourcechartdetails_set.get()

    assert kit.went_through(kit.act("chart", "edit", chart, cast.editor))
    assert refused_by_guard(kit.act("chart", "publish", chart, cast.editor))


def test_editor_cannot_move_a_published_chart_into_an_organisation(cast: Any) -> None:
    """Publishing on their own dataset and then moving it would skip the review."""
    chart = kit.make("chart", cast.editor, None, live=True)
    target = kit.make("dataset", cast.editor, cast.org).resources.first()

    result = kit.call(
        f'editResourceChart(chartInput: {{chartId: "{chart.pk}", resource: "{target.pk}"}})',
        cast.editor,
        cast.org,
    )

    assert refused_by_guard(result), (result.errors, result.data)
    chart.refresh_from_db()
    assert chart.resource_id != target.pk


# AI models have no publish mutation


@pytest.mark.parametrize(
    "fields",
    ["status: APPROVED, isPublic: true", "status: ACTIVE, isPublic: true, isActive: true"],
)
def test_editor_cannot_publish_a_model_by_any_field_mix(cast: Any, fields: str) -> None:
    model = kit.make("ai_model", cast.editor, cast.org)
    model.is_active = True
    model.save()

    result = kit.call(f"updateAiModel(input: {{id: {model.pk}, {fields}}})", cast.editor, cast.org)

    assert refused_by_guard(result), (result.errors, result.data)
    model.refresh_from_db()
    assert model.status == "REGISTERED"


def test_editor_saves_a_draft_model_as_public(cast: Any) -> None:
    """The Details page sends isPublic on every save of a draft."""
    model = kit.make("ai_model", cast.editor, cast.org)

    result = kit.call(
        f'updateAiModel(input: {{id: {model.pk}, isPublic: true, displayName: "new"}})',
        cast.editor,
        cast.org,
    )

    assert kit.went_through(result), (result.errors, result.data)
    assert kit.name_of(model) == "new"


def test_a_grant_still_publishes_an_individual_dataset(cast: Any) -> None:
    dataset = kit.make("dataset", cast.stranger, None)
    DatasetPermission.objects.create(user=cast.viewer, dataset=dataset, role=cast.roles["admin"])

    assert not kit.went_through(kit.act("dataset", "publish", dataset, cast.other_admin))
    assert kit.went_through(kit.act("dataset", "publish", dataset, cast.viewer))
