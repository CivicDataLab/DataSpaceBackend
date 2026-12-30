"""Regression test for unbounded GraphQL requests (DataSpaceBackend #328).

The GraphQL schema had no depth, alias, token or size limit, so one cheap anonymous
request could ask for a lot of work: 500 aliases of `__typename`, introspection
nested 60 levels deep, and a 200 KB invalid query that came back in full in the
error message ("Cannot query field 'xxxx…'").

The schema now runs Strawberry's depth, alias and token limiters, a length cap checked
before parsing, and a cap on nested introspection type lists, since the depth limiter
skips introspection fields (api/utils/graphql_limits.py). The limits leave room for the
frontend's queries and the standard introspection query its codegen runs.
"""

import json
from typing import Any, Dict

import pytest
from graphql import get_introspection_query

from api.utils.graphql_limits import (
    MAX_ALIAS_COUNT,
    MAX_INTROSPECTION_LIST_DEPTH,
    MAX_QUERY_DEPTH,
    MAX_QUERY_LENGTH,
    MAX_TOKEN_COUNT,
)

GRAPHQL_URL = "/api/graphql"


def run(client: Any, query: str) -> Dict[str, Any]:
    response = client.post(
        GRAPHQL_URL, data=json.dumps({"query": query}), content_type="application/json"
    )
    assert response.status_code == 200
    return response.json()


def nested(field: str, levels: int, leaf: str) -> str:
    return f"{field} {{ " * levels + leaf + " }" * levels


def introspection_type_lists(levels: int) -> str:
    """`fields` nested `levels` times: types { fields { type { fields { type { name } } } } }"""
    lists = "fields { type { " * levels + "name" + " } }" * levels
    return "{ __schema { types { %s } } }" % lists


def error_message(body: Dict[str, Any]) -> str:
    assert body.get("data") is None
    assert body["errors"], body
    return " | ".join(error["message"] for error in body["errors"])


@pytest.mark.django_db
def test_standard_introspection_query_still_works(client):
    # The frontend's codegen fetches the schema with this query, anonymously.
    body = run(client, get_introspection_query())

    assert "errors" not in body
    assert body["data"]["__schema"]["types"]


@pytest.mark.django_db
def test_aliases_up_to_the_limit_are_answered(client):
    query = "{" + " ".join(f"a{i}: __typename" for i in range(MAX_ALIAS_COUNT)) + "}"
    body = run(client, query)

    assert "errors" not in body
    assert len(body["data"]) == MAX_ALIAS_COUNT


@pytest.mark.django_db
def test_too_many_aliases_are_refused(client):
    query = "{" + " ".join(f"a{i}: __typename" for i in range(MAX_ALIAS_COUNT + 1)) + "}"
    message = error_message(run(client, query))

    assert "aliases" in message


@pytest.mark.django_db
def test_too_deep_query_is_refused(client):
    query = "{ %s }" % nested("dataset", MAX_QUERY_DEPTH + 1, "id")
    message = error_message(run(client, query))

    assert "exceeds maximum operation depth" in message


@pytest.mark.django_db
def test_introspection_below_the_list_limit_is_answered(client):
    body = run(client, introspection_type_lists(MAX_INTROSPECTION_LIST_DEPTH - 1))

    assert "errors" not in body
    assert body["data"]["__schema"]["types"]


@pytest.mark.django_db
def test_deeply_nested_introspection_is_refused(client):
    query = introspection_type_lists(MAX_INTROSPECTION_LIST_DEPTH)
    message = error_message(run(client, query))

    assert "Maximum introspection depth exceeded" in message


@pytest.mark.django_db
def test_nested_introspection_through_fragments_is_refused(client):
    query = """
        { __type(name: "Query") { ...Lists } }
        fragment Lists on __Type { fields { type { fields { type { fields { name } } } } } }
    """
    message = error_message(run(client, query))

    assert "Maximum introspection depth exceeded" in message


@pytest.mark.django_db
def test_too_many_tokens_are_refused(client):
    query = "{" + " __typename" * (MAX_TOKEN_COUNT + 1) + "}"
    assert len(query) < MAX_QUERY_LENGTH
    message = error_message(run(client, query))

    assert "tokens" in message


@pytest.mark.django_db
def test_long_invalid_query_is_not_echoed(client):
    long_name = "x" * 200_000
    body = run(client, "{ %s }" % long_name)
    message = error_message(body)

    assert str(MAX_QUERY_LENGTH) in message
    assert long_name[:100] not in json.dumps(body)
    assert len(json.dumps(body)) < 1000
