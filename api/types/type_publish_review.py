import datetime
from typing import Any, Optional

import strawberry

from api.models import AIModel, PublishReview, ResourceChartDetails, ResourceChartImage
from api.utils.enums import ReviewItemType, ReviewState
from api.utils.user_privacy import public_display_name

ReviewItemTypeEnum = strawberry.enum(ReviewItemType)  # type: ignore
ReviewStateEnum = strawberry.enum(ReviewState)  # type: ignore


def _name(user: Any) -> str:
    """A person's name, never their email (login names are often addresses)."""
    return user.full_name.strip() or public_display_name(user.username)


def _title(item: Any) -> str:
    if isinstance(item, AIModel):
        return item.display_name or item.name
    return getattr(item, "title", None) or getattr(item, "name", "") or ""


def _dataset_id(item: Any) -> Optional[str]:
    if isinstance(item, ResourceChartDetails):
        return str(item.resource.dataset_id)
    if isinstance(item, ResourceChartImage):
        return str(item.dataset_id) if item.dataset_id else None
    return None


@strawberry.type
class TypePublishReview:
    id: strawberry.ID
    item_type: ReviewItemTypeEnum  # type: ignore[valid-type]
    item_id: str
    item_title: str
    dataset_id: Optional[str] = strawberry.field(description="Charts and chart images only.")
    state: ReviewStateEnum  # type: ignore[valid-type]
    note: str
    submitted_by_name: str
    submitted_at: datetime.datetime
    reviewed_by_name: Optional[str]
    reviewed_at: Optional[datetime.datetime]

    @classmethod
    def build(cls, review: PublishReview, item: Any) -> "TypePublishReview":
        return cls(
            id=strawberry.ID(str(review.pk)),
            item_type=ReviewItemType(review.item_type),
            item_id=review.item_id,
            item_title=_title(item),
            dataset_id=_dataset_id(item),
            state=ReviewState(review.state),
            note=review.note,
            submitted_by_name=_name(review.submitted_by) if review.submitted_by else "",
            submitted_at=review.submitted_at,
            reviewed_by_name=_name(review.reviewed_by) if review.reviewed_by else None,
            reviewed_at=review.reviewed_at,
        )


@strawberry.type
class TypePublishAccess:
    can_publish: bool
    review: Optional[TypePublishReview] = strawberry.field(
        default=None, description="The item's latest review, if any."
    )
