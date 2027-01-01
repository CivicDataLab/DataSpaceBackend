"""What the organisation activity log records, and what it leaves out."""

import types
from datetime import timedelta
from typing import Any
from unittest import mock

import pytest
from django.core.management import call_command
from django.utils import timezone

from api.models import OrgActivity, UseCase
from api.services import activity_log, activity_mutations
from authorization.models import OrganizationMembership
from tests import activity_kit
from tests import review_kit as kit
from tests.kit import run_graphql


@pytest.fixture(autouse=True)
def log_on(settings: Any) -> None:
    settings.ORG_ACTIVITY_LOG_ENABLED = True


@pytest.fixture
def cast(people: Any) -> types.SimpleNamespace:
    return kit.add_publishers(people)


def actions(**filters: Any) -> list:
    return [(row.action, row.item_type) for row in activity_kit.rows(**filters)]


def latest() -> OrgActivity:
    return activity_kit.rows()[-1]


def ok(mutation: str, user: Any, org: Any) -> Any:
    result = kit.call(mutation, user, org)
    assert kit.went_through(result), (result.errors, result.data)
    return result


# ─── Items ────────────────────────────────────────────────────────────────────

CREATES = {
    "addDataset": ("addDataset", "DATASET"),
    "prompt": ("addDataset(createInput: {datasetType: PROMPT})", "PROMPT_DATASET"),
    "addUseCase": ("addUseCase", "USE_CASE"),
    "addCollaborative": ("addCollaborative", "COLLABORATIVE"),
    "createPublication": ('createPublication(input: {title: "Report"})', "PUBLICATION"),
    "createEvent": ('createEvent(input: {name: "Meet"})', "EVENT"),
    "createAiModel": (
        'createAiModel(input: {modelType: TEXT_GENERATION, provider: CUSTOM, name: "m"})',
        "AI_MODEL",
    ),
}


@pytest.mark.parametrize("mutation,item_type", CREATES.values(), ids=list(CREATES))
def test_create(cast: Any, mutation: str, item_type: str) -> None:
    ok(mutation, cast.editor, cast.org)

    (row,) = activity_kit.rows()
    assert (row.action, row.item_type) == ("CREATE", item_type)
    assert (row.organization_id, row.actor, row.actor_name) == (cast.org.pk, cast.editor, "editor")
    assert row.item_id


@pytest.mark.parametrize("kind", ["chart", "chart_image"])
def test_create_chart(cast: Any, kind: str) -> None:
    dataset = kit._dataset(cast.editor, cast.org)
    mutation = (
        f'addResourceChart(resource: "{dataset.resources.first().pk}")'
        if kind == "chart"
        else f'addResourceChartImage(dataset: "{dataset.pk}")'
    )

    ok(mutation, cast.editor, cast.org)

    assert actions(organization=cast.org) == [("CREATE", kind.upper())]


def test_import(cast: Any) -> None:
    dataset = kit._dataset(cast.editor, cast.org)
    importer = "api.schema.platform_import_schema.import_platform_dataset"

    with mock.patch(importer, return_value=dataset):
        ok(
            'importPlatformDataset(importInput: {platform: GITHUB, identifier: "a/b"})',
            cast.editor,
            cast.org,
        )

    (row,) = activity_kit.rows()
    assert (row.action, row.item_type, row.item_id) == ("CREATE", "DATASET", str(dataset.pk))


def test_a_dataset_grant_is_an_edit_of_the_dataset(cast: Any) -> None:
    dataset = kit._dataset(cast.admin, cast.org)
    grant = (
        f'assignDatasetPermission(input: {{userId: {cast.viewer.pk}, datasetId: "{dataset.pk}", '
        f"roleId: {cast.roles['viewer'].pk}}})"
    )

    result = run_graphql(f"mutation {{ {grant} {{ success }} }}", cast.admin, cast.org)

    assert result.data["assignDatasetPermission"]["success"], result.errors
    (row,) = activity_kit.rows()
    assert (row.action, row.item_id, row.changed_fields) == (
        "EDIT",
        str(dataset.pk),
        ["permissions"],
    )


@pytest.mark.parametrize("mutation", ["createResourceChart", "editResourceChart"])
def test_chart_mutations_name_the_chart_they_made(cast: Any, mutation: str) -> None:
    resource = kit._dataset(cast.editor, cast.org).resources.first()

    result = run_graphql(
        f"""mutation {{ {mutation}(chartInput: {{resource: "{resource.pk}", name: "n"}}) {{
          __typename ... on TypeResourceChart {{ id }} }} }}""",
        cast.editor,
        cast.org,
    )

    assert not result.errors, result.errors
    (row,) = activity_kit.rows()
    assert (row.action, row.item_id) == ("CREATE", result.data[mutation]["id"])


def test_a_failed_purge_keeps_the_row(cast: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(activity_log, "_purged_on", None)

    with mock.patch.object(activity_log, "purge", side_effect=RuntimeError("boom")):
        ok("addDataset", cast.editor, cast.org)

    assert [row.action for row in activity_kit.rows()] == ["CREATE"]


def test_an_individuals_item_is_not_logged(cast: Any) -> None:
    ok("addDataset", cast.stranger, None)

    assert activity_kit.rows() == []


@pytest.mark.parametrize("kind", kit.KINDS)
def test_delete_keeps_the_name(cast: Any, kind: str) -> None:
    item = kit.make(kind, cast.admin, cast.org)
    name = kit.name_of(item)

    assert kit.went_through(kit.act(kind, "delete", item, cast.admin))

    row = latest()
    assert (row.action, row.item_type, row.item_name) == (
        "DELETE",
        activity_kit.item_type_of(kind),
        name,
    )


@pytest.mark.parametrize("kind", kit.KINDS)
def test_publish_and_unpublish(cast: Any, kind: str) -> None:
    item = kit.make(kind, cast.admin, cast.org)
    item_type = activity_kit.item_type_of(kind)

    assert kit.went_through(kit.act(kind, "publish", item, cast.admin))
    assert kit.went_through(kit.act(kind, "unpublish", item, cast.admin))

    assert actions() == [("PUBLISH", item_type), ("UNPUBLISH", item_type)]


def test_review_round_trip(cast: Any) -> None:
    item = kit.make("use_case", cast.editor, cast.org)
    target = f'itemType: USE_CASE, itemId: "{item.pk}"'

    def review(mutation: str, user: Any) -> str:
        result = run_graphql(f"mutation {{ {mutation} {{ id }} }}", user, cast.org)
        assert not result.errors, result.errors
        return str(next(iter(result.data.values()))["id"])

    review(f"submitForReview({target})", cast.editor)
    review(f"withdrawReview({target})", cast.editor)
    pending = review(f"submitForReview({target})", cast.editor)
    review(f'sendBackReview(reviewId: "{pending}", note: "no")', cast.admin)
    pending = review(f"submitForReview({target})", cast.editor)
    review(f'approveReview(reviewId: "{pending}")', cast.admin)
    pending = review(f'requestUnpublish({target}, note: "old")', cast.editor)
    review(f'approveReview(reviewId: "{pending}")', cast.admin)

    assert [(row.action, row.actor) for row in activity_kit.rows()] == [
        ("SUBMIT", cast.editor),
        ("WITHDRAW", cast.editor),
        ("SUBMIT", cast.editor),
        ("SEND_BACK", cast.admin),
        ("SUBMIT", cast.editor),
        ("APPROVE", cast.admin),
        ("PUBLISH", cast.admin),
        ("UNPUBLISH_REQUEST", cast.editor),
        ("APPROVE", cast.admin),
        ("UNPUBLISH", cast.admin),
    ]
    assert {(row.item_type, row.item_id) for row in activity_kit.rows()} == {
        ("USE_CASE", str(item.pk))
    }
    assert all(row.item_name == item.title for row in activity_kit.rows())


# ─── Edits ────────────────────────────────────────────────────────────────────


def edit(item: Any, user: Any, fields: str) -> None:
    ok(f'updateEvent(input: {{id: "{item.pk}", {fields}}})', user, item.organization)


def test_changed_fields_are_the_real_difference(cast: Any) -> None:
    item = kit.make("event", cast.admin, cast.org)

    # location is sent again unchanged
    edit(item, cast.admin, 'name: "New", location: "Pune"')

    assert latest().changed_fields == ["name"]


def test_linked_items_count_as_changes(cast: Any) -> None:
    item = kit.make("use_case", cast.admin, cast.org)

    ok(f'updateUsecaseDatasets(useCaseId: "{item.pk}", datasetIds: [])', cast.admin, cast.org)

    assert latest().changed_fields == ["datasets"]


@pytest.mark.parametrize(
    "mutation,part",
    [
        ("createModelEndpoint", "endpoints"),
        ("deleteAiModelVersion", "versions"),
        ("updateVersionProvider", None),
    ],
)
def test_a_part_is_an_edit_of_its_item(cast: Any, mutation: str, part: Any) -> None:
    item = kit.make("ai_model", cast.admin, cast.org)
    children = kit.children("ai_model", item, cast.admin)

    result = activity_kit.run_guarded(mutation, item, children, cast.admin, cast.org)

    assert kit.went_through(result), (result.errors, result.data)
    row = latest()
    assert (row.action, row.item_type, row.item_id) == ("EDIT", "AI_MODEL", str(item.pk))
    assert row.changed_fields == ([part] if part else [])  # nothing changed in the last


def test_repeat_edits_merge_within_ten_minutes(cast: Any) -> None:
    item = kit.make("event", cast.admin, cast.org)
    edit(item, cast.admin, 'name: "One"')
    first = latest()

    edit(item, cast.admin, 'location: "Delhi"')

    (row,) = activity_kit.rows()
    assert row.pk == first.pk
    assert row.changed_fields == ["location", "name"]
    assert row.created_at > first.created_at
    assert row.item_name == "One"


@pytest.mark.parametrize("difference", ["later", "another member", "another item"])
def test_other_edits_do_not_merge(cast: Any, difference: str) -> None:
    item = kit.make("event", cast.admin, cast.org)
    edit(item, cast.admin, 'name: "One"')
    user = cast.admin
    if difference == "later":
        OrgActivity.objects.update(created_at=timezone.now() - timedelta(minutes=11))
    elif difference == "another member":
        user = cast.org_owner
    else:
        item = kit.make("event", cast.admin, cast.org)

    edit(item, user, 'name: "Two"')

    assert len(activity_kit.rows()) == 2


def test_the_organisation_comes_from_the_item_not_the_header(cast: Any) -> None:
    item = kit.make("use_case", cast.admin, cast.org)

    result = kit.call(f'publishUseCase(useCaseId: "{item.pk}")', cast.superuser, cast.other_org)

    assert kit.went_through(result), (result.errors, result.data)
    assert latest().organization_id == cast.org.pk


# ─── Organisations and members ────────────────────────────────────────────────


def test_organisation_create_edit_delete(cast: Any) -> None:
    ok(
        'createOrganization(input: {name: "New Org", description: "d", '
        "organizationTypes: STARTUP})",
        cast.stranger,
        None,
    )
    org = latest().organization
    assert (latest().action, latest().item_name) == ("CREATE", "New Org")

    ok(f'updateOrganization(input: {{id: "{org.pk}", description: "e"}})', cast.stranger, org)
    assert (latest().action, latest().changed_fields) == ("EDIT", ["description"])

    ok(f'deleteOrganization(organizationId: "{org.pk}")', cast.stranger, org)
    row = latest()
    assert (row.action, row.item_type, row.item_name) == ("DELETE", "ORGANIZATION", "New Org")
    assert row.organization_id is None


def test_members(cast: Any) -> None:
    target = cast.stranger
    editor, viewer = cast.roles["editor"].pk, cast.roles["viewer"].pk

    for mutation in (
        f"addUserToOrganization(input: {{userId: {target.pk}, roleId: {editor}}})",
        f"assignOrganizationRole(input: {{userId: {target.pk}, roleId: {viewer}}})",
        f"removeUserFromOrganization(input: {{userId: {target.pk}, roleId: {viewer}}})",
    ):
        selection = "{ success }"
        result = run_graphql(f"mutation {{ {mutation} {selection} }}", cast.admin, cast.org)
        assert not result.errors, result.errors

    assert [(r.action, r.item_id, r.item_name, r.changed_fields) for r in activity_kit.rows()] == [
        ("MEMBER_ADD", str(target.pk), "stranger", []),
        ("MEMBER_ROLE", str(target.pk), "stranger", ["role"]),
        ("MEMBER_REMOVE", str(target.pk), "stranger", []),
    ]
    assert not OrganizationMembership.objects.filter(user=target).exists()


def test_an_email_login_name_is_not_shown(cast: Any) -> None:
    cast.editor.username = "someone@example.org"
    cast.editor.save()

    ok("addDataset", cast.editor, cast.org)

    assert latest().actor_name == "someone"


# ─── What is not recorded ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "mutation,who",
    [
        ('publishEvent(eventId: "{id}")', "editor"),  # raises
        ('updateEvent(input: {{id: "{id}", name: "x"}})', "stranger"),  # success: false
        ('publishDataset(datasetId: "{id}")', "admin"),  # no such dataset
        ('deleteDataset(datasetId: "{id}")', "admin"),
    ],
)
def test_a_failed_mutation_is_not_recorded(cast: Any, mutation: str, who: str) -> None:
    item = kit.make("event", cast.admin, cast.org)

    result = kit.call(mutation.format(id=item.pk), getattr(cast, who), cast.org)

    assert not kit.went_through(result)
    assert activity_kit.rows() == []


def test_each_root_field_is_recorded_on_its_own(cast: Any) -> None:
    item = kit.make("event", cast.admin, cast.org)
    result = run_graphql(
        f"""mutation {{
          bad: publishEvent(eventId: "00000000-0000-0000-0000-000000000000") {{ success }}
          good: updateEvent(input: {{id: "{item.pk}", name: "x"}}) {{ success }}
        }}""",
        cast.admin,
        cast.org,
    )

    assert result.data["good"]["success"], result.errors
    assert actions() == [("EDIT", "EVENT")]


def test_platform_mutations_are_not_recorded(cast: Any) -> None:
    result = run_graphql('mutation { updateUser(input: {bio: "b"}) { id } }', cast.admin, cast.org)

    assert not result.errors
    assert activity_kit.rows() == []


def test_no_values_or_secrets_are_stored(cast: Any) -> None:
    item = kit.make("ai_model", cast.admin, cast.org)
    children = kit.children("ai_model", item, cast.admin)

    ok(
        f'updateVersionProvider(input: {{id: {children.provider}, apiKey: "sk-secret-123"}})',
        cast.admin,
        cast.org,
    )
    ok(
        f'updateAiModel(input: {{id: {item.pk}, description: "private words"}})',
        cast.admin,
        cast.org,
    )

    stored = str(list(OrgActivity.objects.values()))
    assert "sk-secret-123" not in stored and "private words" not in stored
    assert latest().changed_fields == ["description", "providers"]


def test_flag_off_records_nothing(cast: Any, settings: Any) -> None:
    settings.ORG_ACTIVITY_LOG_ENABLED = False

    ok("addDataset", cast.editor, cast.org)
    activity_log.record(cast.org.pk, cast.editor, "EDIT", "DATASET", "1", "x")
    activity_log.record_download(kit._dataset(cast.editor, cast.org), cast.editor)

    assert activity_kit.rows() == []


@pytest.mark.parametrize(
    "target,attribute",
    [
        (OrgActivity, "save"),  # the write
        (activity_mutations, "_content"),  # reading the object first
    ],
)
def test_a_logging_failure_does_not_break_the_action(
    cast: Any, target: Any, attribute: str
) -> None:
    item = kit.make("event", cast.admin, cast.org)

    with mock.patch.object(target, attribute, side_effect=RuntimeError("boom")):
        edit(item, cast.admin, 'name: "Saved"')

    assert kit.name_of(item) == "Saved"
    assert activity_kit.rows() == []


def test_a_failing_query_leaves_the_transaction_usable(cast: Any) -> None:
    # A NOT NULL violation inside the savepoint must not poison the outer one
    activity_log.record(cast.org.pk, cast.editor, None, "DATASET", "1", "x")  # type: ignore[arg-type]

    assert UseCase.objects.count() == 0
    assert activity_kit.rows() == []


# ─── Retention ────────────────────────────────────────────────────────────────


def _aged(cast: Any, days: int) -> None:
    OrgActivity.objects.create(
        organization=cast.org,
        actor_name="a",
        action="EDIT",
        item_type="DATASET",
        item_id=str(days),
        created_at=timezone.now() - timedelta(days=days),
    )


def test_purge_command(cast: Any) -> None:
    _aged(cast, 364)
    _aged(cast, 366)

    call_command("purge_org_activity")

    assert [row.item_id for row in activity_kit.rows()] == ["364"]


def test_recording_purges_once_a_day(cast: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(activity_log, "_purged_on", None)
    _aged(cast, 366)

    ok("addDataset", cast.editor, cast.org)
    assert [row.action for row in activity_kit.rows()] == ["CREATE"]

    _aged(cast, 366)
    ok("addDataset", cast.editor, cast.org)
    assert len(activity_kit.rows()) == 3
