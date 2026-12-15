"""AI model providers refuse an `hfModelClass` or `framework` that is not one of its choices.

Root cause: `CreateVersionProviderInput` / `UpdateVersionProviderInput` take both fields
as a plain `str`, and mutations save without `full_clean`, so the model's `HFModelClass`
and `AIModelFramework` choices were never applied (#364). `updateVersionProvider` with
`hfModelClass: "zz-NotAModelClass"` answered success and stored it. `framework` only
looked checked: a value over its 10-character column failed in Postgres, a short one like
`"jax"` was saved.

Fix: `_provider_checks` in `api/schema/aimodel_schema.py` refuses both with
`choice_error` before anything is saved. An empty value still clears the field.
"""

import types

import pytest
from django.test import RequestFactory

from api.models import AIModel, AIModelVersion, VersionProvider
from api.schema.schema import schema
from api.utils.enums import AIModelFramework, HFModelClass
from authorization.models import User

# GraphQL field -> (model field, a valid value, an invalid value)
FIELDS = {
    "hfModelClass": ("hf_model_class", HFModelClass.SEQ2SEQ_LM.value, "zz-NotAModelClass"),
    "framework": ("framework", AIModelFramework.PYTORCH.value, "jax"),
}

UPDATE = """
mutation($i: UpdateVersionProviderInput!) {
  updateVersionProvider(input: $i) { success errors { nonFieldErrors } }
}
"""
CREATE = """
mutation($i: CreateVersionProviderInput!) {
  createVersionProvider(input: $i) { success errors { nonFieldErrors } }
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
def version(owner):
    model = AIModel.objects.create(
        name="m", display_name="M", model_type="TRANSLATION", provider="HUGGINGFACE", user=owner
    )
    return AIModelVersion.objects.create(ai_model=model, version="1.0")


@pytest.fixture
def provider(version):
    return VersionProvider.objects.create(version=version, provider="HUGGINGFACE")


@pytest.mark.parametrize("field", FIELDS)
def test_update_refuses_an_unknown_value(owner, provider, field):
    column, _, invalid = FIELDS[field]
    before = getattr(provider, column)

    result = run(owner, UPDATE, i={"id": provider.id, field: invalid})

    payload = result.data["updateVersionProvider"]
    assert payload["success"] is False
    assert "must be one of:" in payload["errors"]["nonFieldErrors"][0]
    provider.refresh_from_db()
    assert getattr(provider, column) == before


@pytest.mark.parametrize("field", FIELDS)
def test_create_refuses_an_unknown_value(owner, version, field):
    _, _, invalid = FIELDS[field]

    result = run(
        owner, CREATE, i={"versionId": version.id, "provider": "HUGGINGFACE", field: invalid}
    )

    payload = result.data["createVersionProvider"]
    assert payload["success"] is False
    assert "must be one of:" in payload["errors"]["nonFieldErrors"][0]
    assert not VersionProvider.objects.filter(version=version).exists()


@pytest.mark.parametrize("field", FIELDS)
def test_update_saves_a_known_value(owner, provider, field):
    column, valid, _ = FIELDS[field]

    result = run(owner, UPDATE, i={"id": provider.id, field: valid})

    assert result.data["updateVersionProvider"]["success"] is True, result
    provider.refresh_from_db()
    assert getattr(provider, column) == valid


@pytest.mark.parametrize("field", FIELDS)
def test_create_saves_a_known_value(owner, version, field):
    column, valid, _ = FIELDS[field]

    result = run(
        owner, CREATE, i={"versionId": version.id, "provider": "HUGGINGFACE", field: valid}
    )

    assert result.data["createVersionProvider"]["success"] is True, result
    assert getattr(VersionProvider.objects.get(version=version), column) == valid


@pytest.mark.parametrize("field", FIELDS)
def test_empty_value_clears_the_field(owner, provider, field):
    column, valid, _ = FIELDS[field]
    VersionProvider.objects.filter(id=provider.id).update(**{column: valid})

    result = run(owner, UPDATE, i={"id": provider.id, field: ""})

    assert result.data["updateVersionProvider"]["success"] is True, result
    provider.refresh_from_db()
    assert not getattr(provider, column)


def test_refused_update_changes_nothing_else(owner, provider):
    result = run(
        owner,
        UPDATE,
        i={"id": provider.id, "providerModelId": "new-model", "hfModelClass": "zz-Nope"},
    )

    assert result.data["updateVersionProvider"]["success"] is False
    provider.refresh_from_db()
    assert provider.provider_model_id != "new-model"
