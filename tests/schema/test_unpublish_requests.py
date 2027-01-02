"""An editor asks for a live item to be unpublished; a publisher decides."""

import types
from typing import Any

import pytest

from api.models import PublishReview
from tests import review_kit as kit
from tests.kit import run_graphql
from tests.schema.test_publish_review import (
    FIELDS,
    access,
    approve,
    denied,
    ok,
    refusal,
    reviews,
    send_back,
    submit,
    withdraw,
)

REQUEST_FIELDS = f"{FIELDS} action requestNote"


@pytest.fixture
def cast(people: Any) -> types.SimpleNamespace:
    return kit.add_publishers(people)


def request(kind: str, item: Any, user: Any, note: str = "outdated", org: Any = None) -> Any:
    return run_graphql(
        "mutation($t: ReviewItemType!, $i: String!, $n: String!) "
        f"{{ requestUnpublish(itemType: $t, itemId: $i, note: $n) {{ {REQUEST_FIELDS} }} }}",
        user,
        org or kit.org_of(item),
        t=kit.ITEM_TYPE[kind].name,
        i=str(item.pk),
        n=note,
    )


def live(cast: Any, kind: str) -> Any:
    return kit.make(kind, cast.editor, cast.org, live=True)


def state_of(review_id: Any) -> str:
    return PublishReview.objects.get(pk=review_id).state


@pytest.mark.parametrize("kind", kit.KINDS)
def test_request_then_approve_unpublishes(cast: Any, kind: str) -> None:
    item = live(cast, kind)

    sent = ok(request(kind, item, cast.editor, "  outdated  "))

    assert (sent["state"], sent["action"]) == ("PENDING", "UNPUBLISH")
    assert (sent["requestNote"], sent["note"]) == ("outdated", "")
    assert kit.is_published(item)  # live until the decision

    approved = ok(approve(sent["id"], cast.admin, cast.org))

    assert approved["state"] == "APPROVED"
    assert not kit.is_published(item)


@pytest.mark.parametrize("action", ["edit", "delete", "unpublish"])
@pytest.mark.parametrize("kind", kit.KINDS)
def test_a_requested_item_stays_locked(cast: Any, kind: str, action: str) -> None:
    item = live(cast, kind)
    ok(request(kind, item, cast.editor))

    result = kit.act(kind, action, item, cast.editor)

    assert not kit.went_through(result)
    assert kit.is_published(item)


@pytest.mark.parametrize("kind", kit.KINDS)
def test_declined_stays_live_and_can_be_asked_again(cast: Any, kind: str) -> None:
    item = live(cast, kind)
    review_id = ok(request(kind, item, cast.editor))["id"]

    assert "note is required" in refusal(send_back(review_id, cast.admin, cast.org, " "))
    declined = ok(send_back(review_id, cast.admin, cast.org, "still needed"))

    assert (declined["state"], declined["note"]) == ("CHANGES_REQUESTED", "still needed")
    assert kit.is_published(item)
    shown = ok(access(kind, item.pk, cast.editor, cast.org))["review"]
    assert shown["note"] == "still needed"
    assert ok(request(kind, item, cast.editor))["state"] == "PENDING"


@pytest.mark.parametrize("kind", kit.KINDS)
def test_a_declined_request_says_nothing_about_a_draft(cast: Any, kind: str) -> None:
    item = live(cast, kind)
    review_id = ok(request(kind, item, cast.editor))["id"]
    ok(send_back(review_id, cast.admin, cast.org, "no"))

    assert kit.went_through(kit.act(kind, "unpublish", item, cast.admin))

    assert ok(access(kind, item.pk, cast.editor, cast.org))["review"] is None
    assert ok(reviews(cast.admin, cast.org)) == []


@pytest.mark.parametrize("kind", kit.KINDS)
def test_withdrawing_keeps_it_live(cast: Any, kind: str) -> None:
    item = live(cast, kind)
    ok(request(kind, item, cast.editor))

    assert ok(withdraw(kind, item, cast.editor))["state"] == "WITHDRAWN"
    assert kit.is_published(item)


@pytest.mark.parametrize("kind", kit.KINDS)
def test_a_direct_unpublish_approves_the_request(cast: Any, kind: str) -> None:
    item = live(cast, kind)
    review_id = ok(request(kind, item, cast.editor))["id"]

    assert kit.went_through(kit.act(kind, "unpublish", item, cast.admin))

    assert state_of(review_id) == "APPROVED"
    assert PublishReview.objects.get(pk=review_id).reviewed_by == cast.admin


@pytest.mark.parametrize("kind", kit.KINDS)
def test_publishing_again_leaves_the_request_waiting(cast: Any, kind: str) -> None:
    item = live(cast, kind)
    review_id = ok(request(kind, item, cast.editor))["id"]

    kit.act(kind, "publish", item, cast.admin)

    assert state_of(review_id) == "PENDING"


@pytest.mark.parametrize("who", ["viewer", "stranger", "other_admin", "anonymous"])
@pytest.mark.parametrize("kind", kit.KINDS)
def test_asking_needs_edit_rights(cast: Any, kind: str, who: str) -> None:
    item = live(cast, kind)

    assert denied(who, request(kind, item, getattr(cast, who, None), org=cast.org))
    assert not PublishReview.objects.exists()


@pytest.mark.parametrize("kind", kit.KINDS)
def test_refused_requests(cast: Any, kind: str) -> None:
    draft = kit.make(kind, cast.editor, cast.org)
    item = live(cast, kind)
    own = kit.make(kind, cast.editor, None, live=True) if "chart" not in kind else None

    assert "not published" in refusal(request(kind, draft, cast.editor))
    assert "reason is required" in refusal(request(kind, item, cast.editor, "  "))
    if own:
        assert "unpublish it directly" in refusal(request(kind, own, cast.editor, org=cast.org))
    ok(request(kind, item, cast.editor))
    assert "already waiting" in refusal(request(kind, item, cast.editor))
    assert "already published" in refusal(submit(kind, item, cast.editor))


def test_approval_unpublishes_a_model_as_the_button_does(cast: Any) -> None:
    model = live(cast, "ai_model")
    review_id = ok(request("ai_model", model, cast.editor))["id"]

    ok(approve(review_id, cast.admin, cast.org))

    model.refresh_from_db()
    assert (model.status, model.is_public, model.is_active) == ("REGISTERED", False, False)


def test_only_publishers_decide_a_request(cast: Any) -> None:
    item = live(cast, "event")
    review_id = ok(request("event", item, cast.editor))["id"]

    assert denied("org_manager", approve(review_id, cast.org_manager, cast.org))
    assert denied("org_manager", send_back(review_id, cast.org_manager, cast.org, "no"))


def test_the_list_says_what_is_asked(cast: Any) -> None:
    ok(submit("event", kit.make("event", cast.editor, cast.org), cast.editor))
    ok(request("dataset", live(cast, "dataset"), cast.editor))

    listed = ok(
        run_graphql("query { publishReviews { action requestNote } }", cast.admin, cast.org)
    )

    assert listed == [
        {"action": "UNPUBLISH", "requestNote": "outdated"},
        {"action": "PUBLISH", "requestNote": ""},
    ]
    assert len(ok(reviews(cast.admin, cast.org, "PENDING"))) == 2


def test_a_request_to_unpublish_a_chart_does_not_hold_its_data(cast: Any) -> None:
    chart = live(cast, "chart")  # on a draft dataset
    ok(request("chart", chart, cast.editor))

    result = kit.call(
        f'deleteDataset(datasetId: "{chart.resource.dataset_id}")', cast.editor, cast.org
    )

    assert kit.went_through(result), (result.errors, result.data)


@pytest.mark.parametrize("verb", ["published", "unpublished"])
def test_approval_records_what_happened(cast: Any, verb: str, monkeypatch: Any) -> None:
    recorded: list = []
    monkeypatch.setattr(
        "api.schema.publish_review_schema.record_activity",
        lambda **kwargs: recorded.append(kwargs["verb"]),
    )
    if verb == "published":
        item = kit.make("event", cast.editor, cast.org)
        review_id = ok(submit("event", item, cast.editor))["id"]
    else:
        review_id = ok(request("event", live(cast, "event"), cast.editor))["id"]

    ok(approve(review_id, cast.admin, cast.org))

    assert recorded == [verb]
