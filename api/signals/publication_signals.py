"""
publication_signals
────────────────────
Keep search honest: publishing a resource adds it to the index, unpublishing,
editing or deleting it keeps the index current, and every one of those changes
bumps the search cache so listings never serve a stale page. A content block's
stored file is removed by api/signals/media_signals.py.
"""

from typing import Any

import structlog
from django.db.models.signals import post_delete, pre_save
from django.dispatch import receiver

from api.models import Publication
from api.utils.enums import PublicationStatus
from api.utils.search_cache import invalidate_search_cache
from search.documents import PublicationDocument

logger = structlog.getLogger(__name__)


def _should_be_indexed(instance: Publication) -> bool:
    """A resource belongs in search only while it is PUBLISHED."""
    return instance.status == PublicationStatus.PUBLISHED.value


@receiver(pre_save, sender=Publication)
def handle_publication_visibility(sender: Any, instance: Publication, **kwargs: Any) -> None:
    """Add / refresh / drop the search document as a resource is published or not.

    New rows are handled by the django-elasticsearch-dsl signal processor. ES
    errors are logged and swallowed — indexing is best-effort and a rebuild
    reconciles it.
    """
    if not instance.pk:
        return

    try:
        original = Publication.objects.get(pk=instance.pk)
    except Publication.DoesNotExist:
        return

    was_indexable = _should_be_indexed(original)
    is_indexable = _should_be_indexed(instance)

    if was_indexable and is_indexable:
        action = "update"
    elif was_indexable and not is_indexable:
        action = "delete"
    elif not was_indexable and is_indexable:
        action = "add"
    else:
        return

    try:
        document = PublicationDocument.get(id=instance.id, ignore=404)
        if action == "delete":
            if document:
                document.delete(refresh=True)
                logger.info("resource removed from search index", publication_id=str(instance.id))
        else:
            if document:
                document.update(instance, refresh=True)
            else:
                PublicationDocument().update(instance, refresh=True)
            logger.info(
                "resource synced to search index",
                publication_id=str(instance.id),
                action=action,
            )
    except Exception as exc:  # pragma: no cover - logging only
        logger.error(
            "failed to sync resource search document",
            publication_id=str(instance.id),
            action=action,
            error=str(exc),
        )

    # After the index write, never before it: see invalidate_search_cache.
    # Every transition — not just add/delete — changes what search should
    # show (an edit to a published publication changes its title/description
    # in the index), so every transition bumps the cache. This runs even if
    # the write above failed, so a stale cached page is never served longer
    # than the write itself would already risk.
    try:
        invalidate_search_cache()
        logger.info("invalidated search cache for publication", publication_id=str(instance.id))
    except Exception as exc:  # pragma: no cover - logging only
        logger.error(
            "failed to invalidate search cache",
            publication_id=str(instance.id),
            error=str(exc),
        )


@receiver(post_delete, sender=Publication)
def remove_publication_document(sender: Any, instance: Publication, **kwargs: Any) -> None:
    """Drop the search document when a resource is deleted."""
    try:
        document = PublicationDocument.get(id=instance.id, ignore=404)
        if document:
            document.delete(refresh=True)
            logger.info(
                "deleted resource removed from search index",
                publication_id=str(instance.id),
            )
            invalidate_search_cache()
    except Exception as exc:  # pragma: no cover - logging only
        logger.error(
            "failed to delete resource search document",
            publication_id=str(instance.id),
            error=str(exc),
        )
