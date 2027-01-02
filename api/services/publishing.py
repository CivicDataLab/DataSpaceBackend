"""Publishing and unpublishing, and the review an organisation member asks for.

One ``publish_*`` function per type, shared by the direct publish mutation and
``approveReview``: both run the same readiness checks, and both close a pending
review. Charts have no readiness checks. ``unpublish`` is shared the same way.

Who may call what is in ``REVIEW_KINDS`` and api/utils/publish_access.py.

Docs: ./publish_review_architecture.md
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.db.models import Max, Model
from django.utils import timezone

from api.models import (
    AIModel,
    Collaborative,
    Dataset,
    Event,
    Organization,
    Publication,
    PublishReview,
    ResourceChartDetails,
    ResourceChartImage,
    UseCase,
)
from api.services import event_service, publication_service, review_snapshot
from api.services.publish_requirements import (
    assert_collaborative_ready,
    assert_dataset_ready,
    assert_use_case_ready,
)
from api.utils.aimodel_access import can_change_ai_model
from api.utils.aimodel_credentials import check_model_credentials
from api.utils.dataset_access import can_change_dataset, can_view_dataset_drafts
from api.utils.enums import (
    AIModelStatus,
    ChartStatus,
    CollaborativeStatus,
    DatasetStatus,
    EventStatus,
    PublicationStatus,
    ReviewAction,
    ReviewItemType,
    ReviewState,
    UseCaseStatus,
)
from api.utils.organization_access import can_list_organization
from api.utils.owned_item_access import can_manage_item
from api.utils.publish_access import (
    NOT_PUBLISHER,
    PublishRefused,
    close_pending,
    is_live,
    may_publish,
    organization_id_of,
    publishes_for,
    reviews_of,
)
from authorization.permissions import _user_manages_event, _user_manages_publication

NOT_ALLOWED = "You don't have permission to do this."
ALREADY_PENDING = "This is already waiting for review."


def publish_dataset(dataset: Dataset, user: Any) -> None:
    assert_dataset_ready(dataset)
    dataset.status = DatasetStatus.PUBLISHED.value
    dataset.save()
    close_pending(dataset, user)


def publish_use_case(use_case: UseCase, user: Any) -> None:
    assert_use_case_ready(use_case)
    use_case.status = UseCaseStatus.PUBLISHED.value
    use_case.save()
    close_pending(use_case, user)


def publish_collaborative(collaborative: Collaborative, user: Any) -> None:
    assert_collaborative_ready(collaborative)
    collaborative.status = CollaborativeStatus.PUBLISHED.value
    collaborative.save()
    close_pending(collaborative, user)


def publish_publication(publication: Publication, user: Any) -> None:
    publication_service.assert_ready_to_publish(publication)
    publication_service.set_publication_status(publication, PublicationStatus.PUBLISHED)
    close_pending(publication, user)


def publish_event(event: Event, user: Any) -> None:
    event_service.assert_ready_to_publish(event)
    event_service.set_event_status(event, EventStatus.PUBLISHED)
    close_pending(event, user)


def publish_chart(chart: Any, user: Any) -> None:
    """A built chart or a chart image."""
    chart.status = ChartStatus.PUBLISHED
    chart.save()
    close_pending(chart, user)


def publish_ai_model(model: AIModel, user: Any) -> None:
    """What the dashboard's Publish button sends through ``updateAiModel``."""
    check_model_credentials(model)
    model.is_public = True
    model.is_active = True
    if model.status != AIModelStatus.APPROVED:
        model.status = AIModelStatus.ACTIVE
    model.save()
    close_pending(model, user)


def unpublish(item: Any, user: Any) -> None:
    """Back to draft, closing any request for it. An AI model gets what the
    dashboard's Unpublish button sends through ``updateAiModel``."""
    if isinstance(item, AIModel):
        item.is_public = False
        item.is_active = False
        item.status = AIModelStatus.REGISTERED
    else:
        item.status = "DRAFT"  # the value every type uses
    item.save()
    close_pending(item, user, ReviewAction.UNPUBLISH)


def _stale_decline(review: PublishReview, item: Any) -> bool:
    """A declined request to unpublish says nothing about a draft."""
    return (
        review.action == ReviewAction.UNPUBLISH
        and review.state == ReviewState.CHANGES_REQUESTED
        and not is_live(item)
    )


def _sees_org_draft(user: Any, item: Any) -> bool:
    """AI models, publications and events: who sees the draft (never the public)."""
    if user.is_superuser or item.user_id == user.id:
        return True
    return bool(item.organization) and can_list_organization(user, item.organization)


def _chart_dataset(chart: Any) -> Optional[Dataset]:
    return chart.resource.dataset if isinstance(chart, ResourceChartDetails) else chart.dataset


def _can_edit_chart(user: Any, chart: Any) -> bool:
    dataset = _chart_dataset(chart)
    return dataset is not None and can_change_dataset(user, dataset)


def _can_see_chart_draft(user: Any, chart: Any) -> bool:
    dataset = _chart_dataset(chart)
    return dataset is not None and can_view_dataset_drafts(user, dataset)


@dataclass(frozen=True)
class ReviewKind:
    model: type[Model]
    # Submit and withdraw need this
    can_edit: Callable[[Any, Any], bool]
    # publishAccess needs this; published items are not public here
    can_see_draft: Callable[[Any, Any], bool]
    publish: Callable[[Any, Any], None]
    # Readiness without publishing, for submit
    check: Callable[[Any], None] = lambda item: None


REVIEW_KINDS: Dict[str, ReviewKind] = {
    ReviewItemType.DATASET: ReviewKind(
        Dataset, can_change_dataset, can_view_dataset_drafts, publish_dataset, assert_dataset_ready
    ),
    ReviewItemType.AI_MODEL: ReviewKind(
        AIModel, can_change_ai_model, _sees_org_draft, publish_ai_model, check_model_credentials
    ),
    ReviewItemType.USE_CASE: ReviewKind(
        UseCase, can_manage_item, can_manage_item, publish_use_case, assert_use_case_ready
    ),
    ReviewItemType.COLLABORATIVE: ReviewKind(
        Collaborative,
        can_manage_item,
        can_manage_item,
        publish_collaborative,
        assert_collaborative_ready,
    ),
    ReviewItemType.PUBLICATION: ReviewKind(
        Publication,
        lambda user, item: _user_manages_publication(user, item, "change"),
        _sees_org_draft,
        publish_publication,
        publication_service.assert_ready_to_publish,
    ),
    ReviewItemType.EVENT: ReviewKind(
        Event,
        lambda user, item: _user_manages_event(user, item, "change"),
        _sees_org_draft,
        publish_event,
        event_service.assert_ready_to_publish,
    ),
    ReviewItemType.CHART: ReviewKind(
        ResourceChartDetails, _can_edit_chart, _can_see_chart_draft, publish_chart
    ),
    ReviewItemType.CHART_IMAGE: ReviewKind(
        ResourceChartImage, _can_edit_chart, _can_see_chart_draft, publish_chart
    ),
}


def find_item(item_type: str, item_id: Any) -> Optional[Any]:
    try:
        return REVIEW_KINDS[item_type].model.objects.filter(pk=item_id).first()  # type: ignore[attr-defined]
    except (TypeError, ValueError, DjangoValidationError):
        return None  # a malformed id is a missing one


def _item_for(user: Any, item_type: str, item_id: Any, right: str) -> Any:
    """The item, if the user has this right on it. A missing item is refused
    like a forbidden one, so a refusal does not tell whether an id exists."""
    item = find_item(item_type, item_id)
    if item is None or not getattr(REVIEW_KINDS[item_type], right)(user, item):
        raise PublishRefused(NOT_ALLOWED)
    return item


def _run_ready(step: Callable[[], None]) -> None:
    """Publications, events and models report what is missing as a Django
    ValidationError; a review mutation must fail with a top-level error."""
    try:
        step()
    except DjangoValidationError as error:
        raise PublishRefused(f"Cannot publish yet: {' '.join(error.messages)}") from error


def publish_access(user: Any, item_type: str, item_id: Any) -> "tuple[bool, Any, Any]":
    """(may this user publish it, latest review or None, item)."""
    item = _item_for(user, item_type, item_id, "can_see_draft")
    kind = REVIEW_KINDS[item_type]
    can_publish = may_publish(user, item) and kind.can_edit(user, item)
    review = reviews_of(item).order_by("-id").first()
    if review and _stale_decline(review, item):
        review = None
    return can_publish, review, item


def _create_review(
    user: Any, item_type: str, item: Any, organization_id: int, **fields: Any
) -> PublishReview:
    """The one pending review an item may have."""
    try:
        with transaction.atomic():
            return PublishReview.objects.create(
                item_type=item_type,
                item_id=str(item.pk),  # never the caller's spelling of the id
                organization_id=organization_id,
                submitted_by=user,
                snapshot=review_snapshot.snapshot(item),
                **fields,
            )
    except IntegrityError:  # one is already pending, or another got there first
        raise PublishRefused(ALREADY_PENDING) from None


def submit_for_review(user: Any, item_type: str, item_id: Any) -> "tuple[PublishReview, Any]":
    item = _item_for(user, item_type, item_id, "can_edit")
    organization_id = organization_id_of(item)
    if organization_id is None:
        raise PublishRefused("Only an organisation's items are reviewed; publish it directly.")
    if is_live(item):
        raise PublishRefused("This is already published.")
    if reviews_of(item).filter(state=ReviewState.PENDING).exists():
        raise PublishRefused(ALREADY_PENDING)
    _run_ready(lambda: REVIEW_KINDS[item_type].check(item))
    return _create_review(user, item_type, item, organization_id), item


def request_unpublish(
    user: Any, item_type: str, item_id: Any, note: str
) -> "tuple[PublishReview, Any]":
    """Ask a publisher to unpublish. The item stays live, and locked, meanwhile."""
    item = _item_for(user, item_type, item_id, "can_edit")
    organization_id = organization_id_of(item)
    if organization_id is None:
        raise PublishRefused("Only an organisation's items are reviewed; unpublish it directly.")
    if not is_live(item):
        raise PublishRefused("This is not published.")
    if not note.strip():
        raise PublishRefused("A reason is required to request unpublishing.")
    review = _create_review(
        user,
        item_type,
        item,
        organization_id,
        action=ReviewAction.UNPUBLISH,
        request_note=note.strip(),
    )
    return review, item


def _close(review: PublishReview, state: str, reviewer: Any = None, note: str = "") -> None:
    review.state = state
    review.note = note
    if reviewer is not None:
        review.reviewed_by = reviewer
        review.reviewed_at = timezone.now()
    review.save()


def withdraw_review(user: Any, item_type: str, item_id: Any) -> "tuple[PublishReview, Any]":
    item = _item_for(user, item_type, item_id, "can_edit")
    with transaction.atomic():
        review = reviews_of(item).select_for_update().filter(state=ReviewState.PENDING).first()
        if review is None:
            raise PublishRefused("This is not waiting for review.")
        _close(review, ReviewState.WITHDRAWN)
    return review, item


def _pending_for_publisher(user: Any, review_id: Any) -> "tuple[PublishReview, Any]":
    """Lock the review for a decision by a publisher of the item's organisation.

    Call inside a transaction.
    """
    try:
        review = PublishReview.objects.select_for_update().filter(pk=int(review_id)).first()
    except (TypeError, ValueError):
        review = None
    item = find_item(review.item_type, review.item_id) if review else None
    # A chart image can be moved to another organisation's dataset while pending.
    if (
        review is None
        or item is None
        or organization_id_of(item) != review.organization_id
        or not publishes_for(user, review.organization_id)
    ):
        raise PublishRefused(NOT_PUBLISHER)
    if review.state != ReviewState.PENDING:
        raise PublishRefused("This is no longer waiting for review.")
    return review, item


def approve_review(user: Any, review_id: Any) -> "tuple[PublishReview, Any]":
    with transaction.atomic():
        review, item = _pending_for_publisher(user, review_id)
        if review.action == ReviewAction.UNPUBLISH:
            unpublish(item, user)
        else:
            _run_ready(lambda: REVIEW_KINDS[review.item_type].publish(item, user))
        review.refresh_from_db()  # either one closed it
    return review, item


def send_back_review(user: Any, review_id: Any, note: str) -> "tuple[PublishReview, Any]":
    with transaction.atomic():
        review, item = _pending_for_publisher(user, review_id)
        if not note.strip():
            raise PublishRefused("A note is required to send this back.")
        _close(review, ReviewState.CHANGES_REQUESTED, user, note.strip())
    return review, item


def review_changes(
    user: Any, review_id: Any
) -> "tuple[Optional[datetime], List[tuple[str, str, str]]]":
    """For a publisher deciding a pending review: (when the item was last reviewed,
    what has changed since). (None, []) when there is no earlier copy to compare."""
    with transaction.atomic():  # the shared check locks the row
        review, item = _pending_for_publisher(user, review_id)
        baseline = (
            reviews_of(item)
            # A chart image can have been another organisation's
            .filter(id__lt=review.id, organization_id=review.organization_id)
            .filter(snapshot__isnull=False)
            .exclude(state=ReviewState.WITHDRAWN)
            .order_by("-id")
            .first()
        )
        if baseline is None:
            return None, []
        return baseline.submitted_at, review_snapshot.changes(
            baseline.snapshot, review_snapshot.snapshot(item)
        )


def organization_reviews(
    user: Any, organization: Optional[Organization], state: Optional[str] = None
) -> "List[tuple[PublishReview, Any]]":
    """The latest review of each of the organisation's items, newest first."""
    if organization is None:
        return []
    if not (
        user.is_superuser
        or user.organizationmembership_set.filter(
            organization=organization, role__can_change=True
        ).exists()
    ):
        raise PublishRefused(NOT_ALLOWED)
    latest = (
        PublishReview.objects.filter(organization=organization)
        .values("item_type", "item_id")
        .annotate(latest=Max("id"))
        .values("latest")
    )
    reviews = (
        PublishReview.objects.filter(id__in=latest)
        .select_related("submitted_by", "reviewed_by")
        .defer("snapshot")
    )
    if state is not None:
        reviews = reviews.filter(state=state)
    # ponytail: one item query per review; in_bulk by type if the list grows slow
    found = [
        (review, find_item(review.item_type, review.item_id)) for review in reviews.order_by("-id")
    ]
    # An item moved to another organisation leaves this one's list
    return [
        (review, item)
        for review, item in found
        if item is not None
        and organization_id_of(item) == organization.id
        and not _stale_decline(review, item)
    ]
