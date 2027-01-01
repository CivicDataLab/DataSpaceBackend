"""An AI model provider must have the credentials its auth type needs (#363).

Root cause: `createVersionProvider` / `updateVersionProvider` saved any auth type with no
API key and no auth header, and `publishAiModelVersion` published such a version. The
model client only adds the auth header when a key is saved, so every call to the model
went out without credentials and failed with 401.

Fix: `credentials_error` in `api/utils/aimodel_credentials.py` refuses a provider whose auth
type needs a credential and has neither an API key nor a value for the auth header in its
headers; Basic auth needs `username:password`. Updates are checked on the values the
provider ends up with, only when they send the auth type, key or headers, so other edits
to providers saved before this check still work. Publishing a version checks its active
providers, and so does publishing the model with `updateAiModel` (status, isPublic,
isActive): that is what makes it public, and calls run on its latest version. No
authentication and Hugging Face providers (token optional) need nothing.
"""

import types

import pytest
from django.test import RequestFactory

from api.models import AIModel, AIModelVersion, VersionProvider
from api.schema.schema import schema
from authorization.models import User

CREATE = """
mutation($i: CreateVersionProviderInput!) {
  createVersionProvider(input: $i) { success errors { nonFieldErrors } }
}
"""
UPDATE = """
mutation($i: UpdateVersionProviderInput!) {
  updateVersionProvider(input: $i) { success errors { nonFieldErrors } }
}
"""
PUBLISH = """
mutation($v: Int!) {
  publishAiModelVersion(versionId: $v) { success errors { nonFieldErrors } }
}
"""

PUBLISH_MODEL = """
mutation($i: UpdateAIModelInput!) {
  updateAiModel(input: $i) { success errors { nonFieldErrors } }
}
"""
PUBLISHED = {"status": "ACTIVE", "isPublic": True, "isActive": True}

NEEDS_KEY = ["BEARER", "API_KEY", "BASIC", "OAUTH2", "CUSTOM"]
KEY = "sk-test-not-a-real-key"


def run(user, query, **variables):
    request = RequestFactory().post("/api/graphql")
    request.user = user
    request.context = {}
    ctx = types.SimpleNamespace(request=request, user=user, context={}, response=None)
    return schema.execute_sync(query, variable_values=variables, context_value=ctx)


def refused(result, mutation):
    payload = result.data[mutation]
    assert payload["success"] is False, result
    return payload["errors"]["nonFieldErrors"][0]


@pytest.fixture
def owner(db):
    return User.objects.create(username="owner", keycloak_id="owner")


@pytest.fixture
def version(owner):
    model = AIModel.objects.create(
        name="m", display_name="M", model_type="TRANSLATION", provider="OPENAI", user=owner
    )
    return AIModelVersion.objects.create(ai_model=model, version="1.0")


@pytest.fixture
def provider(version):
    """Saved before the check: Bearer auth with no key."""
    return VersionProvider.objects.create(version=version, provider="OPENAI")


def create(owner, version, **fields):
    return run(owner, CREATE, i={"versionId": version.id, "provider": "OPENAI", **fields})


# ─── Creating ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("auth", NEEDS_KEY)
def test_create_without_credentials_is_refused(owner, version, auth):
    message = refused(create(owner, version, apiAuthType=auth), "createVersionProvider")

    assert "API key is required" in message
    assert not VersionProvider.objects.filter(version=version).exists()


def test_create_without_auth_type_defaults_to_bearer_and_needs_a_key(owner, version):
    refused(create(owner, version), "createVersionProvider")


def test_blank_key_is_no_credential(owner, version):
    refused(create(owner, version, apiKey="   "), "createVersionProvider")


@pytest.mark.parametrize("auth", ["BEARER", "API_KEY", "OAUTH2", "CUSTOM"])
def test_create_with_a_key_is_saved(owner, version, auth):
    result = create(owner, version, apiAuthType=auth, apiKey=KEY)

    assert result.data["createVersionProvider"]["success"] is True, result


def test_basic_auth_needs_username_and_password(owner, version):
    message = refused(
        create(owner, version, apiAuthType="BASIC", apiKey="justatoken"), "createVersionProvider"
    )

    assert "username:password" in message


def test_basic_auth_with_username_and_password_is_saved(owner, version):
    result = create(owner, version, apiAuthType="BASIC", apiKey="user:secret")

    assert result.data["createVersionProvider"]["success"] is True, result


@pytest.mark.parametrize("header", ["Authorization", "authorization"])
def test_credential_in_the_auth_header_is_enough(owner, version, header):
    result = create(owner, version, apiHeaders={header: "Bearer abc"})

    assert result.data["createVersionProvider"]["success"] is True, result


def test_other_headers_are_no_credential(owner, version):
    refused(create(owner, version, apiHeaders={"X-Trace": "1"}), "createVersionProvider")


def test_no_authentication_needs_nothing(owner, version):
    result = create(owner, version, apiAuthType="NONE")

    assert result.data["createVersionProvider"]["success"] is True, result


def test_hugging_face_token_is_optional(owner, version):
    result = run(owner, CREATE, i={"versionId": version.id, "provider": "HUGGINGFACE"})

    assert result.data["createVersionProvider"]["success"] is True, result


# ─── Updating ─────────────────────────────────────────────────────────────────


def test_switching_to_an_auth_type_without_a_key_is_refused(owner, version):
    saved = VersionProvider.objects.create(version=version, provider="OPENAI", api_auth_type="NONE")

    refused(
        run(owner, UPDATE, i={"id": saved.id, "apiAuthType": "API_KEY"}), "updateVersionProvider"
    )

    saved.refresh_from_db()
    assert saved.api_auth_type == "NONE"


def test_clearing_the_key_is_refused(owner, version):
    saved = VersionProvider.objects.create(version=version, provider="OPENAI", api_key=KEY)

    refused(run(owner, UPDATE, i={"id": saved.id, "apiKey": ""}), "updateVersionProvider")

    saved.refresh_from_db()
    assert saved.api_key == KEY


def test_switching_to_basic_checks_the_saved_key(owner, version):
    saved = VersionProvider.objects.create(version=version, provider="OPENAI", api_key=KEY)

    message = refused(
        run(owner, UPDATE, i={"id": saved.id, "apiAuthType": "BASIC"}), "updateVersionProvider"
    )

    assert "username:password" in message


def test_adding_a_key_to_a_provider_without_one_is_saved(owner, provider):
    result = run(owner, UPDATE, i={"id": provider.id, "apiKey": KEY})

    assert result.data["updateVersionProvider"]["success"] is True, result


def test_other_edits_to_a_provider_without_credentials_still_work(owner, provider):
    result = run(owner, UPDATE, i={"id": provider.id, "isActive": False})

    assert result.data["updateVersionProvider"]["success"] is True, result


# ─── Publishing ───────────────────────────────────────────────────────────────


def test_publishing_with_a_provider_without_credentials_is_refused(owner, version, provider):
    message = refused(run(owner, PUBLISH, v=version.id), "publishAiModelVersion")

    assert "API key is required" in message
    version.refresh_from_db()
    assert version.status != "ACTIVE"


def test_inactive_provider_does_not_block_publishing(owner, version, provider):
    VersionProvider.objects.filter(id=provider.id).update(is_active=False)

    result = run(owner, PUBLISH, v=version.id)

    assert result.data["publishAiModelVersion"]["success"] is True, result


def test_publishing_with_credentials_is_allowed(owner, version, provider):
    VersionProvider.objects.filter(id=provider.id).update(api_key=KEY)

    result = run(owner, PUBLISH, v=version.id)

    assert result.data["publishAiModelVersion"]["success"] is True, result
    version.refresh_from_db()
    assert version.status == "ACTIVE"


def publish_model(owner, version, **fields):
    return run(owner, PUBLISH_MODEL, i={"id": version.ai_model_id, **PUBLISHED, **fields})


def test_publishing_the_model_with_a_provider_without_credentials_is_refused(
    owner, version, provider
):
    message = refused(publish_model(owner, version), "updateAiModel")

    assert "API key is required" in message
    model = AIModel.objects.get(id=version.ai_model_id)
    assert model.status != "ACTIVE"


def test_publishing_the_model_with_credentials_is_allowed(owner, version, provider):
    VersionProvider.objects.filter(id=provider.id).update(api_key=KEY)

    result = publish_model(owner, version)

    assert result.data["updateAiModel"]["success"] is True, result
    assert AIModel.objects.get(id=version.ai_model_id).status == "ACTIVE"


def test_publishing_the_model_checks_the_latest_version(owner, version, provider):
    VersionProvider.objects.filter(id=provider.id).update(api_key=KEY)
    latest = AIModelVersion.objects.create(ai_model=version.ai_model, version="2.0", is_latest=True)
    VersionProvider.objects.create(version=latest, provider="OPENAI")

    refused(publish_model(owner, version), "updateAiModel")


def test_editing_an_already_published_model_still_works(owner, version, provider):
    AIModel.objects.filter(id=version.ai_model_id).update(
        status="ACTIVE", is_public=True, is_active=True
    )

    result = publish_model(owner, version, description="New description")

    assert result.data["updateAiModel"]["success"] is True, result
