"""Writing the organisation activity log.

Names only are stored: never values, arguments, headers, IP or user agent. A
failure to write is logged and swallowed, so the user's action never breaks.

GraphQL mutations are recorded by api/services/activity_mutations.py; REST
views call these functions.

Docs: ./activity_log_architecture.md
"""

from datetime import date, timedelta
from typing import Any, Iterable, Optional

import structlog
from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from api.models import Dataset, OrgActivity, Publication, ResourceChartDetails
from api.utils.enums import ActivityAction, ActivityItemType
from api.utils.user_privacy import public_display_name
from authorization.models import OrganizationMembership

logger = structlog.get_logger(__name__)

RETENTION = timedelta(days=365)
MERGE_WINDOW = timedelta(minutes=10)
OUTSIDER = "Outside the organisation"

_purged_on: Optional[date] = None


def enabled() -> bool:
    return bool(settings.ORG_ACTIVITY_LOG_ENABLED)


def display_name(user: Any) -> str:
    """A person's name as the log shows it; never their email address."""
    full = f"{user.first_name} {user.last_name}".strip()
    return public_display_name(full or user.username)


def purge() -> int:
    """Delete rows past the retention period."""
    old = OrgActivity.objects.filter(created_at__lt=timezone.now() - RETENTION)
    return old.delete()[0]


def _purge_daily() -> None:
    # ponytail: once a day per process, from a write; the command covers an idle server
    global _purged_on
    today = timezone.now().date()
    if _purged_on != today:
        _purged_on = today
        purge()


def record(
    organization_id: Optional[int],
    actor: Any,
    action: str,
    item_type: str,
    item_id: Any,
    item_name: str,
    changed_fields: Iterable[str] = (),
) -> None:
    """One action by a signed-in user. A repeat edit joins the recent row."""
    if not enabled():
        return
    try:
        with transaction.atomic():
            row = OrgActivity(
                organization_id=organization_id,
                actor=actor,
                actor_name=display_name(actor)[:300],
                action=action,
                item_type=item_type,
                item_id=str(item_id)[:36],
                item_name=(item_name or "")[:500],
                changed_fields=sorted(set(changed_fields)),
            )
            if action == ActivityAction.EDIT:
                recent = (
                    OrgActivity.objects.filter(
                        organization=row.organization_id,
                        actor=actor,
                        action=action,
                        item_type=item_type,
                        item_id=row.item_id,
                        created_at__gte=row.created_at - MERGE_WINDOW,
                    )
                    .order_by("-created_at")
                    .first()
                )
                if recent:
                    row.pk = recent.pk
                    row.changed_fields = sorted(
                        set(recent.changed_fields) | set(row.changed_fields)
                    )
            row.save()
        # Outside the row's transaction: a failed purge must not undo the row
        _purge_daily()
    except Exception:
        logger.exception("org_activity_record_failed", action=action, item_type=item_type)


def _downloaded(item: Any) -> "tuple[Optional[int], str, Any, str]":
    """(organisation, item type, item id, name) of a downloaded item."""
    if isinstance(item, Dataset):
        return item.organization_id, dataset_item_type(item), item.pk, item.title
    if isinstance(item, Publication):
        return item.organization_id, ActivityItemType.PUBLICATION, item.pk, item.title
    if isinstance(item, ResourceChartDetails):
        dataset = item.resource.dataset
        return dataset.organization_id, ActivityItemType.CHART, item.pk, item.name
    organization_id = item.dataset.organization_id if item.dataset else None
    return organization_id, ActivityItemType.CHART_IMAGE, item.pk, item.name


def record_download(item: Any, user: Any) -> None:
    """A dataset, chart, chart image or publication file was downloaded.

    A member is named. Anyone else is counted in one unnamed row per item per day.
    """
    if not enabled():
        return
    try:
        with transaction.atomic():
            organization_id, item_type, item_id, name = _downloaded(item)
            if organization_id is None:
                return
            if (
                user
                and user.is_authenticated
                and OrganizationMembership.objects.filter(
                    user=user, organization_id=organization_id
                ).exists()
            ):
                record(organization_id, user, ActivityAction.DOWNLOAD, item_type, item_id, name)
                return
            now = timezone.now()
            key = dict(
                organization_id=organization_id,
                actor=None,
                actor_name=OUTSIDER,
                action=ActivityAction.DOWNLOAD,
                item_type=item_type,
                item_id=str(item_id)[:36],
            )
            # ponytail: two first downloads of a day at once can make two rows
            today = OrgActivity.objects.filter(**key, created_at__date=now.date())
            if not today.update(count=F("count") + 1, created_at=now):
                OrgActivity.objects.create(**key, item_name=(name or "")[:500])
        _purge_daily()
    except Exception:
        logger.exception("org_activity_download_failed")


def dataset_item_type(dataset: Any) -> str:
    """A prompt dataset is a Dataset with a type of its own in the log."""
    if dataset.dataset_type == "PROMPT":
        return ActivityItemType.PROMPT_DATASET
    return ActivityItemType.DATASET
