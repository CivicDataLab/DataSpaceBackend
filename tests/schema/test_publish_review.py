"""Submit for review, withdraw, approve, send back (api/services/publishing.py)."""

import types
import uuid
from typing import Any
from unittest.mock import patch

import pytest
from django.db import IntegrityError

from api.models import (
    AIModelVersion,
    PublishReview,
    ResourceChartImage,
    VersionProvider,
)
from api.utils.enums import ReviewState
from api.utils.publish_access import NOT_PUBLISHER
from tests import review_kit as kit
from tests.kit import run_graphql

FIELDS = """id itemType itemId itemTitle datasetId state note submittedByName
    submittedAt reviewedByName reviewedAt"""
REVIEWABLE = [kind for kind in kit.KINDS if kind != "prompt"]


@pytest.fixture
def cast(people: Any) -> types.SimpleNamespace:
    return kit.add_publishers(people)


def _item_call(mutation: str, kind: str, item_id: Any, user: Any, org: Any) -> Any:
    return run_graphql(
        f"mutation($t: ReviewItemType!, $i: String!) {{ {mutation}(itemType: $t, itemId: $i) "
        f"{{ {FIELDS} }} }}",
        user,
        org,
        t=kit.ITEM_TYPE[kind].name,
        i=str(item_id),
    )


def submit(kind: str, item: Any, user: Any) -> Any:
    return _item_call("submitForReview", kind, item.pk, user, kit.org_of(item))


def withdraw(kind: str, item: Any, user: Any) -> Any:
    return _item_call("withdrawReview", kind, item.pk, user, kit.org_of(item))


def approve(review_id: Any, user: Any, org: Any) -> Any:
    return run_graphql(
        f"mutation($r: ID!) {{ approveReview(reviewId: $r) {{ {FIELDS} }} }}",
        user,
        org,
        r=str(review_id),
    )


def send_back(review_id: Any, user: Any, org: Any, note: str) -> Any:
    return run_graphql(
        f"mutation($r: ID!, $n: String!) {{ sendBackReview(reviewId: $r, note: $n) {{ {FIELDS} }} }}",
        user,
        org,
        r=str(review_id),
        n=note,
    )


def access(kind: str, item_id: Any, user: Any, org: Any) -> Any:
    return run_graphql(
        f"query($t: ReviewItemType!, $i: String!) {{ publishAccess(itemType: $t, itemId: $i) "
        f"{{ canPublish review {{ {FIELDS} }} }} }}",
        user,
        org,
        t=kit.ITEM_TYPE[kind].name,
        i=str(item_id),
    )


def reviews(user: Any, org: Any, state: Any = None) -> Any:
    return run_graphql(
        f"query($s: ReviewState) {{ publishReviews(state: $s) {{ {FIELDS} }} }}",
        user,
        org,
        s=state,
    )


def ok(result: Any) -> Any:
    assert result.errors is None, result.errors
    return next(iter(result.data.values()))


def refusal(result: Any) -> str:
    """The message of a top-level refusal (never data the frontend reads as success)."""
    assert result.errors and len(result.errors) == 1, (result.errors, result.data)
    assert result.errors[0].path, result.errors  # from the resolver, not a bad query
    assert result.data is None, result.data
    return result.errors[0].message


def denied(who: str, result: Any) -> bool:
    expected = "not authenticated" if who == "anonymous" else "permission"
    return expected in refusal(result)


# The life of a review


@pytest.mark.parametrize("kind", kit.KINDS)
def test_submit_then_approve(cast: Any, kind: str) -> None:
    item = kit.make(kind, cast.editor, cast.org)

    sent = ok(submit(kind, item, cast.editor))

    assert sent["state"] == "PENDING"
    assert sent["itemType"] == kit.ITEM_TYPE[kind].name
    assert sent["itemId"] == str(item.pk)
    assert sent["itemTitle"] == kit.name_of(item)
    assert sent["datasetId"] == (
        str(kit.children(kind, item, cast.editor).dataset)
        if kind == "chart_image"
        else str(item.resource.dataset_id) if kind == "chart" else None
    )
    assert sent["submittedByName"] == "editor"  # no email address
    assert sent["reviewedByName"] is None and sent["reviewedAt"] is None
    assert not kit.is_published(item)

    approved = ok(approve(sent["id"], cast.admin, cast.org))

    assert approved["state"] == "APPROVED"
    assert approved["reviewedByName"] == "admin" and approved["reviewedAt"]
    assert kit.is_published(item)
    assert PublishReview.objects.count() == 1


@pytest.mark.parametrize("who", ["org_owner", "superuser"])
def test_owners_and_superusers_approve(cast: Any, who: str) -> None:
    item = kit.make("event", cast.editor, cast.org)
    sent = ok(submit("event", item, cast.editor))

    assert ok(approve(sent["id"], getattr(cast, who), cast.org))["state"] == "APPROVED"


@pytest.mark.parametrize("decide", ["approve", "send_back"])
@pytest.mark.parametrize(
    "who", ["editor", "org_manager", "viewer", "other_admin", "stranger", "anonymous"]
)
def test_only_publishers_of_the_organisation_decide(cast: Any, who: str, decide: str) -> None:
    item = kit.make("dataset", cast.editor, cast.org)
    sent = ok(submit("dataset", item, cast.editor))
    user = getattr(cast, who)
    # Whatever organisation the header names, the item's decides
    for org in (cast.org, cast.other_org, None):
        result = (
            approve(sent["id"], user, org)
            if decide == "approve"
            else send_back(sent["id"], user, org, "no")
        )
        assert denied(who, result)
    assert not kit.is_published(item)
    assert PublishReview.objects.get().state == ReviewState.PENDING


def test_send_back_then_resubmit(cast: Any) -> None:
    item = kit.make("publication", cast.editor, cast.org)
    first = ok(submit("publication", item, cast.editor))

    for blank in ("", "   "):
        assert "note is required" in refusal(send_back(first["id"], cast.admin, cast.org, blank))
    returned = ok(send_back(first["id"], cast.admin, cast.org, " Add a summary "))

    assert returned["state"] == "CHANGES_REQUESTED"
    assert returned["note"] == "Add a summary"
    assert returned["reviewedByName"] == "admin"
    assert not kit.is_published(item)
    assert kit.went_through(kit.act("publication", "edit", item, cast.editor))

    second = ok(submit("publication", item, cast.editor))

    assert second["state"] == "PENDING" and second["id"] != first["id"]
    latest = ok(access("publication", item.pk, cast.editor, cast.org))["review"]
    assert latest["id"] == second["id"]
    assert [r["id"] for r in ok(reviews(cast.admin, cast.org))] == [second["id"]]


@pytest.mark.parametrize("who", ["editor", "org_manager", "admin"])
def test_withdraw_unlocks(cast: Any, who: str) -> None:
    item = kit.make("use_case", cast.editor, cast.org)
    ok(submit("use_case", item, cast.editor))
    assert not kit.went_through(kit.act("use_case", "edit", item, cast.editor))

    withdrawn = ok(withdraw("use_case", item, getattr(cast, who)))

    assert withdrawn["state"] == "WITHDRAWN"
    assert kit.went_through(kit.act("use_case", "edit", item, cast.editor))
    assert "not waiting" in refusal(withdraw("use_case", item, cast.editor))
    assert "no longer waiting" in refusal(approve(withdrawn["id"], cast.admin, cast.org))


def test_a_decided_review_cannot_be_decided_again(cast: Any) -> None:
    item = kit.make("event", cast.editor, cast.org)
    sent = ok(submit("event", item, cast.editor))
    ok(approve(sent["id"], cast.admin, cast.org))

    assert "no longer waiting" in refusal(approve(sent["id"], cast.admin, cast.org))
    assert "no longer waiting" in refusal(send_back(sent["id"], cast.admin, cast.org, "late"))


@pytest.mark.parametrize("kind", kit.KINDS)
def test_direct_publish_closes_the_pending_review(cast: Any, kind: str) -> None:
    item = kit.make(kind, cast.editor, cast.org)
    ok(submit(kind, item, cast.editor))

    assert kit.went_through(kit.act(kind, "publish", item, cast.admin))

    review = PublishReview.objects.get()
    assert review.state == ReviewState.APPROVED
    assert review.reviewed_by == cast.admin and review.reviewed_at


@pytest.mark.parametrize("kind", kit.KINDS)
def test_deleting_the_item_removes_its_reviews(cast: Any, kind: str) -> None:
    item = kit.make(kind, cast.editor, cast.org)
    ok(submit(kind, item, cast.editor))

    assert kit.went_through(kit.act(kind, "delete", item, cast.admin))

    assert not PublishReview.objects.exists()


def test_deleting_a_dataset_removes_its_charts_reviews(cast: Any) -> None:
    chart = kit.make("chart", cast.editor, cast.org)
    ok(submit("chart", chart, cast.editor))

    chart.resource.dataset.delete()

    assert not PublishReview.objects.exists()


# What can be submitted, and by whom


@pytest.mark.parametrize("who", ["viewer", "other_admin", "stranger", "anonymous"])
@pytest.mark.parametrize("kind", REVIEWABLE)
def test_submit_and_withdraw_need_edit_rights(cast: Any, kind: str, who: str) -> None:
    item = kit.make(kind, cast.editor, cast.org)
    user = getattr(cast, who)

    assert denied(who, submit(kind, item, user))
    assert not PublishReview.objects.exists()

    kit.set_pending(kind, item, cast.editor)
    assert denied(who, withdraw(kind, item, user))
    assert PublishReview.objects.get().state == ReviewState.PENDING


def test_second_pending_review_is_refused(cast: Any) -> None:
    item = kit.make("dataset", cast.editor, cast.org)
    ok(submit("dataset", item, cast.editor))

    assert "already waiting" in refusal(submit("dataset", item, cast.admin))
    with pytest.raises(IntegrityError):
        kit.set_pending("dataset", item, cast.editor)


def test_submit_that_loses_a_race_is_refused_cleanly(cast: Any) -> None:
    item = kit.make("event", cast.editor, cast.org)

    with patch.object(PublishReview.objects, "create", side_effect=IntegrityError("unique")):
        message = refusal(submit("event", item, cast.editor))

    assert message == "This is already waiting for review."


@pytest.mark.parametrize("kind", kit.KINDS)
def test_published_items_are_not_submitted(cast: Any, kind: str) -> None:
    item = kit.make(kind, cast.editor, cast.org, live=True)

    assert "already published" in refusal(submit(kind, item, cast.editor))


@pytest.mark.parametrize("kind", kit.KINDS)
def test_individual_items_are_not_submitted(cast: Any, kind: str) -> None:
    item = kit.make(kind, cast.stranger, None)

    assert "publish it directly" in refusal(submit(kind, item, cast.stranger))
    assert not PublishReview.objects.exists()


@pytest.mark.parametrize("kind", REVIEWABLE)
@pytest.mark.parametrize("item_id", [str(uuid.uuid4()), "999999", "not-an-id", ""])
def test_missing_and_malformed_ids_are_refused_like_forbidden_ones(
    cast: Any, kind: str, item_id: str
) -> None:
    for result in (
        _item_call("submitForReview", kind, item_id, cast.admin, cast.org),
        _item_call("withdrawReview", kind, item_id, cast.admin, cast.org),
        access(kind, item_id, cast.admin, cast.org),
    ):
        assert refusal(result) == "You don't have permission to do this."


@pytest.mark.parametrize("review_id", ["999999", "x", ""])
def test_missing_review_is_refused(cast: Any, review_id: str) -> None:
    assert refusal(approve(review_id, cast.admin, cast.org)) == NOT_PUBLISHER


# Readiness


def _make_incomplete(kind: str, item: Any) -> None:
    if kind == "dataset":
        item.resources.all().delete()
    elif kind in ("use_case", "collaborative", "publication"):
        item.sectors.clear()
    elif kind == "event":
        type(item).objects.filter(pk=item.pk).update(location="")
    else:
        version = AIModelVersion.objects.create(ai_model=item, version="1", is_latest=True)
        VersionProvider.objects.create(version=version, provider="OPENAI", api_auth_type="BEARER")


CHECKED = ["dataset", "use_case", "collaborative", "publication", "event", "ai_model"]


@pytest.mark.parametrize("kind", CHECKED)
def test_incomplete_item_cannot_be_submitted(cast: Any, kind: str) -> None:
    item = kit.make(kind, cast.editor, cast.org)
    _make_incomplete(kind, item)

    assert "Cannot publish yet" in refusal(submit(kind, item, cast.editor))
    assert not PublishReview.objects.exists()


@pytest.mark.parametrize("kind", CHECKED)
def test_approval_runs_the_publish_checks(cast: Any, kind: str) -> None:
    item = kit.make(kind, cast.editor, cast.org)
    sent = ok(submit(kind, item, cast.editor))
    _make_incomplete(kind, item)  # changed under the review, e.g. by a cascade

    assert "Cannot publish yet" in refusal(approve(sent["id"], cast.admin, cast.org))

    assert not kit.is_published(item)
    assert PublishReview.objects.get().state == ReviewState.PENDING


def test_approval_is_one_transaction(cast: Any) -> None:
    item = kit.make("event", cast.editor, cast.org)
    sent = ok(submit("event", item, cast.editor))

    with patch("api.services.publishing.close_pending", side_effect=ValueError("boom")):
        assert refusal(approve(sent["id"], cast.admin, cast.org)) == "boom"

    assert not kit.is_published(item)


def test_an_image_moved_to_another_organisation_is_not_approved(cast: Any) -> None:
    image = kit.make("chart_image", cast.editor, cast.org)
    sent = ok(submit("chart_image", image, cast.editor))
    theirs = kit.make("dataset", cast.other_admin, cast.other_org)
    ResourceChartImage.objects.filter(pk=image.pk).update(dataset=theirs)

    for user, org in ((cast.admin, cast.org), (cast.other_admin, cast.other_org)):
        assert refusal(approve(sent["id"], user, org)) == NOT_PUBLISHER
    assert not kit.is_published(image)


# Queries


def test_can_publish_here(cast: Any) -> None:
    def here(user: Any, org: Any) -> Any:
        return run_graphql("{ canPublishHere }", user, org)

    for who in ("admin", "org_owner", "superuser"):
        assert ok(here(getattr(cast, who), cast.org)) is True
    for who in ("editor", "org_manager", "viewer", "other_admin", "stranger"):
        assert ok(here(getattr(cast, who), cast.org)) is False
    assert ok(here(cast.editor, None)) is True  # an individual item
    assert here(cast.anonymous, cast.org).errors


@pytest.mark.parametrize("kind", REVIEWABLE)
def test_publish_access(cast: Any, kind: str) -> None:
    item = kit.make(kind, cast.editor, cast.org)
    org = cast.org

    assert ok(access(kind, item.pk, cast.editor, org)) == {"canPublish": False, "review": None}
    assert ok(access(kind, item.pk, cast.admin, org))["canPublish"] is True
    for who in ("other_admin", "stranger", "anonymous"):
        assert denied(who, access(kind, item.pk, getattr(cast, who), org))

    ok(submit(kind, item, cast.editor))
    assert ok(access(kind, item.pk, cast.editor, org))["review"]["state"] == "PENDING"


@pytest.mark.parametrize("kind", ["dataset", "ai_model", "publication", "event", "chart"])
def test_a_viewer_sees_the_state_but_cannot_publish(cast: Any, kind: str) -> None:
    item = kit.make(kind, cast.editor, cast.org)

    assert ok(access(kind, item.pk, cast.viewer, cast.org))["canPublish"] is False


@pytest.mark.parametrize("kind", REVIEWABLE)
def test_publishing_something_does_not_open_its_review_to_the_public(cast: Any, kind: str) -> None:
    item = kit.make(kind, cast.editor, cast.org, live=True)

    assert "permission" in refusal(access(kind, item.pk, cast.stranger, cast.org))


def test_reviews_list(cast: Any) -> None:
    dataset = kit.make("dataset", cast.editor, cast.org)
    event = kit.make("event", cast.editor, cast.org)
    theirs = kit.make("event", cast.other_admin, cast.other_org)
    ok(submit("dataset", dataset, cast.editor))
    first = ok(submit("event", event, cast.editor))
    ok(send_back(first["id"], cast.admin, cast.org, "date"))
    ok(submit("event", theirs, cast.other_admin))

    def titles(*args: Any) -> list:
        return [(r["itemType"], r["state"]) for r in ok(reviews(*args))]

    newest_first = [("EVENT", "CHANGES_REQUESTED"), ("DATASET", "PENDING")]
    assert titles(cast.admin, cast.org) == newest_first
    assert titles(cast.editor, cast.org) == newest_first
    assert titles(cast.admin, cast.org, "PENDING") == [("DATASET", "PENDING")]
    assert titles(cast.admin, None) == []
    for who in ("viewer", "stranger", "other_admin"):
        assert "permission" in refusal(reviews(getattr(cast, who), cast.org))
    assert reviews(cast.anonymous, cast.org).errors


def test_reviews_list_filters_on_the_latest_state(cast: Any) -> None:
    event = kit.make("event", cast.editor, cast.org)
    first = ok(submit("event", event, cast.editor))
    ok(send_back(first["id"], cast.admin, cast.org, "date"))
    ok(submit("event", event, cast.editor))

    assert ok(reviews(cast.admin, cast.org, "CHANGES_REQUESTED")) == []


def test_approval_is_recorded_as_publishing(cast: Any) -> None:
    item = kit.make("dataset", cast.editor, cast.org)
    sent = ok(submit("dataset", item, cast.editor))

    with patch("api.schema.publish_review_schema.record_activity") as record:
        ok(approve(sent["id"], cast.admin, cast.org))

    assert record.call_args.kwargs["verb"] == "published"
    assert record.call_args.kwargs["actor"] == cast.admin


def test_a_failing_activity_record_does_not_undo_the_approval(cast: Any) -> None:
    item = kit.make("dataset", cast.editor, cast.org)
    sent = ok(submit("dataset", item, cast.editor))

    with patch(
        "api.schema.publish_review_schema.record_activity", side_effect=RuntimeError("down")
    ):
        assert ok(approve(sent["id"], cast.admin, cast.org))["state"] == "APPROVED"
    assert kit.is_published(item)
