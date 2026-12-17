"""Shared helpers for GraphQL feature tests.

Before this, most schema test modules built their own `run()` and a private
request context. They drifted: some passed no request, some no organization,
so a resolver that reads `info.context.context["organization"]` (as the
permission classes do) could pass in one test file and crash in another.
`run_graphql` builds the context the way production does: Strawberry's
`get_context` returns the Django request itself (api/urls.py), and
`ContextMiddleware` (api/utils/middleware.py) sets `request.context`.

Use it with the `people` fixture in tests/conftest.py; see tests/README.md.
"""

from typing import Any, Dict, List, Optional

from django.contrib.auth.models import AnonymousUser
from django.http import HttpRequest
from django.test import RequestFactory
from strawberry.types import ExecutionResult

from api.models import Organization
from api.schema.schema import schema


def graphql_request(
    user: Any = None,
    organization: Optional[Organization] = None,
    dataspace: Any = None,
) -> HttpRequest:
    """A request shaped like the one the GraphQL view hands to resolvers."""
    request = RequestFactory().post("/api/graphql")
    request.user = user if user is not None else AnonymousUser()
    request.context = {  # type: ignore[attr-defined]
        "auth_token": None,
        "organization": organization,
        "dataspace": dataspace,
    }
    return request


def run_graphql(
    query: str,
    user: Any = None,
    organization: Optional[Organization] = None,
    **variables: Any,
) -> ExecutionResult:
    """Execute a query or mutation as `user` (anonymous when None).

    `organization` plays the role of the `organization` request header.
    """
    return schema.execute_sync(
        query,
        variable_values=variables,
        context_value=graphql_request(user, organization),
    )


def error_messages(result: ExecutionResult) -> List[str]:
    """Every refusal or error message in a result, whatever shape it came back in.

    Mutations report failure three ways: a top-level GraphQL error, a
    `MutationResponse` with `success: false`, or a strawberry-django
    `OperationInfo` (from `handle_django_errors=True`). The last two only show
    up if the query selects them (`success errors {...}` / `... on OperationInfo
    { messages { message } }`).
    """
    messages = [str(error.message) for error in result.errors or []]
    for payload in (result.data or {}).values():
        if not isinstance(payload, dict):
            continue
        for info in payload.get("messages") or []:
            messages.append(str(info.get("message")))
        if payload.get("success") is False:
            errors = payload.get("errors") or {}
            messages.append(str(errors) if errors else "success: false")
    return messages


def assert_ok(result: ExecutionResult) -> Dict[str, Any]:
    """Fail with the error text unless the operation succeeded; return `data`."""
    problems = error_messages(result)
    assert not problems, problems
    assert result.data is not None
    return result.data


def assert_refused(result: ExecutionResult, message: Optional[str] = None) -> None:
    """Fail unless the operation was refused (optionally with `message` in the text)."""
    problems = error_messages(result)
    assert problems, f"expected a refusal, got {result.data}"
    if message is not None:
        assert any(message in problem for problem in problems), problems
