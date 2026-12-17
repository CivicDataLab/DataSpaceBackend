import uuid
from typing import TYPE_CHECKING

from django.db import models

from api.utils.enums import AssetStatus, AssetUsage
from api.utils.file_paths import _asset_directory_path
from api.utils.storage import public_storage

if TYPE_CHECKING:
    from api.models.Organization import Organization
    from authorization.models import User


class Asset(models.Model):
    """An image the frontend uploads on its own and embeds by URL.

    The browser uploads straight to S3 with a presigned POST, to ``upload_key``
    in private storage, so unchecked bytes are never world-readable. Confirming
    checks the bytes and moves them to ``file`` in public storage (status
    READY). Deleting the row removes both objects (api/signals/asset_signals.py).
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    status = models.CharField(
        max_length=20, choices=AssetStatus.choices, default=AssetStatus.PENDING
    )
    # Both only shape the public file name: the place, and the item's URL slug or title, as
    # the uploader sent them. Not a link to the item.
    used_in = models.CharField(max_length=30, choices=AssetUsage.choices)
    name = models.CharField(max_length=100, blank=True)
    # Key in private storage the browser uploads to; cleared once confirmed.
    upload_key = models.CharField(max_length=300, blank=True)
    file = models.FileField(
        upload_to=_asset_directory_path, storage=public_storage, max_length=300, blank=True
    )
    content_type = models.CharField(max_length=100, blank=True)
    size = models.PositiveBigIntegerField(null=True, blank=True)

    uploaded_by = models.ForeignKey(
        "authorization.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assets",
    )
    organization = models.ForeignKey(
        "api.Organization",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assets",
    )

    created = models.DateTimeField(auto_now_add=True)
    modified = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"Asset {self.id} ({self.status})"

    class Meta:
        verbose_name = "Asset"
        verbose_name_plural = "Assets"
        indexes = [models.Index(fields=["status", "created"])]
