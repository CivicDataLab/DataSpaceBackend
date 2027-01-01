"""Who may publish an organisation's item, and when the item is locked.

Only an organisation's admins and owners (and superusers) publish and unpublish
its items. Anyone else submits them for review, and cannot edit, delete or
unpublish an item that is published or waiting for review. Items without an
organisation are not affected.

These checks are additional to the permission classes, and belong in mutations
only: the ``can_view_*`` / ``can_change_*`` rules also serve draft reads.

Docs: api/services/publish_review_architecture.md
"""

from typing import Any, Optional, cast

from django.utils import timezone
from graphql import GraphQLError

from api.models import (
    AIModel,
    Collaborative,
    Dataset,
    Event,
    Publication,
    PublishReview,
    ResourceChartDetails,
    ResourceChartImage,
    UseCase,
)
from api.utils.aimodel_access import is_published_ai_model
from api.utils.enums import ReviewAction, ReviewItemType, ReviewState
from authorization.models import OrganizationMembership

# Organisation roles that publish and unpublish, by name.
PUBLISHER_ROLE_NAMES = ["admin", "owner"]

NOT_PUBLISHER = (
    "You don't have permission to publish or unpublish this. "
    "An organisation admin has to do it; submit it for review."
)
LOCKED = "You don't have permission to change this while it is published or in review."
CHART_IN_REVIEW = (
    "You don't have permission to remove or replace this while its chart is in review."
)


class PublishRefused(GraphQLError):
    """A top-level GraphQL error from any kind of mutation.

    A plain ``PermissionDenied`` or ``ValueError`` would be returned as data by
    ``BaseMutation`` and ``handle_django_errors``, and the frontend would read
    that as success.
    """


# Prompt datasets are Dataset subclasses
_ITEM_TYPES = {
    Dataset: ReviewItemType.DATASET,
    AIModel: ReviewItemType.AI_MODEL,
    UseCase: ReviewItemType.USE_CASE,
    Collaborative: ReviewItemType.COLLABORATIVE,
    Publication: ReviewItemType.PUBLICATION,
    Event: ReviewItemType.EVENT,
    ResourceChartDetails: ReviewItemType.CHART,
    ResourceChartImage: ReviewItemType.CHART_IMAGE,
}


def item_type_of(item: Any) -> ReviewItemType:
    return next(kind for model, kind in _ITEM_TYPES.items() if isinstance(item, model))


def organization_id_of(item: Any) -> Optional[int]:
    """The owning organisation. Charts belong to their dataset's."""
    if isinstance(item, ResourceChartDetails):
        return item.resource.dataset.organization_id
    if isinstance(item, ResourceChartImage):
        return item.dataset.organization_id if item.dataset else None
    return cast(Optional[int], item.organization_id)


def publishes_for(user: Any, organization_id: Any) -> bool:
    """Whether this user publishes this organisation's items."""
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    return OrganizationMembership.objects.filter(
        user=user, organization_id=organization_id, role__name__in=PUBLISHER_ROLE_NAMES
    ).exists()


def may_publish(user: Any, item: Any) -> bool:
    """False only for someone who is not a publisher of the item's organisation.

    True for any signed-in user on an item without an organisation, so it is
    never authorisation on its own: the permission classes still apply.
    """
    if not user or not user.is_authenticated:
        return False
    organization_id = organization_id_of(item)
    return organization_id is None or publishes_for(user, organization_id)


def is_live(item: Any) -> bool:
    """Whether the item itself is published (charts: their own status)."""
    if isinstance(item, AIModel):
        return is_published_ai_model(item)
    return bool(item.status == "PUBLISHED")


def reviews_of(item: Any) -> Any:
    return PublishReview.objects.filter(item_type=item_type_of(item), item_id=str(item.pk))


def is_live_or_pending(item: Any) -> bool:
    return is_live(item) or reviews_of(item).filter(state=ReviewState.PENDING).exists()


def require_publisher(user: Any, item: Any) -> None:
    """For publishing and unpublishing."""
    if not may_publish(user, item):
        raise PublishRefused(NOT_PUBLISHER)


def require_unlocked(user: Any, item: Any) -> None:
    """For editing and deleting."""
    if not may_publish(user, item) and is_live_or_pending(item):
        raise PublishRefused(LOCKED)


def require_no_pending_chart(user: Any, dataset: Any, resource: Any = None) -> None:
    """For deleting a dataset, or deleting or replacing one of its files.

    A chart waiting to be published keeps the data the reviewer was asked to
    approve. A request to unpublish one holds nothing.
    Chart images belong to the dataset, not to a file.
    """
    if may_publish(user, dataset):
        return
    charts = ResourceChartDetails.objects.filter(resource__dataset=dataset)
    images = ResourceChartImage.objects.filter(dataset=dataset)
    if resource is not None:
        charts, images = charts.filter(resource=resource), images.none()
    by_kind: list = [(ReviewItemType.CHART, charts), (ReviewItemType.CHART_IMAGE, images)]
    for kind, items in by_kind:
        ids = [str(pk) for pk in items.values_list("pk", flat=True)]
        if PublishReview.objects.filter(
            item_type=kind,
            item_id__in=ids,
            state=ReviewState.PENDING,
            action=ReviewAction.PUBLISH,
        ).exists():
            raise PublishRefused(CHART_IN_REVIEW)


def close_pending(item: Any, reviewer: Any, action: str = ReviewAction.PUBLISH) -> None:
    """A publisher did what a pending review asks for: it is approved."""
    reviews_of(item).filter(state=ReviewState.PENDING, action=action).update(
        state=ReviewState.APPROVED, reviewed_by=reviewer, reviewed_at=timezone.now()
    )
