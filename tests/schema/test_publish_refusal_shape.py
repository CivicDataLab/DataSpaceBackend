"""What a refusal has to look like to reach the frontend as a failure.

``handle_django_errors=True`` and ``BaseMutation`` both turn Django's
``PermissionDenied`` / ``ValidationError`` into *data* (``OperationInfo`` or
``success: false``), and several frontend pages read any data as success.
``PublishRefused`` is a GraphQLError, so it is a top-level error through both.
"""

import strawberry
import strawberry_django
from django.core.exceptions import PermissionDenied
from strawberry.permission import BasePermission

from api.schema.base_mutation import BaseMutation, MutationResponse
from api.utils.publish_access import PublishRefused
from tests.kit import graphql_request


class _RefusesInPermission(BasePermission):
    def has_permission(self, source, info, **kwargs):
        raise PublishRefused("no permission")


@strawberry.type
class _Done:
    ok: bool = True


@strawberry.type
class _Query:
    ok: bool = True


@strawberry.type
class _Mutation:
    @strawberry_django.mutation(handle_django_errors=True)
    def django_denial(self) -> _Done:
        raise PermissionDenied("no permission")

    @strawberry_django.mutation(handle_django_errors=True)
    def refused_in_body(self) -> _Done:
        raise PublishRefused("no permission")

    @strawberry_django.mutation(
        handle_django_errors=True, permission_classes=[_RefusesInPermission]
    )
    def refused_in_permission(self) -> _Done:
        return _Done()

    @strawberry.mutation
    @BaseMutation.mutation(permission_classes=[_RefusesInPermission])
    def base_refused_in_permission(self, info: strawberry.Info) -> MutationResponse[_Done]:
        return MutationResponse.success_response(_Done())

    @strawberry.mutation
    @BaseMutation.mutation()
    def base_refused_in_body(self, info: strawberry.Info) -> MutationResponse[_Done]:
        raise PublishRefused("no permission")


schema = strawberry.Schema(query=_Query, mutation=_Mutation)


def _run(document):
    return schema.execute_sync(document, context_value=graphql_request())


def test_a_django_denial_comes_back_as_data_not_as_an_error():
    result = _run(
        "mutation { djangoDenial { __typename ... on OperationInfo { messages { message } } } }"
    )

    assert result.errors is None
    assert result.data["djangoDenial"]["__typename"] == "OperationInfo"


def test_a_publish_refusal_is_a_top_level_error():
    for document in (
        "mutation { refusedInBody { __typename } }",
        "mutation { refusedInPermission { __typename } }",
        "mutation { baseRefusedInPermission { success } }",
        "mutation { baseRefusedInBody { success } }",
    ):
        result = _run(document)

        assert result.data is None, (document, result.data)
        assert [error.message for error in result.errors] == ["no permission"], document
