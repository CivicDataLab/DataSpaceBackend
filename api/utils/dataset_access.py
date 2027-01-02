"""Who may see or change a dataset and the things hanging off it.

Resources, charts, chart images and access models have no rights of their own:
anyone who may change the dataset may change them, and they are visible to
whoever may see the dataset. The organisation is always the dataset's own;
nothing here reads the request's organisation header.
"""

from typing import Any, Optional

import structlog
from django.db.models import Q
from strawberry.permission import BasePermission
from strawberry.types import Info

from api.models import Dataset
from api.utils.enums import ChartStatus, DatasetStatus
from api.utils.publish_access import (
    is_live_or_pending,
    require_publisher,
    require_unlocked,
)
from authorization.models import DatasetPermission, OrganizationMembership

logger = structlog.get_logger(__name__)

# Organisation roles that may edit the organisation's datasets, by name.
DATASET_EDITOR_ROLE_NAMES = ["admin", "editor", "owner"]


def can_change_dataset(user: Any, dataset: Dataset) -> bool:
    """The one dataset edit rule, also used by UpdateDatasetPermission."""
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser or dataset.user_id == user.id:
        return True
    if (
        dataset.organization_id
        and OrganizationMembership.objects.filter(
            user=user,
            organization_id=dataset.organization_id,
            role__name__in=DATASET_EDITOR_ROLE_NAMES,
        ).exists()
    ):
        return True
    dataset_perm = (
        DatasetPermission.objects.filter(user=user, dataset=dataset).select_related("role").first()
    )
    return bool(
        dataset_perm
        and dataset_perm.role.can_change
        and dataset.status == DatasetStatus.DRAFT.value
    )


def can_delete_dataset(user: Any, dataset: Dataset) -> bool:
    """Its owner, a superuser, or a member of the dataset's own organisation whose role
    can delete. Per-dataset grants (`DatasetPermission`) don't give delete rights, the
    same as use cases and collaboratives (`api/utils/owned_item_access.py`)."""
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser or dataset.user_id == user.id:
        return True
    return bool(
        dataset.organization_id
        and OrganizationMembership.objects.filter(
            user=user, organization_id=dataset.organization_id, role__can_delete=True
        ).exists()
    )


def can_view_dataset(user: Any, dataset: Dataset) -> bool:
    """Published datasets are public; otherwise any one grant is enough."""
    if dataset.status == DatasetStatus.PUBLISHED.value:
        return True
    return can_view_dataset_drafts(user, dataset)


def can_view_dataset_drafts(user: Any, dataset: Dataset) -> bool:
    """Whether the caller may see the dataset's unpublished parts (draft charts).

    The grants of `can_view_dataset` without "published is public": a published
    dataset's draft and withdrawn charts stay with the people who work on it.
    """
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser or dataset.user_id == user.id:
        return True
    if (
        dataset.organization_id
        and OrganizationMembership.objects.filter(
            user=user, organization_id=dataset.organization_id, role__can_view=True
        ).exists()
    ):
        return True
    if DatasetPermission.objects.filter(user=user, dataset=dataset, role__can_view=True).exists():
        return True
    return can_change_dataset(user, dataset)


def viewable_datasets_q(user: Any, prefix: str = "") -> Q:
    """`can_view_dataset` as a filter, for lists. `prefix` reaches the dataset, e.g. "dataset__"."""
    published = Q(**{f"{prefix}status": DatasetStatus.PUBLISHED.value})
    if not user or not user.is_authenticated:
        return published
    if user.is_superuser:
        return Q()
    return published | _granted_datasets_q(user, prefix)


def _granted_datasets_q(user: Any, prefix: str) -> Q:
    """Datasets a signed-in, non-superuser caller has a grant on, published or not."""
    orgs = OrganizationMembership.objects.filter(user=user).filter(
        Q(role__can_view=True) | Q(role__name__in=DATASET_EDITOR_ROLE_NAMES)
    )
    shared = DatasetPermission.objects.filter(user=user, role__can_view=True)
    draft_editors = DatasetPermission.objects.filter(
        user=user, role__can_change=True, dataset__status=DatasetStatus.DRAFT.value
    )
    return (
        Q(**{f"{prefix}user_id": user.id})
        | Q(**{f"{prefix}organization_id__in": orgs.values("organization_id")})
        | Q(**{f"{prefix}id__in": shared.values("dataset_id")})
        | Q(**{f"{prefix}id__in": draft_editors.values("dataset_id")})
    )


def visible_charts_q(user: Any, dataset_prefix: str) -> Q:
    """Charts or chart images the caller may see, as a filter.

    Published charts of datasets the caller may see; draft and unpublished
    charts only for people with a grant on the dataset (`can_view_dataset_drafts`).
    `dataset_prefix` reaches the dataset: "dataset__" for images,
    "resource__dataset__" for built charts.
    """
    public = Q(status=ChartStatus.PUBLISHED.value) & Q(
        **{f"{dataset_prefix}status": DatasetStatus.PUBLISHED.value}
    )
    if not user or not user.is_authenticated:
        return public
    if user.is_superuser:
        return Q()
    return public | _granted_datasets_q(user, dataset_prefix)


def can_view_chart(user: Any, chart_status: str, dataset: Dataset) -> bool:
    """`visible_charts_q` for one chart or chart image."""
    if chart_status == ChartStatus.PUBLISHED.value and dataset.status == (
        DatasetStatus.PUBLISHED.value
    ):
        return True
    return can_view_dataset_drafts(user, dataset)


def log_access_denied(
    info: Info, user: Any, reason: str, dataset: Optional[Dataset] = None
) -> bool:
    """Record one warning for a refused request, and return False."""
    logger.warning(
        "dataset access denied",
        operation=info.field_name,
        user_id=getattr(user, "id", None),
        reason=reason,
        dataset_id=str(dataset.id) if dataset else None,
        organization_id=dataset.organization_id if dataset else None,
    )
    return False


class ChangeDatasetPartPermission(BasePermission):
    """Base for mutations on something that belongs to a dataset.

    Subclasses return every dataset the call touches (the one the object is in
    now and, when it is being moved, the one it goes to); the user needs edit
    rights on all of them. A missing ID is refused the same way, so the answer
    does not reveal whether an ID exists.

    ``targets`` are the things whose published or review state locks the change
    (api/utils/publish_access.py): the datasets, or for charts the chart itself.
    """

    message = "You don't have permission to change this dataset"

    def datasets(self, kwargs: Any) -> Optional[list]:
        """The datasets the call touches, or None if any ID does not exist."""
        raise NotImplementedError

    def targets(self, kwargs: Any, datasets: list) -> list:
        return datasets

    def has_permission(self, source: Any, info: Info, **kwargs: Any) -> bool:
        user = getattr(info.context, "user", None)
        if not user or not user.is_authenticated:
            return log_access_denied(info, user, "not_signed_in")
        datasets = self.datasets(kwargs)
        if not datasets:
            return log_access_denied(info, user, "target_not_found")
        for dataset in datasets:
            if not can_change_dataset(user, dataset):
                return log_access_denied(info, user, "not_allowed", dataset)
        for target in self.targets(kwargs, datasets):
            require_unlocked(user, target)
            # A published or pending chart must not be moved into an
            # organisation the caller does not publish for.
            if is_live_or_pending(target):
                for dataset in datasets:
                    require_publisher(user, dataset)
        return True
