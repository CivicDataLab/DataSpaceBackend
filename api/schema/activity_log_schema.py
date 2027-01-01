"""Reading the organisation activity log: the organisation's admins and owners,
and superusers, for the organisation in the request header.

Docs: api/services/activity_log_architecture.md
"""

import csv
import io
from datetime import date, datetime, time, timedelta
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import strawberry
from django.db.models import Count, Max, Q
from django.utils import timezone
from graphql import GraphQLError
from strawberry.types import Info
from strawberry_django.pagination import OffsetPaginationInput

from api.models import OrgActivity, Organization
from api.services import activity_log
from api.utils.enums import ActivityAction, ActivityItemType
from api.utils.publish_access import publishes_for
from authorization.models import OrganizationMembership

REFUSED = "You don't have permission to see this organisation's activity."
PAGE_SIZE = 50
MAX_PAGE_SIZE = 100
CSV_ROW_CAP = 10000
# A spreadsheet reads a cell starting with one of these as a formula
_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


@strawberry.input
class OrganizationActivityFilter:
    member_id: Optional[strawberry.ID] = None
    actions: Optional[List[str]] = None
    item_types: Optional[List[str]] = None
    date_from: Optional[date] = None
    # The whole of this day is included
    date_to: Optional[date] = None
    search: Optional[str] = None
    # IANA name, for the dates and the CSV times; UTC when empty
    timezone: Optional[str] = None


@strawberry.type
class OrganizationActivityRow:
    id: strawberry.ID
    created_at: datetime
    member_id: Optional[strawberry.ID]
    member_name: str
    action: str
    item_type: str
    item_id: str
    item_name: str
    changed_fields: List[str]
    count: int


@strawberry.type
class OrganizationActivityPage:
    items: List[OrganizationActivityRow]
    total_count: int


@strawberry.type
class ActivityMember:
    id: strawberry.ID
    name: str
    last_active_at: Optional[datetime]
    action_count: int
    is_current_member: bool


@strawberry.type
class ActivityCsv:
    filename: str
    content: str
    row_count: int
    truncated: bool


def _organization(info: Info) -> Organization:
    """The header organisation, if the caller may read its log."""
    organization = info.context.context.get("organization")
    # The organisation first: a superuser must not read rows that have none
    if (
        not activity_log.enabled()
        or organization is None
        or not publishes_for(info.context.user, organization.id)
    ):
        raise GraphQLError(REFUSED)
    return organization  # type: ignore[no-any-return]


def _zone(name: Optional[str]) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except (ValueError, ZoneInfoNotFoundError):
        raise GraphQLError(f"Unknown timezone: {name}") from None


def _filtered(organization: Organization, filters: Optional[OrganizationActivityFilter]) -> Any:
    """The organisation's rows that match, newest first."""
    rows = OrgActivity.objects.filter(organization=organization).order_by("-created_at", "-id")
    if filters is None:
        return rows
    if filters.member_id:
        if not str(filters.member_id).isdigit():
            return rows.none()
        rows = rows.filter(actor_id=int(filters.member_id))
    if filters.actions:
        rows = rows.filter(action__in=filters.actions)
    if filters.item_types:
        rows = rows.filter(item_type__in=filters.item_types)
    zone = _zone(filters.timezone)
    if filters.date_from:
        rows = rows.filter(created_at__gte=datetime.combine(filters.date_from, time.min, zone))
    if filters.date_to:
        next_day = filters.date_to + timedelta(days=1)
        rows = rows.filter(created_at__lt=datetime.combine(next_day, time.min, zone))
    if filters.search and filters.search.strip():
        term = filters.search.strip()
        rows = rows.filter(Q(item_name__icontains=term) | Q(actor_name__icontains=term))
    return rows


def _row(row: OrgActivity) -> OrganizationActivityRow:
    return OrganizationActivityRow(
        id=strawberry.ID(str(row.pk)),
        created_at=row.created_at,
        member_id=strawberry.ID(str(row.actor_id)) if row.actor_id else None,
        member_name=row.actor_name,
        action=row.action,
        item_type=row.item_type,
        item_id=row.item_id,
        item_name=row.item_name,
        changed_fields=row.changed_fields,
        count=row.count,
    )


def _cell(value: Any) -> str:
    text = str(value)
    return f"'{text}" if text.startswith(_FORMULA_STARTS) else text


def _csv(rows: Any, zone: ZoneInfo) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(
        [
            f"Time ({zone.key})",
            "Member",
            "Action",
            "Item type",
            "Item ID",
            "Item",
            "Changed fields",
            "Count",
        ]
    )
    for row in rows:
        writer.writerow(
            map(
                _cell,
                [
                    row.created_at.astimezone(zone).strftime("%Y-%m-%d %H:%M:%S"),
                    row.actor_name,
                    row.action,
                    row.item_type,
                    row.item_id,
                    row.item_name,
                    ", ".join(row.changed_fields),
                    row.count,
                ],
            )
        )
    return out.getvalue()


@strawberry.type(name="Query")
class Query:
    @strawberry.field
    def activity_log_enabled(self) -> bool:
        return activity_log.enabled()

    @strawberry.field
    def organization_activity(
        self,
        info: Info,
        filters: Optional[OrganizationActivityFilter] = None,
        pagination: Optional[OffsetPaginationInput] = None,
    ) -> OrganizationActivityPage:
        rows = _filtered(_organization(info), filters)
        offset, limit = 0, PAGE_SIZE
        if pagination:
            offset = max(pagination.offset, 0)
            if pagination.limit is not None and pagination.limit >= 0:
                limit = min(pagination.limit, MAX_PAGE_SIZE)
        return OrganizationActivityPage(
            items=[_row(row) for row in rows[offset : offset + limit]],
            total_count=rows.count(),
        )

    @strawberry.field
    def organization_activity_members(self, info: Info) -> List[ActivityMember]:
        """Every current member, and anyone else who has rows."""
        organization = _organization(info)
        stats = {
            row["actor"]: row
            for row in OrgActivity.objects.filter(organization=organization, actor__isnull=False)
            .values("actor")
            .annotate(last=Max("created_at"), total=Count("id"))
        }
        members: Dict[Any, Any] = {
            membership.user_id: membership.user
            for membership in OrganizationMembership.objects.filter(
                organization=organization
            ).select_related("user")
        }
        current = set(members)
        former = OrgActivity.objects.filter(
            organization=organization, actor_id__in=set(stats) - current
        ).select_related("actor")
        members.update({row.actor_id: row.actor for row in former})
        return sorted(
            (
                ActivityMember(
                    id=strawberry.ID(str(pk)),
                    name=activity_log.display_name(user),
                    last_active_at=stats.get(pk, {}).get("last"),
                    action_count=stats.get(pk, {}).get("total", 0),
                    is_current_member=pk in current,
                )
                for pk, user in members.items()
            ),
            key=lambda member: (member.name.lower(), int(member.id)),
        )

    @strawberry.field
    def organization_activity_csv(
        self, info: Info, filters: Optional[OrganizationActivityFilter] = None
    ) -> ActivityCsv:
        """The matching rows as a file, at most CSV_ROW_CAP. Logged as an export."""
        organization = _organization(info)
        rows = _filtered(organization, filters)
        total = rows.count()
        zone = _zone(filters.timezone if filters else None)
        content = _csv(rows[:CSV_ROW_CAP], zone)
        # After the file is built, so it does not list itself
        activity_log.record(
            organization.id,
            info.context.user,
            ActivityAction.EXPORT,
            ActivityItemType.ACTIVITY_LOG,
            organization.id,
            "Activity log",
        )
        today = timezone.now().astimezone(zone).date()
        return ActivityCsv(
            filename=f"{organization.slug}-activity-{today.isoformat()}.csv",
            content=content,
            row_count=min(total, CSV_ROW_CAP),
            truncated=total > CSV_ROW_CAP,
        )
