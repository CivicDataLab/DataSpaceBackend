"""Delete asset uploads that were started but never confirmed.

``requestAssetUpload`` creates a PENDING row before the browser uploads
anything. When the user closes the editor or the upload fails, nothing ever
confirms it, and the row (plus any bytes in private storage) would stay
forever. This removes PENDING assets older than ``--hours`` (default 24, well
past the upload URL's 10-minute expiry); the post_delete signal removes their
objects. READY assets are never touched: only the frontend knows whether one
is still embedded somewhere, and it deletes those with ``deleteAssets``.

    python manage.py delete_abandoned_assets
    python manage.py delete_abandoned_assets --hours 6 --dry-run
"""

from datetime import timedelta
from typing import Any

import structlog
from django.core.management.base import BaseCommand, CommandParser
from django.utils import timezone

from api.models import Asset
from api.utils.enums import AssetStatus

logger = structlog.get_logger(__name__)


class Command(BaseCommand):
    help = "Delete PENDING asset uploads older than --hours (default 24)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--hours", type=int, default=24)
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args: Any, **options: Any) -> None:
        hours = max(1, options["hours"])
        cutoff = timezone.now() - timedelta(hours=hours)
        abandoned = Asset.objects.filter(status=AssetStatus.PENDING, created__lt=cutoff)
        count = abandoned.count()

        if options["dry_run"]:
            self.stdout.write(f"{count} abandoned asset upload(s) would be deleted.")
            return

        # Delete one at a time so post_delete removes each one's stored objects.
        for asset in abandoned.iterator():
            asset.delete()
        logger.info("abandoned assets deleted", count=count, older_than_hours=hours)
        self.stdout.write(f"Deleted {count} abandoned asset upload(s).")
