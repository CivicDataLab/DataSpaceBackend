"""
asset_uploads
─────────────
Images the frontend uploads straight to S3 and embeds by URL.

1. ``start_asset_upload`` creates a PENDING asset and a presigned POST for a
   key in *private* storage. The POST policy pins the Content-Type and caps the
   size, so S3 itself rejects anything bigger.
2. The browser POSTs the file to S3; the bytes never pass through the app.
3. ``confirm_asset_upload`` reads the object back, checks that it really is an
   allowed image (libmagic on the bytes, then Pillow parses it) and saves it to
   *public* storage under a name chosen from the detected type. A file that
   fails is deleted with its row. The asset's URL points at the CDN
   (STORAGE_PUBLIC_BASE_URL), which caches it for a day (api/utils/storage.py).

The upload goes to private storage first because a presigned POST can't check
what it receives: until it is confirmed, a renamed HTML or SVG file must not be
reachable on the public bucket.

``delete_assets`` removes assets the frontend no longer uses; the post_delete
signal removes their objects. Abandoned PENDING uploads are removed by
``python manage.py delete_abandoned_assets``.
"""

import io
import uuid
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional

import magic
import structlog
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from PIL import Image, UnidentifiedImageError
from storages.backends.s3 import S3Storage

from api.models import Asset
from api.utils.enums import AssetStatus, AssetUsage
from api.utils.storage import private_storage
from authorization.models import OrganizationMembership

logger = structlog.getLogger(__name__)

# SVG is left out on purpose: it can carry script and is served from the public bucket.
ALLOWED_IMAGE_TYPES: Dict[str, str] = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
}
MAX_ASSET_SIZE_BYTES = 5 * 1024 * 1024
MAX_ASSET_SIZE_LABEL = "5 MB"
UPLOAD_URL_EXPIRES_SECONDS = 600
MAX_ASSETS_PER_DELETE = 100
PENDING_UPLOAD_PREFIX = "asset_uploads"

_SNIFF_BYTES = 2048


@dataclass
class PresignedUpload:
    """Where and how the browser POSTs the file: send every field, then ``file`` last."""

    url: str
    fields: Dict[str, str]
    expires_in: int


def presigned_post(storage: Any, name: str, content_type: str) -> PresignedUpload:
    """A presigned S3 POST for ``name`` in ``storage``, pinned to one type and the size cap."""
    if not isinstance(storage, S3Storage):
        # Tests use InMemoryStorage, which has nothing to sign; they patch this function.
        raise ValidationError("Direct uploads need S3 storage.")
    key = storage._normalize_name(name)
    post = storage.connection.meta.client.generate_presigned_post(
        Bucket=storage.bucket_name,
        Key=key,
        Fields={"Content-Type": content_type},
        Conditions=[
            {"Content-Type": content_type},
            ["content-length-range", 1, MAX_ASSET_SIZE_BYTES],
        ],
        ExpiresIn=UPLOAD_URL_EXPIRES_SECONDS,
    )
    return PresignedUpload(
        # boto3 returns the global S3 host, which may redirect to the bucket's region, and
        # browsers can fail CORS on a redirected POST. The host is not part of the signature.
        url=f"https://{storage.bucket_name}.s3.{storage.region_name}.amazonaws.com/",
        fields=dict(post["fields"]),
        expires_in=UPLOAD_URL_EXPIRES_SECONDS,
    )


def start_asset_upload(
    user: Any,
    organization: Optional[Any],
    content_type: str,
    used_in: AssetUsage,
    name: str = "",
) -> tuple[Asset, PresignedUpload]:
    """Create a PENDING asset and the presigned POST the browser uploads it with."""
    content_type = (content_type or "").strip().lower()
    if content_type not in ALLOWED_IMAGE_TYPES:
        raise ValidationError(
            f"'{content_type or 'empty'}' is not an allowed image type. "
            f"Allowed types: {', '.join(sorted(ALLOWED_IMAGE_TYPES))}."
        )

    asset_id = uuid.uuid4()
    asset = Asset.objects.create(
        id=asset_id,
        uploaded_by=user,
        organization=organization,
        content_type=content_type,
        used_in=used_in.value,
        name=name.strip()[: Asset._meta.get_field("name").max_length],
        upload_key=f"{PENDING_UPLOAD_PREFIX}/{asset_id}",
    )
    return asset, presigned_post(private_storage(), asset.upload_key, content_type)


def confirm_asset_upload(asset: Asset) -> Asset:
    """Check the uploaded bytes and publish them, or delete the asset if they fail.

    The row stays locked throughout: a second confirm would publish the image twice and
    lose track of one copy, and a delete in between would be undone by the save.
    """
    storage = private_storage()
    rejection: Optional[ValidationError] = None
    with transaction.atomic():
        locked = Asset.objects.select_for_update().filter(pk=asset.pk).first()
        if locked is None:
            raise ValidationError("This asset has been deleted.")
        if locked.status == AssetStatus.READY:
            return locked

        pending_key = locked.upload_key
        if not storage.exists(pending_key):
            raise ValidationError("No file has been uploaded for this asset yet.")
        with storage.open(pending_key, "rb") as uploaded:
            data = uploaded.read(MAX_ASSET_SIZE_BYTES + 1)

        try:
            detected_type = _validate_image(data)
        except ValidationError as error:
            # Raised after the block: raising here would roll the delete back.
            rejection = error
            locked.delete()
        else:
            extension = ALLOWED_IMAGE_TYPES[detected_type]
            locked.file.save(f"image{extension}", ContentFile(data), save=False)
            locked.content_type = detected_type
            locked.size = len(data)
            locked.status = AssetStatus.READY
            locked.upload_key = ""
            locked.save()

    if rejection is not None:
        logger.info("asset upload rejected", asset_id=str(asset.pk))
        raise rejection
    storage.delete(pending_key)
    return locked


def _validate_image(data: bytes) -> str:
    """Return the detected type of an allowed image, or raise a ValidationError."""
    if not data:
        raise ValidationError("The uploaded file is empty.")
    if len(data) > MAX_ASSET_SIZE_BYTES:
        raise ValidationError(f"Image is larger than the {MAX_ASSET_SIZE_LABEL} limit.")

    detected_type = magic.from_buffer(data[:_SNIFF_BYTES], mime=True)
    if detected_type not in ALLOWED_IMAGE_TYPES:
        raise ValidationError(
            "The uploaded file is not an allowed image. "
            f"Allowed types: {', '.join(sorted(ALLOWED_IMAGE_TYPES))}."
        )

    # libmagic only reads the header; Pillow checks the rest is a real image.
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.verify()
    except Image.DecompressionBombError:
        raise ValidationError("The image's width and height are too large.")
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError):
        raise ValidationError("The uploaded image is damaged or not a real image.")
    return str(detected_type)


def can_manage_asset(user: Any, asset: Asset) -> bool:
    """The uploader, an admin of the asset's organization, or a superuser."""
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser or asset.uploaded_by_id == user.id:
        return True
    if asset.organization_id is None:
        return False
    return OrganizationMembership.objects.filter(
        user=user, organization_id=asset.organization_id, role__name="admin"
    ).exists()


def get_manageable_asset(user: Any, asset_id: Any) -> Asset:
    """The asset, if this user may manage it.

    A missing asset is refused like a forbidden one, so a refusal doesn't tell
    whether an id exists.
    """
    asset = Asset.objects.filter(id=asset_id).first()
    if asset is None or not can_manage_asset(user, asset):
        raise PermissionDenied("Asset not found or you don't have permission to change it.")
    return asset


def delete_assets(user: Any, asset_ids: Iterable[Any]) -> int:
    """Delete these assets; all or none. Ids that no longer exist are skipped.

    Skipping missing ids lets the frontend send its whole list of unused
    images again after a partial failure or a retry.
    """
    unique_ids: List[Any] = list(dict.fromkeys(asset_ids))
    if len(unique_ids) > MAX_ASSETS_PER_DELETE:
        raise ValidationError(f"Delete at most {MAX_ASSETS_PER_DELETE} assets at a time.")

    with transaction.atomic():
        # Locked, so an image being confirmed right now is read with its public file.
        assets = list(Asset.objects.select_for_update().filter(id__in=unique_ids).order_by("id"))
        if any(not can_manage_asset(user, asset) for asset in assets):
            raise PermissionDenied(
                "You don't have permission to delete one or more of these assets."
            )
        for asset in assets:
            asset.delete()
    return len(assets)
