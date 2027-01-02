"""Asking for an organisation item to be published or unpublished, and deciding.

Logic: api/services/publishing.py. Docs:
api/services/publish_review_architecture.md

Every refusal and failure here is a top-level GraphQL error.
"""

from typing import Any, List, Optional

import strawberry
import structlog
from strawberry.types import Info

from api.services import publishing
from api.types.type_publish_review import (
    ReviewItemTypeEnum,
    ReviewStateEnum,
    TypePublishAccess,
    TypePublishReview,
    TypeReviewChange,
    TypeReviewChanges,
)
from api.utils.enums import ReviewAction
from api.utils.publish_access import publishes_for
from authorization.activity import record_activity
from authorization.permissions import IsAuthenticated

logger = structlog.get_logger(__name__)


@strawberry.type(name="Query")
class Query:
    @strawberry.field(permission_classes=[IsAuthenticated])
    def can_publish_here(self, info: Info) -> bool:
        """Whether the caller publishes in the organisation of the request header."""
        organization = info.context.context.get("organization")
        return organization is None or publishes_for(info.context.user, organization.id)

    @strawberry.field(permission_classes=[IsAuthenticated])
    def publish_access(
        self, info: Info, item_type: ReviewItemTypeEnum, item_id: str  # type: ignore[valid-type]
    ) -> TypePublishAccess:
        """For someone who may see the item's draft: can they publish it, and
        where its review stands."""
        can_publish, review, item = publishing.publish_access(info.context.user, item_type, item_id)
        return TypePublishAccess(
            can_publish=can_publish,
            review=TypePublishReview.build(review, item) if review else None,
        )

    @strawberry.field(permission_classes=[IsAuthenticated])
    def publish_reviews(
        self, info: Info, state: Optional[ReviewStateEnum] = None  # type: ignore[valid-type]
    ) -> List[TypePublishReview]:
        """The latest review of each item of the header organisation, newest first."""
        reviews = publishing.organization_reviews(
            info.context.user, info.context.context.get("organization"), state
        )
        return [TypePublishReview.build(review, item) for review, item in reviews]

    @strawberry.field(permission_classes=[IsAuthenticated])
    def review_changes(self, info: Info, review_id: strawberry.ID) -> TypeReviewChanges:
        """What changed since the item was last reviewed. Only for whoever can
        decide this pending review."""
        baseline_at, found = publishing.review_changes(info.context.user, review_id)
        return TypeReviewChanges(
            baseline_at=baseline_at,
            changes=[TypeReviewChange(label=a, before=b, after=c) for a, b, c in found],
        )


def _record_decision(info: Info, review: Any, item: Any) -> None:
    """The activity the direct publish and unpublish mutations record."""
    verb = "unpublished" if review.action == ReviewAction.UNPUBLISH else "published"
    try:
        record_activity(
            actor=info.context.user, verb=verb, action_object=item, request=info.context
        )
    except Exception as error:  # the decision stands either way
        logger.error("activity_record_failed", error=str(error))


@strawberry.type(name="Mutation")
class Mutation:
    @strawberry.mutation(permission_classes=[IsAuthenticated])
    def submit_for_review(
        self, info: Info, item_type: ReviewItemTypeEnum, item_id: str  # type: ignore[valid-type]
    ) -> TypePublishReview:
        """Ask an organisation admin to publish a draft. Needs edit rights on it."""
        review, item = publishing.submit_for_review(info.context.user, item_type, item_id)
        return TypePublishReview.build(review, item)

    @strawberry.mutation(permission_classes=[IsAuthenticated])
    def request_unpublish(
        self,
        info: Info,
        item_type: ReviewItemTypeEnum,  # type: ignore[valid-type]
        item_id: str,
        note: str,
    ) -> TypePublishReview:
        """Ask an organisation admin to unpublish. Needs edit rights on the item."""
        review, item = publishing.request_unpublish(info.context.user, item_type, item_id, note)
        return TypePublishReview.build(review, item)

    @strawberry.mutation(permission_classes=[IsAuthenticated])
    def withdraw_review(
        self, info: Info, item_type: ReviewItemTypeEnum, item_id: str  # type: ignore[valid-type]
    ) -> TypePublishReview:
        """Take back a pending submission or request. Needs edit rights on the item."""
        review, item = publishing.withdraw_review(info.context.user, item_type, item_id)
        return TypePublishReview.build(review, item)

    @strawberry.mutation(permission_classes=[IsAuthenticated])
    def approve_review(self, info: Info, review_id: strawberry.ID) -> TypePublishReview:
        """Publish or unpublish, as the review asks. Organisation admins and owners only."""
        review, item = publishing.approve_review(info.context.user, review_id)
        _record_decision(info, review, item)
        return TypePublishReview.build(review, item)

    @strawberry.mutation(permission_classes=[IsAuthenticated])
    def send_back_review(
        self, info: Info, review_id: strawberry.ID, note: str
    ) -> TypePublishReview:
        """Decline with a note. Organisation admins and owners only."""
        review, item = publishing.send_back_review(info.context.user, review_id, note)
        return TypePublishReview.build(review, item)
