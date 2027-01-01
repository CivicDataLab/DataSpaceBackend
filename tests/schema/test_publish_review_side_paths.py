"""The review rules hold on the paths beside the publish and edit mutations."""

import types
from typing import Any
from unittest.mock import patch

import pytest
from rest_framework.test import APIRequestFactory, force_authenticate

from api.models import AIModelVersion, VersionProvider
from api.views.aimodel_execution import call_aimodel, call_aimodel_async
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
