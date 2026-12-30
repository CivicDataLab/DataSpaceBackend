"""Limits on how much work one GraphQL request may ask for (#328).

The limits sit well above what our clients send: the frontend's largest operation is
5 levels deep, 2.3 KB and about 200 tokens with no aliases, and the standard
introspection query (which the frontend's codegen runs anonymously) must keep working.
"""

from typing import Any, Dict, Iterator, List, Optional

from graphql import FieldNode, FragmentSpreadNode, GraphQLError, Node, ValidationRule
from graphql.language import SKIP, VisitorAction
from strawberry.extensions import (
    AddValidationRules,
    MaxAliasesLimiter,
    MaxTokensLimiter,
    QueryDepthLimiter,
    SchemaExtension,
)

MAX_QUERY_DEPTH = 15
MAX_ALIAS_COUNT = 20
MAX_TOKEN_COUNT = 1000
MAX_QUERY_LENGTH = 16 * 1024
MAX_INTROSPECTION_LIST_DEPTH = 3

_INTROSPECTION_LIST_FIELDS = {"fields", "interfaces", "possibleTypes", "inputFields"}


class MaxIntrospectionDepthRule(ValidationRule):
    """Refuse introspection that nests type lists ``MAX_INTROSPECTION_LIST_DEPTH`` deep.

    QueryDepthLimiter skips every ``__`` field, so introspection depth is never counted,
    and ``fields { type { fields { type { ... } } } }`` walks the schema again at each
    level. Port of graphql-core 3.3's rule of the same name (we are on 3.2); the standard
    introspection query is built to pass it.
    """

    def enter_field(self, node: FieldNode, *_args: Any) -> Optional[VisitorAction]:
        if node.name.value in ("__schema", "__type") and self._too_deep(node):
            self.report_error(GraphQLError("Maximum introspection depth exceeded.", node))
            return SKIP
        return None

    def _too_deep(
        self, node: Node, visited_fragments: Optional[Dict[str, bool]] = None, depth: int = 0
    ) -> bool:
        visited_fragments = {} if visited_fragments is None else visited_fragments
        if isinstance(node, FragmentSpreadNode):
            name = node.name.value
            fragment = self.context.get_fragment(name)
            # A fragment spread twice in one branch is a cycle, which validation reports
            if visited_fragments.get(name) or fragment is None:
                return False
            visited_fragments[name] = True
            try:
                return self._too_deep(fragment, visited_fragments, depth)
            finally:
                visited_fragments[name] = False

        if isinstance(node, FieldNode) and node.name.value in _INTROSPECTION_LIST_FIELDS:
            depth += 1
            if depth >= MAX_INTROSPECTION_LIST_DEPTH:
                return True

        selection_set = getattr(node, "selection_set", None)
        if selection_set:
            return any(
                self._too_deep(child, visited_fragments, depth)
                for child in selection_set.selections
            )
        return False


class MaxQueryLengthLimiter(SchemaExtension):
    """Refuse a query string longer than ``max_length`` characters before parsing it.

    The token limit can't catch one huge name (it is a single token), and graphql-core
    repeats unknown names in its validation errors, so a long invalid query would be
    echoed back in full.
    """

    def __init__(self, max_length: int) -> None:
        self.max_length = max_length

    def on_parse(self) -> Iterator[None]:
        query = self.execution_context.query or ""
        if len(query) > self.max_length:
            raise GraphQLError(f"Query is longer than {self.max_length} characters.")
        yield


def graphql_limit_extensions() -> List[SchemaExtension]:
    return [
        MaxQueryLengthLimiter(max_length=MAX_QUERY_LENGTH),
        MaxTokensLimiter(max_token_count=MAX_TOKEN_COUNT),
        MaxAliasesLimiter(max_alias_count=MAX_ALIAS_COUNT),
        QueryDepthLimiter(max_depth=MAX_QUERY_DEPTH),
        AddValidationRules([MaxIntrospectionDepthRule]),
    ]
