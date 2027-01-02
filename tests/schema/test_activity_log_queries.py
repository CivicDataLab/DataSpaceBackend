"""Who may read the activity log, its filters, members list and CSV export."""

import csv
import io
import types
import zoneinfo
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from api.models import OrgActivity
from api.schema import activity_log_schema
from authorization.models import OrganizationMembership
from tests import activity_kit
from tests import review_kit as kit
from tests.kit import assert_ok, assert_refused, run_graphql

LIST = """query ($filters: OrganizationActivityFilter, $pagination: OffsetPaginationInput) {
  organizationActivity(filters: $filters, pagination: $pagination) {
    totalCount
    items { memberId memberName action itemType itemId itemName changedFields count createdAt }
  }
}"""
MEMBERS = "{ organizationActivityMembers { id name lastActiveAt actionCount isCurrentMember } }"
CSV = """query ($filters: OrganizationActivityFilter) {
  organizationActivityCsv(filters: $filters) { filename content rowCount truncated }
}"""
QUERIES = [LIST, MEMBERS, CSV]


@pytest.fixture(autouse=True)
def log_on(settings: Any) -> None:
    settings.ORG_ACTIVITY_LOG_ENABLED = True


@pytest.fixture
def cast(people: Any) -> types.SimpleNamespace:
    return kit.add_publishers(people)


def add(org: Any, actor: Any, at: str = "2026-03-10T12:00:00", **fields: Any) -> OrgActivity:
    values = {
        "actor_name": actor.username if actor else "Outside the organisation",
        "action": "EDIT",
        "item_type": "DATASET",
        "item_id": "1",
        "item_name": "Rainfall",
        **fields,
    }
    when = datetime.fromisoformat(at).replace(tzinfo=timezone.utc)
    return OrgActivity.objects.create(organization=org, actor=actor, created_at=when, **values)


def listed(user: Any, org: Any, **variables: Any) -> Any:
    return assert_ok(run_graphql(LIST, user, org, **variables))["organizationActivity"]


def names(user: Any, org: Any, **filters: Any) -> list:
    return [item["itemName"] for item in listed(user, org, filters=filters)["items"]]


def exported(user: Any, org: Any, **filters: Any) -> "tuple[dict, list]":
    data = assert_ok(run_graphql(CSV, user, org, filters=filters))["organizationActivityCsv"]
    return data, list(csv.reader(io.StringIO(data["content"])))


# ─── Access ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("who", ["admin", "org_owner", "superuser"])
@pytest.mark.parametrize("query", QUERIES, ids=["list", "members", "csv"])
def test_publishers_read(cast: Any, query: str, who: str) -> None:
    assert_ok(run_graphql(query, getattr(cast, who), cast.org))


@pytest.mark.parametrize(
    "who", ["editor", "viewer", "org_manager", "other_admin", "stranger", "anonymous"]
)
@pytest.mark.parametrize("query", QUERIES, ids=["list", "members", "csv"])
def test_others_are_refused(cast: Any, query: str, who: str) -> None:
    add(cast.org, cast.admin)

    assert_refused(run_graphql(query, getattr(cast, who), cast.org), "permission")

    assert OrgActivity.objects.count() == 1  # a refused export records nothing


def test_auditors_are_refused(cast: Any) -> None:
    role = cast.roles["viewer"].__class__.objects.create(name="auditor", can_view=True)
    OrganizationMembership.objects.create(user=cast.stranger, organization=cast.org, role=role)

    assert_refused(run_graphql(LIST, cast.stranger, cast.org), "permission")


@pytest.mark.parametrize("who", ["admin", "superuser"])
def test_there_is_no_log_without_an_organisation(cast: Any, who: str) -> None:
    add(None, cast.admin)  # a deleted organisation's row

    assert_refused(run_graphql(LIST, getattr(cast, who), None), "permission")


def test_only_the_header_organisations_rows(cast: Any) -> None:
    add(cast.org, cast.admin, item_name="mine")
    add(cast.other_org, cast.other_admin, item_name="theirs")

    assert names(cast.admin, cast.org) == ["mine"]
    assert names(cast.other_admin, cast.other_org) == ["theirs"]
    assert_refused(run_graphql(LIST, cast.admin, cast.other_org), "permission")


def test_flag_off(cast: Any, settings: Any) -> None:
    query = "{ activityLogEnabled }"
    assert assert_ok(run_graphql(query, cast.anonymous))["activityLogEnabled"] is True

    settings.ORG_ACTIVITY_LOG_ENABLED = False

    assert assert_ok(run_graphql(query, cast.anonymous))["activityLogEnabled"] is False
    for other in QUERIES:
        assert_refused(run_graphql(other, cast.superuser, cast.org), "permission")


# ─── Filters and paging ───────────────────────────────────────────────────────


def test_newest_first_with_every_field(cast: Any) -> None:
    add(cast.org, cast.admin, "2026-03-09T00:00:00", item_name="old")
    add(cast.org, None, action="DOWNLOAD", item_name="new", count=3)

    page = listed(cast.admin, cast.org)

    assert page["totalCount"] == 2
    assert page["items"][0] == {
        "memberId": None,
        "memberName": "Outside the organisation",
        "action": "DOWNLOAD",
        "itemType": "DATASET",
        "itemId": "1",
        "itemName": "new",
        "changedFields": [],
        "count": 3,
        "createdAt": "2026-03-10T12:00:00+00:00",
    }
    assert page["items"][1]["memberId"] == str(cast.admin.pk)


@pytest.mark.parametrize(
    "filters,expected",
    [
        ({"actions": ["PUBLISH"]}, ["Budget"]),
        ({"itemTypes": ["EVENT"]}, ["Meet"]),
        ({"search": "rain"}, ["Rainfall"]),
        ({"search": "EDITOR"}, ["Meet"]),
        ({"memberId": "nobody"}, []),
        ({"actions": ["DELETE"]}, []),
        ({"actions": []}, ["Meet", "Budget", "Rainfall"]),
    ],
)
def test_filters(cast: Any, filters: dict, expected: list) -> None:
    add(cast.org, cast.admin, "2026-03-01T00:00:00")
    add(cast.org, cast.admin, "2026-03-02T00:00:00", action="PUBLISH", item_name="Budget")
    add(cast.org, cast.editor, "2026-03-03T00:00:00", item_type="EVENT", item_name="Meet")

    assert names(cast.admin, cast.org, **filters) == expected


def test_filter_by_member(cast: Any) -> None:
    add(cast.org, cast.admin, item_name="a")
    add(cast.org, cast.editor, item_name="b")

    assert names(cast.admin, cast.org, memberId=str(cast.editor.pk)) == ["b"]


def test_dates_include_the_whole_day_in_the_timezone(cast: Any) -> None:
    # 10 March in India runs from 9 March 18:30 UTC to 10 March 18:30 UTC
    for at, name in [
        ("2026-03-09T18:29:59", "before"),
        ("2026-03-09T18:30:00", "first"),
        ("2026-03-10T18:29:59", "last"),
        ("2026-03-10T18:30:00", "after"),
    ]:
        add(cast.org, cast.admin, at, item_name=name)
    day = {"dateFrom": "2026-03-10", "dateTo": "2026-03-10"}

    assert names(cast.admin, cast.org, timezone="Asia/Kolkata", **day) == ["last", "first"]
    assert names(cast.admin, cast.org, **day) == ["after", "last"]  # UTC


@pytest.mark.parametrize("zone", ["Mars/Base", "../etc/passwd"])
def test_unknown_timezone(cast: Any, zone: str) -> None:
    result = run_graphql(LIST, cast.admin, cast.org, filters={"timezone": zone})

    assert_refused(result, "Unknown timezone")


@pytest.mark.parametrize(
    "pagination,expected",
    [
        (None, 50),
        ({"limit": 2}, 2),
        ({"limit": 1000}, 100),
        ({"limit": -5}, 50),
        ({"offset": 119, "limit": 10}, 1),
        ({"offset": -3, "limit": 1}, 1),
    ],
)
def test_pages(cast: Any, pagination: Any, expected: int) -> None:
    for _ in range(120):
        add(cast.org, cast.admin)

    page = listed(cast.admin, cast.org, pagination=pagination)

    assert (page["totalCount"], len(page["items"])) == (120, expected)


# ─── Members ──────────────────────────────────────────────────────────────────


def test_members(cast: Any) -> None:
    add(cast.org, cast.editor, "2026-03-01T00:00:00")
    add(cast.org, cast.editor, "2026-03-05T00:00:00")
    add(cast.org, cast.stranger)  # acted, not a member now
    add(cast.org, None)
    add(cast.other_org, cast.viewer)

    result = assert_ok(run_graphql(MEMBERS, cast.admin, cast.org))
    members = {row["name"]: row for row in result["organizationActivityMembers"]}

    assert set(members) == {"admin", "editor", "viewer", "org_owner", "org_manager", "stranger"}
    assert members["editor"] == {
        "id": str(cast.editor.pk),
        "name": "editor",
        "lastActiveAt": "2026-03-05T00:00:00+00:00",
        "actionCount": 2,
        "isCurrentMember": True,
    }
    assert members["stranger"]["isCurrentMember"] is False
    assert (members["viewer"]["actionCount"], members["viewer"]["lastActiveAt"]) == (0, None)


# ─── CSV ──────────────────────────────────────────────────────────────────────


def test_csv_in_the_requested_timezone(cast: Any) -> None:
    add(cast.org, cast.admin, changed_fields=["title", "license"])

    data, rows = exported(cast.admin, cast.org, timezone="Asia/Kolkata")

    assert data["filename"].startswith("org-activity-") and data["filename"].endswith(".csv")
    assert (data["rowCount"], data["truncated"]) == (1, False)
    assert rows == [
        [
            "Time (Asia/Kolkata)",
            "Member",
            "Action",
            "Item type",
            "Item ID",
            "Item",
            "Changed fields",
            "Count",
        ],
        ["2026-03-10 17:30:00", "admin", "EDIT", "DATASET", "1", "Rainfall", "title, license", "1"],
    ]


@pytest.mark.parametrize("start", ["=", "+", "-", "@", "\t", "\r"])
def test_csv_neutralises_formulas(cast: Any, start: str) -> None:
    add(cast.org, cast.admin, item_name=f"{start}cmd", actor_name=f"{start}me")

    _, rows = exported(cast.admin, cast.org)

    assert (rows[1][1], rows[1][5]) == (f"'{start}me", f"'{start}cmd")


def test_csv_keeps_ordinary_text(cast: Any) -> None:
    add(cast.org, cast.admin, item_name='a, "b" = c')

    _, rows = exported(cast.admin, cast.org)

    assert rows[1][5] == 'a, "b" = c'


def test_csv_is_capped(cast: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(activity_log_schema, "CSV_ROW_CAP", 2)
    for day in (1, 2, 3):
        add(cast.org, cast.admin, f"2026-03-0{day}T00:00:00", item_name=str(day))

    data, rows = exported(cast.admin, cast.org)

    assert (data["rowCount"], data["truncated"]) == (2, True)
    assert [row[5] for row in rows[1:]] == ["3", "2"]


def test_csv_records_the_export_after_building_the_file(cast: Any) -> None:
    add(cast.org, cast.admin)

    data, _ = exported(cast.admin, cast.org, actions=["EDIT"])

    assert data["rowCount"] == 1 and "EXPORT" not in data["content"]
    row = activity_kit.rows()[-1]
    assert (row.action, row.item_type, row.item_id, row.actor) == (
        "EXPORT",
        "ACTIVITY_LOG",
        str(cast.org.pk),
        cast.admin,
    )
    assert row.created_at > datetime.now(timezone.utc) - timedelta(minutes=1)


# Chrome still reports India by its old name
@pytest.mark.parametrize("system_database", [True, False], ids=["system", "tzdata-package"])
def test_old_timezone_alias(cast: Any, system_database: bool) -> None:
    add(cast.org, cast.admin, "2026-03-09T18:30:00", item_name="first")
    add(cast.org, cast.admin, "2026-03-09T18:29:59", item_name="before")
    # Without a system database (or one that dropped old names) the tzdata package answers
    zoneinfo.reset_tzpath(None if system_database else [])
    zoneinfo.ZoneInfo.clear_cache()
    try:
        found = names(cast.admin, cast.org, dateFrom="2026-03-10", timezone="Asia/Calcutta")
        _, rows = exported(cast.admin, cast.org, timezone="Asia/Calcutta")
    finally:
        zoneinfo.reset_tzpath()
        zoneinfo.ZoneInfo.clear_cache()

    assert found == ["first"]
    assert rows[0][0] == "Time (Asia/Calcutta)" and rows[1][0] == "2026-03-10 00:00:00"


def test_member_ids_are_the_organisations_user_ids(cast: Any) -> None:
    add(cast.org, cast.editor)
    users = assert_ok(run_graphql("{ userByOrganization { id } }", cast.admin, cast.org))
    members = assert_ok(run_graphql(MEMBERS, cast.admin, cast.org))
    (row,) = listed(cast.admin, cast.org)["items"]

    user_ids = {user["id"] for user in users["userByOrganization"]}
    assert {member["id"] for member in members["organizationActivityMembers"]} == user_ids
    assert row["memberId"] == str(cast.editor.pk) and row["memberId"] in user_ids
