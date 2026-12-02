"""Only our own sites may read API replies in a browser (#289).

Root cause: settings allowed every origin (`CORS_ORIGIN_ALLOW_ALL`) together with
credentials, so the API told browsers that any website may call it with the
user's cookies and read the reply. Dev and prod both did. Our callers sign in
with the Authorization header, but the API also accepts a Django admin session
cookie as a login.

Fix: allow civicdataspace.in and its subdomains, plus anything listed in a
server's CORS_EXTRA_ORIGINS (dev lists http://localhost:3000); credentials are
never allowed.
"""

import pytest
from django.test import Client

ALLOWED = [
    "https://civicdataspace.in",
    "https://dev.civicdataspace.in",
    "https://parakh.civicdataspace.in",
    "https://dev.parakh.civicdataspace.in",
    "https://my-collab.civicdataspace.in",
]
REFUSED = [
    "https://example.org",
    "https://civicdataspace.in.example.org",
    "https://evilcivicdataspace.in",
    "http://dev.civicdataspace.in",
    "http://localhost:3000",  # only where CORS_EXTRA_ORIGINS lists it (dev)
]


@pytest.fixture(autouse=True)
def prod_like(settings):
    """No CORS_EXTRA_ORIGINS, like prod; CI's .env (from .env.example) lists localhost."""
    settings.CORS_ALLOWED_ORIGINS = []


def preflight(origin):
    return Client().options(
        "/api/graphql",
        HTTP_ORIGIN=origin,
        HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST",
        HTTP_ACCESS_CONTROL_REQUEST_HEADERS="authorization,content-type,organization",
    )


@pytest.mark.parametrize("origin", ALLOWED)
def test_our_sites_are_allowed(origin):
    response = preflight(origin)

    assert response.headers.get("access-control-allow-origin") == origin


@pytest.mark.parametrize("origin", REFUSED)
def test_other_sites_are_refused(origin):
    response = preflight(origin)

    assert "access-control-allow-origin" not in response.headers


@pytest.mark.parametrize("origin", ALLOWED + REFUSED)
def test_credentials_are_never_allowed(origin):
    assert "access-control-allow-credentials" not in preflight(origin).headers


def test_requests_without_origin_still_work():
    # Server-side callers (SDK, test repo, other backends) send no Origin header.
    response = Client().post(
        "/api/graphql", data={"query": "{ __typename }"}, content_type="application/json"
    )

    assert response.status_code == 200
    assert response.json() == {"data": {"__typename": "Query"}}


def test_dev_lists_localhost_in_extra_origins(settings):
    settings.CORS_ALLOWED_ORIGINS = ["http://localhost:3000"]

    response = preflight("http://localhost:3000")

    assert response.headers.get("access-control-allow-origin") == "http://localhost:3000"
    assert "access-control-allow-credentials" not in response.headers
    assert "access-control-allow-origin" not in preflight("http://localhost:4000").headers


def test_extra_origins_from_settings(settings):
    settings.CORS_ALLOWED_ORIGINS = ["https://partner.example"]

    assert (
        preflight("https://partner.example").headers.get("access-control-allow-origin")
        == "https://partner.example"
    )
