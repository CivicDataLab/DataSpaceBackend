"""Model endpoints refuse a URL that is not one and out-of-range numbers (#348).

Root cause: `createModelEndpoint` and `updateModelEndpoint` saved `url`,
`timeoutSeconds`, `maxRetries` and `rateLimitPerMinute` exactly as sent, and
mutations save without `full_clean`, so the model's URLField rule never ran:
"not a url", a timeout of -5 and -1 retries were all stored. Version providers
already had these checks.

Fix: `_endpoint_checks` in `api/schema/aimodel_schema.py` applies the provider
rules (http/https URL, timeout 1-600) plus the URL column's length, retries 0-10
(`MAX_RETRIES_RANGE`) and a rate limit of at least 1, after the permission check
and before anything is written. Create needs a URL; update checks only the fields
sent and refuses blanking a saved URL. Refusals are `success: false` with the
message in `nonFieldErrors`.
"""

import types

import pytest
from django.test import RequestFactory

from api.models import AIModel, ModelEndpoint
from api.schema.schema import schema
from authorization.models import User

CREATE = """
mutation($i: CreateModelEndpointInput!) {
  createModelEndpoint(input: $i) { success errors { nonFieldErrors } data { id } }
}
"""
UPDATE = """
mutation($i: UpdateModelEndpointInput!) {
  updateModelEndpoint(input: $i) { success errors { nonFieldErrors } data { id } }
}
"""
GOOD_URL = "https://api.example.com/v1/chat"


def run(user, query, **variables):
    request = RequestFactory().post("/api/graphql")
    request.user = user
    request.context = {}
    ctx = types.SimpleNamespace(request=request, user=user, context={}, response=None)
    return schema.execute_sync(query, variable_values=variables, context_value=ctx)


def payload(result, name):
    assert not result.errors, result.errors
    return result.data[name]


def message(data):
    return " ".join(data["errors"]["nonFieldErrors"] or [])


@pytest.fixture
def owner(db):
    return User.objects.create(username="owner", keycloak_id="owner")


@pytest.fixture
def model(owner):
    return AIModel.objects.create(
        name="m", display_name="M", model_type="TRANSLATION", provider="OPENAI", user=owner
    )


@pytest.fixture
def endpoint(model):
    return ModelEndpoint.objects.create(model=model, url=GOOD_URL, is_primary=True)


BAD_CREATE = [
    ({"url": "not a url"}, "Endpoint URL must be a valid URL."),
    ({"url": "ftp://files.example.com/x"}, "Endpoint URL must be a valid URL."),
    ({"url": "https://example.com/" + "a" * 500}, "Endpoint URL cannot be longer than 500"),
    ({"url": "   "}, "Endpoint URL is required."),
    ({"timeoutSeconds": -5}, "Timeout (seconds) must be between 1 and 600."),
    ({"timeoutSeconds": 0}, "Timeout (seconds) must be between 1 and 600."),
    ({"timeoutSeconds": 601}, "Timeout (seconds) must be between 1 and 600."),
    ({"maxRetries": -1}, "Max retries must be between 0 and 10."),
    ({"maxRetries": 11}, "Max retries must be between 0 and 10."),
    ({"rateLimitPerMinute": 0}, "Rate limit per minute must be at least 1."),
    ({"rateLimitPerMinute": -3}, "Rate limit per minute must be at least 1."),
]


@pytest.mark.parametrize("change,expected", BAD_CREATE)
def test_create_refuses_bad_values_and_saves_nothing(owner, model, change, expected):
    result = run(owner, CREATE, i={"modelId": model.id, "url": GOOD_URL, **change})

    data = payload(result, "createModelEndpoint")
    assert data["success"] is False
    assert expected in message(data)
    assert not ModelEndpoint.objects.filter(model=model).exists()


def test_refused_create_keeps_the_existing_primary_endpoint(owner, model, endpoint):
    run(owner, CREATE, i={"modelId": model.id, "url": "not a url", "isPrimary": True})

    endpoint.refresh_from_db()
    assert endpoint.is_primary is True


@pytest.mark.parametrize(
    "change",
    [
        {},
        {"url": "http://localhost:8080/predict"},
        {"timeoutSeconds": 1, "maxRetries": 0, "rateLimitPerMinute": 1},
        {"timeoutSeconds": 600, "maxRetries": 10},
    ],
)
def test_create_accepts_valid_values(owner, model, change):
    result = run(owner, CREATE, i={"modelId": model.id, "url": GOOD_URL, **change})

    data = payload(result, "createModelEndpoint")
    assert data["success"] is True, message(data)
    assert ModelEndpoint.objects.filter(model=model).count() == 1


@pytest.mark.parametrize("change,expected", [c for c in BAD_CREATE if c[0].get("url") != "   "])
def test_update_refuses_bad_values_and_changes_nothing(owner, endpoint, change, expected):
    result = run(owner, UPDATE, i={"id": endpoint.id, **change})

    data = payload(result, "updateModelEndpoint")
    assert data["success"] is False
    assert expected in message(data)
    endpoint.refresh_from_db()
    assert (endpoint.url, endpoint.timeout_seconds, endpoint.max_retries) == (GOOD_URL, 30, 3)
    assert endpoint.rate_limit_per_minute is None


def test_update_refuses_blanking_the_url(owner, endpoint):
    result = run(owner, UPDATE, i={"id": endpoint.id, "url": ""})

    data = payload(result, "updateModelEndpoint")
    assert data["success"] is False
    assert "Endpoint URL cannot be blank." in message(data)
    endpoint.refresh_from_db()
    assert endpoint.url == GOOD_URL


def test_update_checks_only_the_fields_sent(owner, endpoint):
    # A row saved before these checks keeps working for edits of other fields.
    ModelEndpoint.objects.filter(id=endpoint.id).update(max_retries=-1)

    result = run(owner, UPDATE, i={"id": endpoint.id, "timeoutSeconds": 45})

    assert payload(result, "updateModelEndpoint")["success"] is True
    endpoint.refresh_from_db()
    assert endpoint.timeout_seconds == 45


def test_update_accepts_valid_values(owner, endpoint):
    new_url = "https://api.example.org/v2"
    result = run(
        owner,
        UPDATE,
        i={"id": endpoint.id, "url": new_url, "maxRetries": 5, "rateLimitPerMinute": 60},
    )

    assert payload(result, "updateModelEndpoint")["success"] is True
    endpoint.refresh_from_db()
    assert (endpoint.url, endpoint.max_retries, endpoint.rate_limit_per_minute) == (
        new_url,
        5,
        60,
    )


def test_outsider_is_refused_before_input_checks(model, endpoint):
    outsider = User.objects.create(username="outsider", keycloak_id="outsider")

    result = run(outsider, UPDATE, i={"id": endpoint.id, "url": "not a url"})

    data = payload(result, "updateModelEndpoint")
    assert data["success"] is False
    assert "permission" in message(data)
