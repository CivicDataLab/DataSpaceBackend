"""prune_search_index removes search entries that no longer belong (DataSpaceBackend#371).

Root cause: the deploy refills every index while the old server still answers
requests. The refill reads published records, then writes them seconds later, so
a collaborative unpublished and deleted in between was written back as PUBLISHED.
Nothing removed it afterwards (the refill only adds and overwrites), and dev
search kept deleted collaboratives 5833 and 11097.

Fix: after the refill, every index's ids are checked against the database with
the refill's own rule (``get_queryset`` + ``should_index_object``); entries for
missing or unpublished records are deleted, nothing else is touched.
"""

import uuid
from io import StringIO
from unittest import mock

import pytest
from django.core.management import call_command

from api.management.commands import prune_search_index as prune
from api.models import AIModel, Collaborative, Dataset, Organization, UseCase
from api.utils.enums import CollaborativeStatus, DatasetStatus, UseCaseStatus
from authorization.models import User
from search.documents import (
    AIModelDocument,
    CollaborativeDocument,
    DatasetDocument,
    OrganizationPublisherDocument,
)


@pytest.fixture
def user(db):
    return User.objects.create(username="author", keycloak_id="author")


def collaborative(user, status):
    return Collaborative.objects.create(title=f"c {uuid.uuid4().hex[:6]}", user=user, status=status)


def test_deleted_collaborative_written_back_is_stale(user):
    kept = collaborative(user, CollaborativeStatus.PUBLISHED)
    gone = collaborative(user, CollaborativeStatus.PUBLISHED)
    gone_id = str(gone.pk)
    gone.delete()  # the refill then wrote its old copy back

    assert prune.stale_ids(CollaborativeDocument, [str(kept.pk), gone_id]) == [gone_id]


def test_unpublished_records_are_stale(user):
    draft = collaborative(user, CollaborativeStatus.DRAFT)
    dataset = Dataset.objects.create(title="d", user=user, status=DatasetStatus.DRAFT)

    assert prune.stale_ids(CollaborativeDocument, [str(draft.pk)]) == [str(draft.pk)]
    assert prune.stale_ids(DatasetDocument, [str(dataset.pk)]) == [str(dataset.pk)]


def test_published_records_are_kept(user):
    dataset = Dataset.objects.create(title="d", user=user, status=DatasetStatus.PUBLISHED)
    model = AIModel.objects.create(
        name="m",
        display_name="M",
        model_type="TRANSLATION",
        provider="OPENAI",
        user=user,
        is_public=True,
        is_active=True,
        status="ACTIVE",
    )

    assert prune.stale_ids(DatasetDocument, [str(dataset.pk)]) == []
    assert prune.stale_ids(AIModelDocument, [str(model.pk)]) == []


def test_ai_model_that_is_not_public_is_stale(user):
    model = AIModel.objects.create(
        name="m", display_name="M", model_type="TRANSLATION", provider="OPENAI", user=user
    )

    assert prune.stale_ids(AIModelDocument, [str(model.pk)]) == [str(model.pk)]


def test_publisher_follows_its_published_content_rule(user):
    active = Organization.objects.create(name="Active", description="o", slug="active")
    idle = Organization.objects.create(name="Idle", description="o", slug="idle")
    UseCase.objects.create(
        title="u",
        summary="<p>s</p>",
        user=user,
        organization=active,
        status=UseCaseStatus.PUBLISHED,
    )

    stale = prune.stale_ids(OrganizationPublisherDocument, [str(active.pk), str(idle.pk)])

    assert stale == [str(idle.pk)]


def test_malformed_id_is_stale(user):
    assert prune.stale_ids(CollaborativeDocument, ["not-a-number"]) == ["not-a-number"]
    assert prune.stale_ids(DatasetDocument, ["123"]) == ["123"]


# --- the command, with Elasticsearch replaced ------------------------------


def run(index_ids, *args, missing=(), errors=()):
    """Run the command; ``index_ids`` maps index name -> ids it holds.

    Every entry is listed at version (7, 1); ``errors`` are the bulk errors.
    Returns the output, the bulk mock and the delete actions sent.
    """
    es = mock.MagicMock()
    es.indices.exists.side_effect = lambda index: index not in missing
    sent = []

    def record(es, actions, **kwargs):
        sent.extend(actions)
        return len(sent), list(errors)

    bulk = mock.MagicMock(side_effect=record)
    out = StringIO()
    with (
        mock.patch("django_elasticsearch_dsl.documents.DocType._get_connection", return_value=es),
        mock.patch.object(
            prune,
            "indexed_ids",
            side_effect=lambda es, i: {entry: (7, 1) for entry in index_ids.get(i, [])},
        ),
        mock.patch.object(prune, "bulk", bulk),
    ):
        call_command("prune_search_index", *args, stdout=out)
    return out.getvalue(), bulk, sent


def test_command_deletes_only_stale_entries_as_listed(user):
    kept = collaborative(user, CollaborativeStatus.PUBLISHED)

    out, _, sent = run({"collaborative": [str(kept.pk), "11097"]})

    assert sent == [
        {
            "_op_type": "delete",
            "_index": "collaborative",
            "_id": "11097",
            "if_seq_no": 7,
            "if_primary_term": 1,
        }
    ]
    assert "collaborative: removed ['11097']" in out


def test_entry_rewritten_since_listing_is_kept(user):
    conflict = {"delete": {"_id": "11097", "status": 409}}
    gone = {"delete": {"_id": "5833", "status": 404}}

    out, _, _ = run({"collaborative": ["11097", "5833"]}, errors=[conflict, gone])

    assert "collaborative: removed ['5833']" in out


def test_dry_run_deletes_nothing(user):
    out, bulk, _ = run({"collaborative": ["11097"]}, "--dry-run")

    bulk.assert_not_called()
    assert "collaborative: would remove ['11097']" in out


def test_record_published_meanwhile_keeps_its_entry(user):
    draft = collaborative(user, CollaborativeStatus.DRAFT)
    first_check = prune.stale_ids

    def publish_after_first_check(document, ids):
        result = first_check(document, ids)
        Collaborative.objects.filter(pk=draft.pk).update(status=CollaborativeStatus.PUBLISHED)
        return result

    with mock.patch.object(prune, "stale_ids", side_effect=publish_after_first_check):
        out, bulk, _ = run({"collaborative": [str(draft.pk)]})

    bulk.assert_not_called()


def test_mostly_stale_index_is_left_alone(user):
    out, bulk, _ = run({"collaborative": [str(n) for n in range(90000, 90012)]})

    bulk.assert_not_called()
    assert "12 of 12 entries look stale; removed nothing" in out


def test_missing_index_and_errors_do_not_fail(user):
    out, bulk, _ = run({}, missing=("collaborative",))
    assert "collaborative: no index, skipped" in out

    with mock.patch.object(prune, "stale_ids", side_effect=RuntimeError("es down")):
        out, _, _ = run({"dataset": ["x"]})
    assert "dataset: failed, see log" in out


def test_index_option_checks_only_that_index(user):
    gone = collaborative(user, CollaborativeStatus.PUBLISHED)
    gone_id = str(gone.pk)
    gone.delete()

    out, _, sent = run({"collaborative": [gone_id], "aimodel": ["6805"]}, "--index=collaborative")

    assert [action["_id"] for action in sent] == [gone_id]
    assert "aimodel" not in out
