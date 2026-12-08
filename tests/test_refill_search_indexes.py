"""Deploys refill only the search indexes whose content definition changed.

Root cause: every deploy refilled every index (``search_index --populate``)
although signals already keep search current on every write. That cost time on
each deploy and wrote back records deleted or unpublished while it ran
(DataSpaceBackend#371).

Fix: each search document carries ``search_version``; each index stores the
version it was filled with in its mapping ``_meta``. ``refill_search_indexes``
refills an index only when the two differ, the index has none, or the document
asks to be refilled on every deploy (events, for Luma cover images). The version
is stored only after a successful refill, and any failure fails the deploy.
The cleanup (``prune_search_index``) runs right after, for refilled indexes
only: the write-back race exists only while an index is being refilled.
"""

import subprocess
from datetime import timedelta
from io import StringIO
from typing import Any, Dict, List, Optional
from unittest import mock

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone
from django_elasticsearch_dsl.registries import registry

from api.management.commands import refill_search_indexes as refill
from api.models import Collaborative
from api.utils.enums import CollaborativeStatus
from authorization.models import User
from search.documents import CollaborativeDocument, UserPublisherDocument
from search.documents.aimodel_document import AIModelDocument
from search.documents.event_document import EventDocument


class FakeIndices:
    """Indexes with an optional stored version each; records version writes."""

    def __init__(self, stored: Dict[str, Optional[int]]) -> None:
        self.stored = stored
        self.stamped: Dict[str, int] = {}

    def exists(self, index: str) -> bool:
        return index in self.stored

    def get_mapping(self, index: str) -> Dict[str, Any]:
        version = self.stored[index]
        mappings: Dict[str, Any] = {"properties": {}}
        if version is not None:
            mappings["_meta"] = {"search_version": version}
        return {index: {"mappings": mappings}}

    def put_mapping(self, index: str, meta: Dict[str, Any]) -> None:
        self.stamped[index] = meta["search_version"]


def current() -> Dict[str, Optional[int]]:
    """Every registered index, stamped with its document's current version."""
    return {doc._index._name: doc.search_version for doc in registry.get_documents()}


def run(
    stored: Dict[str, Optional[int]],
    *args: str,
    fail: str = "",
    fail_cleanup: bool = False,
    catch_up: Any = None,
):
    indices = FakeIndices(stored)
    es = mock.MagicMock(indices=indices)
    refilled: List[str] = []
    created: List[str] = []

    def update(self: Any, thing: Any, **kwargs: Any) -> None:
        if self._index._name == fail:
            raise RuntimeError("bulk failed")
        refilled.append(self._index._name)

    def create(self: Any, using: Any = None, **kwargs: Any) -> None:
        created.append(self._name)

    cleaned: List[List[str]] = []
    real_call_command = call_command

    def call(name: str, *args: str, **kwargs: Any) -> None:
        if name == "prune_search_index":
            cleaned.append(sorted(arg.split("=", 1)[1] for arg in args))
            if fail_cleanup:
                raise RuntimeError("cleanup broke")
            return
        real_call_command(name, *args, **kwargs)

    out, err = StringIO(), StringIO()
    error: Optional[CommandError] = None
    with (
        mock.patch("api.management.commands.refill_search_indexes.call_command", call),
        mock.patch.object(refill, "catch_up", catch_up or mock.Mock(return_value=0)),
        mock.patch("django_elasticsearch_dsl.documents.DocType._get_connection", return_value=es),
        mock.patch("django_elasticsearch_dsl.documents.DocType.update", update),
        mock.patch(
            "django_elasticsearch_dsl.documents.DocType.get_indexing_queryset", return_value=[]
        ),
        mock.patch("elasticsearch_dsl.Index.create", create),
    ):
        try:
            call_command("refill_search_indexes", *args, stdout=out, stderr=err)
        except CommandError as exc:
            error = exc
    return {
        "out": out.getvalue() + err.getvalue(),
        "refilled": refilled,
        "created": created,
        "stamped": indices.stamped,
        "cleaned": cleaned,
        "error": error,
    }


def test_every_document_has_a_version():
    for document in registry.get_documents():
        assert isinstance(document.search_version, int), document


def test_matching_versions_refill_only_the_every_deploy_index():
    result = run(current())

    assert result["refilled"] == ["event"]
    assert result["stamped"] == {"event": EventDocument.search_version}
    assert result["cleaned"] == [["event"]]
    assert "aimodel: up to date" in result["out"]
    assert result["error"] is None


def test_changed_version_refills_that_index_then_stores_it():
    stored = current()
    stored["aimodel"] = AIModelDocument.search_version - 1

    result = run(stored)

    assert sorted(result["refilled"]) == ["aimodel", "event"]
    assert result["stamped"]["aimodel"] == AIModelDocument.search_version
    assert result["cleaned"] == [["aimodel", "event"]]


def test_stored_version_newer_than_code_refills_after_a_rollback():
    stored = current()
    stored["aimodel"] = AIModelDocument.search_version + 1

    result = run(stored)

    assert "aimodel" in result["refilled"]
    assert result["stamped"]["aimodel"] == AIModelDocument.search_version


def test_index_without_a_version_is_refilled():
    # First deploy with this command, or an index a migration dropped and the
    # deploy recreated: nothing stored, so it is filled once and stamped.
    stored = current()
    stored["aimodel"] = None

    result = run(stored)

    assert "aimodel" in result["refilled"]
    assert result["stamped"]["aimodel"] == AIModelDocument.search_version


def test_missing_index_is_created_with_its_mapping_then_filled():
    stored = current()
    del stored["aimodel"]

    result = run(stored)

    assert result["created"] == ["aimodel"]
    assert "aimodel" in result["refilled"]


def test_failed_refill_stores_no_version_and_fails_after_the_rest():
    stored = current()
    stored["aimodel"] = None
    stored["dataset"] = None

    result = run(stored, fail="aimodel")

    assert "aimodel" not in result["stamped"]
    assert "dataset" in result["refilled"]
    assert "aimodel: refill failed, see log" in result["out"]
    assert "bulk failed" not in result["out"]
    assert "aimodel" in str(result["error"])
    # A failed refill may have written part of the index: cleaned too.
    assert result["cleaned"] == [["aimodel", "dataset", "event"]]


def test_no_refill_means_no_cleanup():
    with mock.patch.object(EventDocument, "refill_every_deploy", False):
        result = run(current())

    assert result["refilled"] == [] and result["cleaned"] == []


def test_cleanup_failure_does_not_fail_the_deploy():
    result = run(current(), fail_cleanup=True)

    assert result["error"] is None
    assert "search cleanup failed, see log" in result["out"]


def test_dry_run_changes_nothing():
    stored = current()
    stored["aimodel"] = None

    result = run(stored, "--dry-run")

    assert result["refilled"] == [] and result["stamped"] == {} and result["created"] == []
    assert result["cleaned"] == []
    assert "aimodel: would refill" in result["out"]


def test_deploy_refills_by_version_after_creating_indexes():
    with open("scripts/ci-deploy.sh") as script:
        lines = [line.strip() for line in script if not line.strip().startswith("#")]

    create = next(i for i, line in enumerate(lines) if "search_index --create" in line)
    refill = lines.index("$RELEASE refill_search_indexes")
    assert create < refill
    assert not any("--populate" in line for line in lines)
    # The cleanup runs inside the refill, for refilled indexes only.
    assert not any("prune_search_index" in line for line in lines)


@pytest.mark.parametrize(
    "changed, bumped, ok",
    [
        ([], [], True),
        (["search/documents/aimodel_document.py"], [], False),
        (["search/documents/aimodel_document.py"], ["search/documents/aimodel_document.py"], True),
        (["search/documents/analysers.py"], ["search/documents/aimodel_document.py"], False),
        (["api/views/search_dataset.py"], [], True),
    ],
)
def test_pr_check_requires_a_version_bump(tmp_path, changed, bumped, ok):
    """scripts/check-search-versions.sh against a throwaway git repository."""
    script = open("scripts/check-search-versions.sh").read()
    repo = tmp_path / "repo"
    docs = repo / "search" / "documents"
    docs.mkdir(parents=True)
    (repo / "api" / "views").mkdir(parents=True)
    names = ["aimodel_document.py", "dataset_document.py"]
    for name in names:
        (docs / name).write_text("class D:\n    search_version = 1\n    x = 1\n")
    (docs / "analysers.py").write_text("A = 1\n")
    (repo / "api" / "views" / "search_dataset.py").write_text("V = 1\n")

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)

    git("init", "-q", "-b", "base")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "base", "--allow-empty")
    git("add", ".")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "files")
    git("checkout", "-qb", "change")
    for path in changed:
        with open(repo / path, "a") as handle:
            handle.write("y = 2\n")
    for path in bumped:
        text = (repo / path).read_text().replace("search_version = 1", "search_version = 2")
        (repo / path).write_text(text)
    git("add", ".")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "change", "--allow-empty")

    result = subprocess.run(
        ["bash", "-c", script, "check", "base"], cwd=repo, capture_output=True, text=True
    )
    assert (result.returncode == 0) == ok, result.stdout + result.stderr


# --- edits saved while a refill runs ---------------------------------------


def make_collaborative(title: str) -> Collaborative:
    user = User.objects.create(username=title, keycloak_id=title)
    return Collaborative.objects.create(
        title=title, user=user, status=CollaborativeStatus.PUBLISHED
    )


def test_edit_during_refill_is_written_again_with_current_values(db):
    refill_started = timezone.now()
    make_collaborative("edited during refill")
    old = make_collaborative("untouched")
    Collaborative.objects.filter(pk=old.pk).update(modified=refill_started - timedelta(hours=1))

    with mock.patch.object(CollaborativeDocument, "update", autospec=True) as update:
        rounds = refill.catch_up(CollaborativeDocument, refill_started)

    assert rounds == 1
    assert [[obj.title for obj in c.args[1]] for c in update.call_args_list] == [
        ["edited during refill"]
    ]


def test_catch_up_repeats_while_edits_keep_arriving(db):
    refill_started = timezone.now()
    first = make_collaborative("first")
    later = make_collaborative("later")
    Collaborative.objects.filter(pk=later.pk).update(modified=refill_started - timedelta(hours=1))
    rounds_seen: List[List[str]] = []

    def update(self: Any, objects: Any, **kwargs: Any) -> None:
        titles = sorted(obj.title for obj in objects)
        rounds_seen.append(titles)
        if len(rounds_seen) == 1:  # "later" is edited while round 1 writes
            Collaborative.objects.filter(pk=later.pk).update(
                modified=timezone.now() + timedelta(seconds=1)
            )

    with mock.patch.object(CollaborativeDocument, "update", update):
        rounds = refill.catch_up(CollaborativeDocument, refill_started)

    assert rounds_seen[0] == ["first"]
    assert "later" in rounds_seen[1]
    assert rounds == len(rounds_seen) <= refill.CATCH_UP_ROUNDS
    assert first.pk


def test_catch_up_stops_after_a_fixed_number_of_rounds(db):
    make_collaborative("busy")

    def update(self: Any, objects: Any, **kwargs: Any) -> None:
        list(objects)
        Collaborative.objects.update(modified=timezone.now() + timedelta(seconds=5))

    with mock.patch.object(CollaborativeDocument, "update", update):
        rounds = refill.catch_up(CollaborativeDocument, timezone.now())

    assert rounds == refill.CATCH_UP_ROUNDS


def test_documents_without_a_timestamp_skip_catch_up(db):
    assert refill.changed_field(UserPublisherDocument.django.model) is None
    with mock.patch.object(UserPublisherDocument, "update") as update:
        assert refill.catch_up(UserPublisherDocument, timezone.now()) == 0
    update.assert_not_called()


def test_refill_catches_up_each_refilled_index():
    stored = current()
    stored["aimodel"] = None

    catch = mock.Mock(return_value=0)
    run(stored, catch_up=catch)

    caught = sorted(call.args[0]._index._name for call in catch.call_args_list)
    assert caught == ["aimodel", "event"]
