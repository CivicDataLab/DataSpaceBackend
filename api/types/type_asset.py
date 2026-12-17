import uuid
from datetime import datetime
from typing import List, Optional

import strawberry
from strawberry.enum import EnumType

from api.models import Asset
from api.services.asset_uploads import PresignedUpload
from api.utils.enums import AssetStatus, AssetUsage

asset_status: EnumType = strawberry.enum(AssetStatus)  # type: ignore
asset_usage: EnumType = strawberry.enum(AssetUsage)  # type: ignore


@strawberry.type
class TypeAsset:
    """An uploaded image. ``url`` is set once the upload is confirmed."""

    id: uuid.UUID
    status: asset_status  # type: ignore[valid-type]
    used_in: asset_usage  # type: ignore[valid-type]
    name: str
    url: Optional[str]
    content_type: str
    size: Optional[int]
    created: datetime

    @classmethod
    def from_django(cls, asset: Asset) -> "TypeAsset":
        return cls(
            id=asset.id,
            status=AssetStatus(asset.status),
            used_in=AssetUsage(asset.used_in),
            name=asset.name,
            url=asset.file.url if asset.file else None,
            content_type=asset.content_type,
            size=asset.size,
            created=asset.created,
        )


@strawberry.type
class TypeUploadField:
    name: str
    value: str


@strawberry.type
class TypeAssetUpload:
    """How to upload the file: a multipart POST to ``url`` with every field, then ``file`` last."""

    asset: TypeAsset
    url: str
    fields: List[TypeUploadField]
    expires_in: int = strawberry.field(description="Seconds the upload URL stays valid.")
    max_size_bytes: int

    @classmethod
    def build(cls, asset: Asset, upload: PresignedUpload, max_size_bytes: int) -> "TypeAssetUpload":
        return cls(
            asset=TypeAsset.from_django(asset),
            url=upload.url,
            fields=[TypeUploadField(name=k, value=v) for k, v in upload.fields.items()],
            expires_in=upload.expires_in,
            max_size_bytes=max_size_bytes,
        )
