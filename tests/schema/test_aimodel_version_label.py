"""AI model version labels must be non-blank and unique within the model.

Root cause: `createAiModelVersion` saved `input.version` as sent, so `version: ""` was
stored as a version with no label. A label the model already had hit the
`unique_together = ["ai_model", "version"]` rule, and `format_integrity_error` split the
database's text at its first colon. The "field" was the constraint text, `nonFieldErrors`
was null, and the wizard had no message to show (DataSpaceBackend #349).
`updateAiModelVersion` had the same two gaps.

Fix: both mutations trim the label, refuse a blank one, and refuse one another version of
the same model has, with a message in `nonFieldErrors` and before anything is saved. An
update may resend a label that is already blank, like other `blank_error` checks.
"""

import types

import pytest
from django.test import RequestFactory

from api.models import AIModel, AIModelVersion
from api.schema.schema import schema
from authorization.models import User

CREATE = """
mutation($i: CreateAIModelVersionInput!) {
  createAiModelVersion(input: $i) {
    success
    errors { nonFieldErrors fieldErrors { field messages } }
    data { version }
  }
}
"""
UPDATE = """
mutation($i: UpdateAIModelVersionInput!) {
  updateAiModelVersion(input: $i) {
    success
    errors { nonFieldErrors fieldErrors { field messages } }
    data { version }
  }
}
"""


def run(user, query, **variables):
    request = RequestFactory().post("/api/graphql")
    request.user = user
    request.context = {}
    ctx = types.SimpleNamespace(request=request, user=user, context={}, response=None)
    return schema.execute_sync(query, variable_values=variables, context_value=ctx)


@pytest.fixture
def owner(db):
    return User.objects.create(username="owner", keycloak_id="owner")


@pytest.fixture
def model(owner):
    return AIModel.objects.create(
        name="m", display_name="M", model_type="TRANSLATION", provider="OPENAI", user=owner
    )


@pytest.fixture
def version(model):
    return AIModelVersion.objects.create(ai_model=model, version="1.0")


def refused(result, mutation):
    assert result.errors is None, result.errors
    payload = result.data[mutation]
    assert payload["success"] is False
    assert payload["errors"]["fieldErrors"] is None
    return payload["errors"]["nonFieldErrors"]


@pytest.mark.parametrize("label", ["", "   ", "\t\n"])
def test_create_refuses_a_blank_label(owner, model, label):
    result = run(owner, CREATE, i={"modelId": model.id, "version": label})

    assert refused(result, "createAiModelVersion") == ["Version cannot be blank."]
    assert not AIModelVersion.objects.filter(ai_model=model).exists()


def test_create_refuses_a_duplicate_label_with_a_message(owner, version):
    result = run(owner, CREATE, i={"modelId": version.ai_model_id, "version": " 1.0 "})

    assert refused(result, "createAiModelVersion") == ["Version 1.0 already exists for this model."]
    assert AIModelVersion.objects.filter(ai_model=version.ai_model).count() == 1


def test_create_trims_the_label(owner, model):
    result = run(owner, CREATE, i={"modelId": model.id, "version": " 2.0\n"})

    assert result.data["createAiModelVersion"]["success"] is True, result
    assert result.data["createAiModelVersion"]["data"]["version"] == "2.0"


def test_same_label_on_another_model_is_allowed(owner, version):
    other = AIModel.objects.create(
        name="m2", display_name="M2", model_type="TRANSLATION", provider="OPENAI", user=owner
    )

    result = run(owner, CREATE, i={"modelId": other.id, "version": "1.0"})

    assert result.data["createAiModelVersion"]["success"] is True, result


def test_update_refuses_a_blank_label(owner, version):
    result = run(owner, UPDATE, i={"id": version.id, "version": "  "})

    assert refused(result, "updateAiModelVersion") == ["Version cannot be blank."]
    version.refresh_from_db()
    assert version.version == "1.0"


def test_update_refuses_another_versions_label(owner, version):
    second = AIModelVersion.objects.create(ai_model=version.ai_model, version="2.0")

    result = run(owner, UPDATE, i={"id": second.id, "version": "1.0"})

    assert refused(result, "updateAiModelVersion") == ["Version 1.0 already exists for this model."]
    second.refresh_from_db()
    assert second.version == "2.0"


def test_update_may_resend_its_own_label(owner, version):
    result = run(owner, UPDATE, i={"id": version.id, "version": "1.0", "versionNotes": "n"})

    assert result.data["updateAiModelVersion"]["success"] is True, result


def test_update_may_resend_a_label_that_is_already_blank(owner, model):
    # Saved before this fix; refusing it would block every other edit of the version.
    blank = AIModelVersion.objects.create(ai_model=model, version="")

    result = run(owner, UPDATE, i={"id": blank.id, "version": "", "versionNotes": "n"})

    assert result.data["updateAiModelVersion"]["success"] is True, result
