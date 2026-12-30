"""The shared GraphQL test kit (tests/kit.py, `people` in tests/conftest.py).

Doubles as the template for a new feature's tests: one allowed caller, the
denied-caller matrix, and the state check after each. Copy it, swap the query.
"""

import types

import pytest
from strawberry.types import ExecutionResult

from api.models import Organization
from tests.conftest import OUTSIDERS
from tests.kit import assert_ok, assert_refused, error_messages, run_graphql

DELETE = "mutation ($id: String!) { deleteOrganization(organizationId: $id) }"


def test_admin_deletes_own_organization(people: types.SimpleNamespace) -> None:
    data = assert_ok(run_graphql(DELETE, people.admin, people.org, id=str(people.org.id)))

    assert data == {"deleteOrganization": True}
    assert not Organization.objects.filter(id=people.org.id).exists()


@pytest.mark.parametrize("who", OUTSIDERS + ["editor", "viewer"])
def test_others_are_refused(people: types.SimpleNamespace, who: str) -> None:
    result = run_graphql(DELETE, getattr(people, who), people.org, id=str(people.org.id))

    assert_refused(result)
    assert Organization.objects.filter(id=people.org.id).exists()


def test_error_messages_reads_every_refusal_shape() -> None:
    top_level = ExecutionResult(data=None, errors=[type("E", (), {"message": "nope"})()])
    response = ExecutionResult(data={"m": {"success": False, "errors": None}}, errors=None)
    operation_info = ExecutionResult(data={"m": {"messages": [{"message": "denied"}]}}, errors=None)
    fine = ExecutionResult(data={"m": {"success": True}}, errors=None)

    assert error_messages(top_level) == ["nope"]
    assert error_messages(response) == ["success: false"]
    assert error_messages(operation_info) == ["denied"]
    assert error_messages(fine) == []
