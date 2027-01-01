"""The review rules hold on the paths beside the publish and edit mutations."""

import types
from typing import Any
from unittest.mock import patch

import pytest
from rest_framework.test import APIRequestFactory, force_authenticate

from api.models import AIModelVersion, VersionProvider
from api.views.aimodel_execution import call_aimodel, call_aimodel_async
from authorization.models import OrganizationMembership
from tests import review_kit as kit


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
        assert "Only a published" in str(result.errors or result.data), result.data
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
