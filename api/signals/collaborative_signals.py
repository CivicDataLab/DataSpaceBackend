from typing import Any

import structlog
from django.db.models.signals import pre_save
from django.dispatch import receiver

from api.models.Collaborative import Collaborative
from api.utils.enums import CollaborativeStatus
from api.utils.search_cache import invalidate_search_cache
from search.documents import CollaborativeDocument

logger = structlog.get_logger(__name__)


@receiver(pre_save, sender=Collaborative)
def handle_collaborative_publication(sender: Any, instance: Collaborative, **kwargs: Any) -> None:
    """Sync Elasticsearch index when collaborative publication state changes."""

    try:
        if not instance.pk:
            return

        original = Collaborative.objects.get(pk=instance.pk)

        status_changing_to_published = (
            original.status != CollaborativeStatus.PUBLISHED
            and instance.status == CollaborativeStatus.PUBLISHED
        )
        status_changing_from_published = (
            original.status == CollaborativeStatus.PUBLISHED
            and instance.status != CollaborativeStatus.PUBLISHED
        )
        remains_published = (
            original.status == CollaborativeStatus.PUBLISHED
            and instance.status == CollaborativeStatus.PUBLISHED
        )

        if status_changing_from_published:
            document = CollaborativeDocument.get(id=instance.id, ignore=404)
            if document:
                document.delete(refresh=True)
                logger.info(
                    "Removed collaborative from Elasticsearch index",
                    collaborative_id=instance.id,
                )
        elif status_changing_to_published or remains_published:
            document = CollaborativeDocument.get(id=instance.id, ignore=404)
            if document:
                document.update(instance, refresh=True)
            else:
                CollaborativeDocument().update(instance, refresh=True)
            logger.info(
                "Synced collaborative to Elasticsearch index",
                collaborative_id=instance.id,
            )

        # After the index write, never before it: see invalidate_search_cache.
        # remains_published also changes what search should show (an edit to
        # a published collaborative changes its title/description in the
        # index), so it must invalidate too, not just the publish/unpublish
        # transitions.
        if status_changing_to_published or status_changing_from_published or remains_published:
            invalidate_search_cache()
            logger.info("Invalidated search cache for collaborative", collaborative_id=instance.id)

    except Exception as exc:  # pragma: no cover - logging only
        logger.error(
            "Error in collaborative publication signal handler",
            collaborative_id=getattr(instance, "id", None),
            error=str(exc),
        )
        # Avoid raising to prevent save failures
