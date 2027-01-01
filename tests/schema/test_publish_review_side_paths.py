"""The review rules hold on the paths beside the publish and edit mutations."""

import types
from typing import Any
from unittest.mock import patch

import pytest
from rest_framework.test import APIRequestFactory, force_authenticate

from api.models import AIModel, AIModelVersion, Dataset, PromptDataset, VersionProvider
from api.utils.publish_access import CHART_IN_REVIEW, LOCKED
from api.views.aimodel_execution import call_aimodel, call_aimodel_async
from authorization.models import OrganizationMembership
from tests import review_kit as kit
from tests.kit import run_graphql


@pytest.fixture
def cast(people: Any) -> types.SimpleNamespace:
    return kit.add_publishers(people)


# Calling a model runs it on the organisation's provider key


def _call(view: Any, model: Any, user: Any) -> int:
    request = APIRequestFactory().post("/", {"input_text": "hi"}, format="json")
    force_authenticate(request, user=user)
    with patch("api.views.aimodel_execution.ModelAPIClient") as client:
        client.return_value.call.return_value = {"success": True}
        return view(request, model_id=str(model.pk)).status_code


def _callable_model(cast: Any, org: Any, live: bool) -> Any:
    model = kit.make("ai_model", cast.editor, org, live=live)
    model.is_public = True  # saved on drafts by the details page
    model.save()
    version = AIModelVersion.objects.create(ai_model=model, version="1", is_latest=True)
    VersionProvider.objects.create(version=version, provider="CUSTOM", is_primary=True)
    return model


VIEWS = [(call_aimodel, 200), (call_aimodel_async, 202)]


@pytest.mark.parametrize("view,done", VIEWS)
@pytest.mark.parametrize("who", ["stranger", "other_admin"])
def test_an_unpublished_organisation_model_is_not_open(
    cast: Any, view: Any, done: int, who: str
) -> None:
    model = _callable_model(cast, cast.org, live=False)
    kit.set_pending("ai_model", model, cast.editor)

    assert _call(view, model, getattr(cast, who)) == 403


@pytest.mark.parametrize("view,done", VIEWS)
@pytest.mark.parametrize("who", ["editor", "admin", "viewer", "superuser"])
def test_members_call_an_unpublished_model(cast: Any, view: Any, done: int, who: str) -> None:
    model = _callable_model(cast, cast.org, live=False)

    assert _call(view, model, getattr(cast, who)) == done


@pytest.mark.parametrize("view,done", VIEWS)
@pytest.mark.parametrize("org,live", [("org", True), (None, False)])
def test_published_and_individual_models_are_unchanged(
    cast: Any, view: Any, done: int, org: Any, live: bool
) -> None:
    model = _callable_model(cast, org and cast.org, live=live)

    assert _call(view, model, cast.stranger) == done


# Into an organisation's use case or collaborative: published, or its own drafts

LINKS = {
    "dataset-use_case": (
        "use_case",
        "dataset",
        "datasets",
        'addDatasetToUseCase(useCaseId: "{c}", datasetId: "{i}")',
        'updateUsecaseDatasets(useCaseId: "{c}", datasetIds: [{ids}])',
    ),
    "dataset-collaborative": (
        "collaborative",
        "dataset",
        "datasets",
        'addDatasetToCollaborative(collaborativeId: "{c}", datasetId: "{i}")',
        'updateCollaborativeDatasets(collaborativeId: "{c}", datasetIds: [{ids}])',
    ),
    "use_case-collaborative": (
        "collaborative",
        "use_case",
        "use_cases",
        'addUsecaseToCollaborative(collaborativeId: "{c}", usecaseId: "{i}")',
        'updateCollaborativeUseCases(collaborativeId: "{c}", useCaseIds: [{ids}])',
    ),
}


def _link(cast: Any, document: str, **ids: Any) -> Any:
    return kit.call(document.format(**ids), cast.editor, cast.org)


def _draft_elsewhere(cast: Any, item_kind: str, owner: str) -> Any:
    """A draft the editor can see: their own individual one, or one of another
    organisation they also belong to."""
    if owner == "individual":
        return kit.make(item_kind, cast.editor, None)
    OrganizationMembership.objects.create(
        user=cast.editor, organization=cast.other_org, role=cast.roles["editor"]
    )
    return kit.make(item_kind, cast.editor, cast.other_org)


@pytest.mark.parametrize("owner", ["individual", "other_org"])
@pytest.mark.parametrize("link", LINKS)
def test_a_draft_from_elsewhere_is_not_linked(cast: Any, link: str, owner: str) -> None:
    container_kind, item_kind, field, add, replace = LINKS[link]
    container = kit.make(container_kind, cast.editor, cast.org)
    draft = _draft_elsewhere(cast, item_kind, owner)
    before = set(getattr(container, field).all())

    for result in (
        _link(cast, add, c=container.pk, i=draft.pk),
        _link(cast, replace, c=container.pk, ids=f'"{draft.pk}"'),
    ):
        assert "Only a published" in str(result.errors), (result.errors, result.data)
    assert set(getattr(container, field).all()) == before


@pytest.mark.parametrize("link", LINKS)
def test_own_drafts_and_any_published_item_are_linked(cast: Any, link: str) -> None:
    container_kind, item_kind, field, add, replace = LINKS[link]
    container = kit.make(container_kind, cast.editor, cast.org)
    own = kit.make(item_kind, cast.editor, cast.org)
    theirs = kit.make(item_kind, cast.other_admin, cast.other_org, live=True)
    getattr(container, field).clear()

    assert kit.went_through(_link(cast, add, c=container.pk, i=own.pk))
    assert kit.went_through(_link(cast, add, c=container.pk, i=theirs.pk))

    assert set(getattr(container, field).all()) == {own, theirs}


@pytest.mark.parametrize("link", LINKS)
def test_a_publisher_links_their_own_individual_draft(cast: Any, link: str) -> None:
    container_kind, item_kind, field, add, _replace = LINKS[link]
    container = kit.make(container_kind, cast.admin, cast.org)
    draft = kit.make(item_kind, cast.admin, None)
    getattr(container, field).clear()

    result = kit.call(add.format(c=container.pk, i=draft.pk), cast.admin, cast.org)

    assert kit.went_through(result), (result.errors, result.data)
    assert set(getattr(container, field).all()) == {draft}


@pytest.mark.parametrize("link", LINKS)
def test_replacing_the_list_keeps_an_existing_link(cast: Any, link: str) -> None:
    container_kind, item_kind, field, _add, replace = LINKS[link]
    container = kit.make(container_kind, cast.editor, cast.org)
    old = kit.make(item_kind, cast.editor, None)  # linked before this rule
    getattr(container, field).set([old])

    result = _link(cast, replace, c=container.pk, ids=f'"{old.pk}"')

    assert kit.went_through(result), (result.errors, result.data)
    assert set(getattr(container, field).all()) == {old}


@pytest.mark.parametrize("link", LINKS)
def test_an_individual_container_links_as_before(cast: Any, link: str) -> None:
    container_kind, item_kind, field, add, _replace = LINKS[link]
    container = kit.make(container_kind, cast.stranger, None)
    draft = kit.make(item_kind, cast.stranger, None)

    result = kit.call(add.format(c=container.pk, i=draft.pk), cast.stranger, None)

    assert kit.went_through(result), (result.errors, result.data)
    assert draft in getattr(container, field).all()


# An edit in flight when the item is published does not put it back to draft

# kind -> (something the resolver calls after reading the item, the edit)
IN_FLIGHT = {
    "dataset": (
        "api.schema.dataset_schema._tag_length_error",
        'updateDataset(updateDatasetInput: {{dataset: "{id}", title: "changed"}})',
    ),
    "use_case": (
        "api.schema.usecase_schema.url_error",
        'updateUseCase(data: {{id: "{id}", title: "changed", platformUrl: "https://a.org"}})',
    ),
    "collaborative": (
        "api.schema.collaborative_schema.date_order_error",
        'updateCollaborative(data: {{id: "{id}", title: "changed", startedOn: "2024-01-01"}})',
    ),
}


def _publish_during(item: Any, target: str) -> Any:
    def publish(*args: Any, **kwargs: Any) -> None:
        type(item).objects.filter(pk=item.pk).update(status="PUBLISHED")

    return patch(target, side_effect=publish)


@pytest.mark.parametrize("kind", IN_FLIGHT)
def test_an_edit_in_flight_keeps_the_item_published(cast: Any, kind: str) -> None:
    item = kit.make(kind, cast.editor, cast.org)
    target, edit = IN_FLIGHT[kind]

    with _publish_during(item, target):
        result = kit.call(edit.format(id=item.pk), cast.editor, cast.org)

    assert kit.went_through(result), (result.errors, result.data)
    assert kit.is_published(item)
    assert kit.name_of(item) == "changed"


@pytest.mark.parametrize("kind", kit.KINDS)
def test_saving_a_stale_item_keeps_the_new_state(cast: Any, kind: str) -> None:
    item = kit.make(kind, cast.editor, cast.org)
    stale = type(item).objects.get(pk=item.pk)
    assert kit.went_through(kit.act(kind, "publish", item, cast.admin))

    stale.save()

    assert kit.is_published(item)
    # what signals (search index) and the response see
    item.refresh_from_db()
    assert stale.status == item.status


@pytest.mark.parametrize("kind", kit.KINDS)
def test_a_state_change_is_still_saved(cast: Any, kind: str) -> None:
    item = kit.make(kind, cast.editor, cast.org)
    loaded = type(item).objects.get(pk=item.pk)
    field, published, draft = (
        ("status", "ACTIVE", "REGISTERED")
        if kind == "ai_model"
        else ("status", "PUBLISHED", "DRAFT")
    )

    # Back and forth on one instance: each change is compared with the last save
    for value in (published, draft, published):
        setattr(loaded, field, value)
        loaded.save()
        item.refresh_from_db()
        assert item.status == value

    type(item).objects.filter(pk=item.pk).update(status=draft)
    loaded.refresh_from_db()
    loaded.save()
    item.refresh_from_db()
    assert item.status == draft


def test_a_prompt_dataset_keeps_its_state_too(cast: Any) -> None:
    prompt = PromptDataset.objects.create(title="p", organization=cast.org, user=cast.editor)
    stale = PromptDataset.objects.get(pk=prompt.pk)
    Dataset.objects.filter(pk=prompt.pk).update(status="PUBLISHED")

    stale.title = "changed"
    stale.save()

    stored = Dataset.objects.get(pk=prompt.pk)
    assert (stored.title, stored.status) == ("changed", "PUBLISHED")


def test_saving_a_deleted_item_still_writes_it(cast: Any) -> None:
    dataset = kit.make("dataset", cast.editor, cast.org)
    loaded = Dataset.objects.get(pk=dataset.pk)
    Dataset.objects.filter(pk=dataset.pk).delete()

    loaded.save()

    assert Dataset.objects.filter(pk=dataset.pk).exists()


def test_model_state_fields_are_written_together(cast: Any) -> None:
    """Two saves must not mix into a published model that neither of them set."""
    model = kit.make("ai_model", cast.editor, cast.org)
    first = AIModel.objects.get(pk=model.pk)
    second = AIModel.objects.get(pk=model.pk)

    first.status = "ACTIVE"
    first.save()
    second.is_public = second.is_active = True
    second.save()

    model.refresh_from_db()
    assert (model.status, model.is_public, model.is_active) == ("REGISTERED", True, True)


# Files are not added to a dataset published while they upload


def test_publishing_during_an_upload_stops_the_next_file(cast: Any) -> None:
    dataset = kit.make("dataset", cast.editor, cast.org)
    target = "api.schema.resource_schema._validate_file_details_and_update_format"

    with _publish_during(dataset, target):
        result = kit.call(
            f'createFileResources(fileResourceInput: {{dataset: "{dataset.pk}", '
            "files: [$first, $second]})",
            cast.editor,
            cast.org,
            {"first": kit.upload(), "second": kit.upload()},
            types_="$first: Upload!, $second: Upload!",
        )

    assert LOCKED in str(result.errors), (result.errors, result.data)
    assert dataset.resources.count() == 2  # the one it had, and the file before publishing


# A chart waiting for review keeps its data

REMOVALS = {
    "delete_dataset": 'deleteDataset(datasetId: "{dataset}")',
    "delete_file": 'deleteFileResource(resourceId: "{resource}")',
    "replace_file": 'updateFileResource(fileResourceInput: {{id: "{resource}", file: $file}})',
}


def _remove(cast: Any, removal: str, chart: Any, who: Any) -> Any:
    resource = chart.resource
    document = REMOVALS[removal].format(dataset=resource.dataset_id, resource=resource.pk)
    if removal != "replace_file":
        return kit.call(document, who, cast.org)
    return kit.call(document, who, cast.org, {"file": kit.upload()}, types_="$file: Upload!")


@pytest.mark.parametrize("removal", REMOVALS)
def test_the_data_of_a_pending_chart_stays(cast: Any, removal: str) -> None:
    chart = kit.make("chart", cast.editor, cast.org)
    kit.set_pending("chart", chart, cast.editor)

    result = _remove(cast, removal, chart, cast.editor)

    assert CHART_IN_REVIEW in str(result.errors), (result.errors, result.data)
    assert type(chart).objects.filter(pk=chart.pk, resource=chart.resource).exists()


@pytest.mark.parametrize("removal", REMOVALS)
def test_a_publisher_may_remove_it(cast: Any, removal: str) -> None:
    chart = kit.make("chart", cast.editor, cast.org)
    kit.set_pending("chart", chart, cast.editor)

    result = _remove(cast, removal, chart, cast.admin)

    assert kit.went_through(result), (result.errors, result.data)


@pytest.mark.parametrize("removal", REMOVALS)
def test_a_published_chart_does_not_hold_its_draft_dataset(cast: Any, removal: str) -> None:
    """Unpublish, edit, resubmit keeps working."""
    chart = kit.make("chart", cast.editor, cast.org, live=True)

    result = _remove(cast, removal, chart, cast.editor)

    assert kit.went_through(result), (result.errors, result.data)


def test_a_pending_chart_image_keeps_its_dataset(cast: Any) -> None:
    image = kit.make("chart_image", cast.editor, cast.org)
    kit.set_pending("chart_image", image, cast.editor)
    document = REMOVALS["delete_dataset"].format(dataset=image.dataset_id)

    result = kit.call(document, cast.editor, cast.org)

    assert CHART_IN_REVIEW in str(result.errors), (result.errors, result.data)
    assert Dataset.objects.filter(pk=image.dataset_id).exists()


# The review list follows the item


def test_a_moved_item_leaves_the_review_list(cast: Any) -> None:
    moved = kit.make("dataset", cast.editor, cast.org)
    kept = kit.make("dataset", cast.editor, cast.org)
    for item in (moved, kept):
        kit.set_pending("dataset", item, cast.editor)
    Dataset.objects.filter(pk=moved.pk).update(organization=cast.other_org)

    result = run_graphql("query { publishReviews { itemId } }", cast.admin, cast.org)

    assert [r["itemId"] for r in result.data["publishReviews"]] == [str(kept.pk)], result.errors
