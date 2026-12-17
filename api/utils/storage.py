"""Media storages for model file fields.

Every ``FileField``/``ImageField`` names one of these through ``storage=``.
They are callables, not instances, so migrations record a function reference
instead of bucket settings, and tests can swap the backend through STORAGES.
"""

from typing import Any, Dict, Type

import structlog
from django.core.files.storage import Storage, storages
from django.db import models, transaction
from django.db.models.fields.files import FieldFile
from django.utils.http import content_disposition_header
from storages.backends.s3 import S3Storage

from api.utils.file_paths import ASSETS_FOLDER

logger = structlog.getLogger(__name__)

# Folder prefixes from the on-disk era, when MEDIA_ROOT was files/public and the
# upload_to helpers added their own "files/..." on top. The S3 storages already
# put every key under <env>/public or <env>/private, so these only repeat it.
_LEGACY_PREFIXES = ("files/public/", "files/")

# Names under assets/ are unique per upload, so their content never changes and is safe to cache.
# One day, not "immutable": the CDN keeps serving a deleted file until its copy expires.
ASSET_CACHE_CONTROL = "public, max-age=86400"


class PublicS3Storage(S3Storage):
    """Public media, served by the CDN in STORAGE_PUBLIC_BASE_URL when it is set.

    Only names under assets/ get a Cache-Control header. Files from older layouts
    keep the user's filename, which can be reused for different content.
    """

    def get_object_parameters(self, name: str) -> Dict[str, Any]:
        parameters: Dict[str, Any] = super().get_object_parameters(name)
        # S3Storage passes the full key here, location included.
        if name.startswith(self._normalize_name(ASSETS_FOLDER) + "/"):
            parameters["CacheControl"] = ASSET_CACHE_CONTROL
        return parameters


def public_storage() -> Storage:
    """Storage for files anyone may read: unsigned, cacheable URLs."""
    return storages["public"]


def private_storage() -> Storage:
    """Storage for gated files: short-lived presigned URLs only."""
    return storages["private"]


def delete_on_commit(model: Type[models.Model], field: models.FileField, name: str) -> None:
    """Delete a stored file once the transaction commits, unless another row uses it.

    The row is already gone by then, so a storage error is logged with the file's
    name for a manual clean-up instead of failing the request.
    """

    def remove() -> None:
        try:
            if model._default_manager.filter(**{field.name: name}).exists():
                logger.warning("stored_file_kept_still_used", model=model._meta.label, name=name)
                return
            field.storage.delete(name)
        except Exception as error:
            logger.error(
                "stored_file_removal_failed", model=model._meta.label, name=name, error=str(error)
            )
            return
        logger.info("stored file removed", model=model._meta.label, name=name)

    transaction.on_commit(remove)


def attachment_url(file: FieldFile, filename: str) -> str:
    """URL that downloads ``file`` straight from storage, saved as ``filename``.

    For private storage this is a short-lived presigned URL, so large files go
    from S3 to the client without passing through the app. S3 sends the
    Content-Disposition we sign into the URL, so the browser keeps the name.
    """
    disposition = content_disposition_header(as_attachment=True, filename=filename)
    if isinstance(file.storage, S3Storage):
        return str(
            file.storage.url(file.name, parameters={"ResponseContentDisposition": disposition})
        )
    # Tests swap in InMemoryStorage, whose url() takes no response parameters.
    return str(file.url)


def normalize_media_name(name: str) -> str:
    """Strip the legacy ``files/public/`` or ``files/`` prefix from a stored name.

    ``files/public/organizations/acme/png/logo.png`` -> ``organizations/acme/png/logo.png``.
    Names without a legacy prefix are returned unchanged.
    """
    for prefix in _LEGACY_PREFIXES:
        if name.startswith(prefix):
            return name[len(prefix) :]
    return name
