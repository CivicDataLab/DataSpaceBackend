"""The search cache must be invalidated after the index write, with a key that never expires."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from api.signals import (
    collaborative_signals,
    dataset_signals,
    publication_signals,
    usecase_signals,
)
from api.utils import search_cache
from api.utils.enums import (
    CollaborativeStatus,
    DatasetStatus,
    PublicationStatus,
    UseCaseStatus,
)


def test_version_key_never_expires() -> None:
    with patch.object(search_cache, "cache") as cache:
        cache.get.return_value = 4
        search_cache.invalidate_search_cache()
    cache.set.assert_called_once_with(search_cache.SEARCH_CACHE_VERSION_KEY, 5, timeout=None)


CASES = [
    (dataset_signals, "handle_dataset_publication", "Dataset", "DatasetDocument", DatasetStatus),
    (usecase_signals, "handle_usecase_publication", "UseCase", "UseCaseDocument", UseCaseStatus),
    (
        collaborative_signals,
        "handle_collaborative_publication",
        "Collaborative",
        "CollaborativeDocument",
        CollaborativeStatus,
    ),
    (
        publication_signals,
        "handle_publication_visibility",
        "Publication",
        "PublicationDocument",
        PublicationStatus,
    ),
]


@pytest.mark.parametrize("module,handler,model,document,status", CASES)
@pytest.mark.parametrize("publishing", [True, False])
def test_invalidates_only_after_the_refreshed_index_write(
    module, handler, model, document, status, publishing
) -> None:
    """A search between the bump and the index write would re-cache stale results."""
    calls = []
    before, after = (
        (status.DRAFT, status.PUBLISHED) if publishing else (status.PUBLISHED, status.DRAFT)
    )
    instance = SimpleNamespace(pk=1, id=1, title="t", status=after)

    doc = MagicMock()
    doc.update.side_effect = lambda *a, **kw: calls.append(("index", kw.get("refresh")))
    doc.delete.side_effect = lambda *a, **kw: calls.append(("index", kw.get("refresh")))
    document_class = MagicMock(return_value=doc)
    document_class.get.return_value = doc

    model_class = MagicMock()
    model_class.objects.get.return_value = SimpleNamespace(status=before)

    with patch.object(module, model, model_class), patch.object(
        module, document, document_class
    ), patch.object(
        module, "invalidate_search_cache", side_effect=lambda: calls.append(("invalidate", None))
    ):
        getattr(module, handler)(sender=None, instance=instance)

    assert calls == [("index", True), ("invalidate", None)]


def test_publication_update_invalidates_cache() -> None:
    """Editing an already-published publication must invalidate too, not just publish/unpublish."""
    calls = []
    instance = SimpleNamespace(pk=1, id=1, title="new title", status=PublicationStatus.PUBLISHED)

    doc = MagicMock()
    doc.update.side_effect = lambda *a, **kw: calls.append(("index", kw.get("refresh")))
    document_class = MagicMock(return_value=doc)
    document_class.get.return_value = doc

    model_class = MagicMock()
    model_class.objects.get.return_value = SimpleNamespace(status=PublicationStatus.PUBLISHED)

    with patch.object(publication_signals, "Publication", model_class), patch.object(
        publication_signals, "PublicationDocument", document_class
    ), patch.object(
        publication_signals,
        "invalidate_search_cache",
        side_effect=lambda: calls.append(("invalidate", None)),
    ):
        publication_signals.handle_publication_visibility(sender=None, instance=instance)

    assert calls == [("index", True), ("invalidate", None)]


CASES_REMAINS_PUBLISHED = [
    (usecase_signals, "handle_usecase_publication", "UseCase", "UseCaseDocument", UseCaseStatus),
    (
        collaborative_signals,
        "handle_collaborative_publication",
        "Collaborative",
        "CollaborativeDocument",
        CollaborativeStatus,
    ),
]


@pytest.mark.parametrize("module,handler,model,document,status", CASES_REMAINS_PUBLISHED)
def test_update_while_published_invalidates_cache(module, handler, model, document, status) -> None:
    """Editing an already-published usecase/collaborative must invalidate too, not just publish/unpublish."""
    calls = []
    instance = SimpleNamespace(pk=1, id=1, title="t", status=status.PUBLISHED)

    doc = MagicMock()
    doc.update.side_effect = lambda *a, **kw: calls.append(("index", kw.get("refresh")))
    document_class = MagicMock(return_value=doc)
    document_class.get.return_value = doc

    model_class = MagicMock()
    model_class.objects.get.return_value = SimpleNamespace(status=status.PUBLISHED)

    with patch.object(module, model, model_class), patch.object(
        module, document, document_class
    ), patch.object(
        module, "invalidate_search_cache", side_effect=lambda: calls.append(("invalidate", None))
    ):
        getattr(module, handler)(sender=None, instance=instance)

    assert calls == [("index", True), ("invalidate", None)]


def test_publication_invalidates_cache_even_when_index_write_fails() -> None:
    """A stale cached page must not outlive a failed write, so the bump still runs."""
    calls = []
    instance = SimpleNamespace(pk=1, id=1, title="t", status=PublicationStatus.PUBLISHED)

    document_class = MagicMock()
    document_class.get.side_effect = Exception("elasticsearch is down")

    model_class = MagicMock()
    model_class.objects.get.return_value = SimpleNamespace(status=PublicationStatus.DRAFT)

    with patch.object(publication_signals, "Publication", model_class), patch.object(
        publication_signals, "PublicationDocument", document_class
    ), patch.object(
        publication_signals,
        "invalidate_search_cache",
        side_effect=lambda: calls.append("invalidate"),
    ):
        publication_signals.handle_publication_visibility(sender=None, instance=instance)

    assert calls == ["invalidate"]


def test_publication_hard_delete_invalidates_cache() -> None:
    """Deleting a published publication's row must drop and invalidate, like events do."""
    calls = []
    instance = SimpleNamespace(id=1)

    doc = MagicMock()
    doc.delete.side_effect = lambda *a, **kw: calls.append(("index", kw.get("refresh")))
    document_class = MagicMock()
    document_class.get.return_value = doc

    with patch.object(publication_signals, "PublicationDocument", document_class), patch.object(
        publication_signals,
        "invalidate_search_cache",
        side_effect=lambda: calls.append(("invalidate", None)),
    ):
        publication_signals.remove_publication_document(sender=None, instance=instance)

    assert calls == [("index", True), ("invalidate", None)]


def test_publication_hard_delete_without_document_does_not_invalidate() -> None:
    """Nothing changed in the index, so nothing needs invalidating."""
    calls = []
    instance = SimpleNamespace(id=1)

    document_class = MagicMock()
    document_class.get.return_value = None

    with patch.object(publication_signals, "PublicationDocument", document_class), patch.object(
        publication_signals,
        "invalidate_search_cache",
        side_effect=lambda: calls.append("invalidate"),
    ):
        publication_signals.remove_publication_document(sender=None, instance=instance)

    assert calls == []


@pytest.mark.parametrize("module,handler,model,document,status", CASES_REMAINS_PUBLISHED)
def test_staying_draft_does_not_invalidate_cache(module, handler, model, document, status) -> None:
    """Nothing searchable changed, so nothing needs invalidating."""
    calls = []
    instance = SimpleNamespace(pk=1, id=1, title="t", status=status.DRAFT)

    document_class = MagicMock()
    model_class = MagicMock()
    model_class.objects.get.return_value = SimpleNamespace(status=status.DRAFT)

    with patch.object(module, model, model_class), patch.object(
        module, document, document_class
    ), patch.object(
        module, "invalidate_search_cache", side_effect=lambda: calls.append("invalidate")
    ):
        getattr(module, handler)(sender=None, instance=instance)

    assert calls == []
