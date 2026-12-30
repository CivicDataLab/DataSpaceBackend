"""Remove an asset's stored objects when its row is deleted.

Django never deletes files on its own. An asset can hold two objects: the
unchecked upload in private storage (while PENDING) and the checked image in
public storage (once READY); both go. They go after the transaction commits,
so a rolled-back delete never leaves a row pointing at a missing file.
"""

from typing import Any

import structlog
from django.db import transaction
from django.db.models.signals import post_delete
from django.dispatch import receiver

from api.models import Asset
from api.utils.storage import private_storage, public_storage

logger = structlog.getLogger(__name__)


@receiver(post_delete, sender=Asset)
def remove_asset_files(sender: Any, instance: Asset, **kwargs: Any) -> None:
    """Delete a removed asset's pending upload and its public file from storage."""
    asset_id = str(instance.id)
    pending_key = instance.upload_key
    public_name = instance.file.name if instance.file else ""

    def remove() -> None:
        try:
            if pending_key:
                private_storage().delete(pending_key)
            if public_name:
                public_storage().delete(public_name)
        except Exception as error:
            # The row is gone either way; log the key so the object can be removed by hand.
            logger.error(
                "asset_file_removal_failed",
                asset_id=asset_id,
                public_name=public_name,
                error=str(error),
            )
            return
        logger.info("asset files removed", asset_id=asset_id)

    transaction.on_commit(remove)
