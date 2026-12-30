"""Images the frontend uploads straight to S3 and embeds by URL.

Flow: ``requestAssetUpload`` → POST the file to the returned URL →
``confirmAssetUpload`` (returns the public URL) → ``deleteAssets`` when the
frontend stops using it. Logic lives in api/services/asset_uploads.py.
"""

import uuid
from typing import List, Optional

import strawberry
from strawberry.types import Info

from api.schema.base_mutation import BaseMutation, MutationResponse
from api.services import asset_uploads
from api.types.type_asset import TypeAsset, TypeAssetUpload, asset_usage
from authorization.permissions import CreateInOrganizationPermission, IsAuthenticated


@strawberry.type(name="Mutation")
class Mutation:
    @strawberry.mutation
    @BaseMutation.mutation(
        # With an organization header the caller needs the add role there.
        permission_classes=[CreateInOrganizationPermission],
        trace_name="request_asset_upload",
        trace_attributes={"component": "asset"},
    )
    def request_asset_upload(
        self,
        info: Info,
        content_type: str,
        used_in: asset_usage,  # type: ignore[valid-type]
        name: Optional[str] = None,
    ) -> MutationResponse[TypeAssetUpload]:
        """Start an image upload: returns a presigned S3 POST for the browser.

        ``name`` is the URL slug of the item that uses the image (or its title);
        it becomes the image's folder in the public URL.
        """
        asset, upload = asset_uploads.start_asset_upload(
            info.context.user,
            info.context.context.get("organization"),
            content_type,
            used_in,
            name or "",
        )
        return MutationResponse.success_response(
            TypeAssetUpload.build(asset, upload, asset_uploads.MAX_ASSET_SIZE_BYTES)
        )

    @strawberry.mutation
    @BaseMutation.mutation(
        permission_classes=[IsAuthenticated],
        trace_name="confirm_asset_upload",
        trace_attributes={"component": "asset"},
    )
    def confirm_asset_upload(self, info: Info, asset_id: uuid.UUID) -> MutationResponse[TypeAsset]:
        """Check the uploaded image and make it public; a file that fails is deleted."""
        asset = asset_uploads.get_manageable_asset(info.context.user, asset_id)
        asset = asset_uploads.confirm_asset_upload(asset)
        return MutationResponse.success_response(TypeAsset.from_django(asset))

    @strawberry.mutation
    @BaseMutation.mutation(
        permission_classes=[IsAuthenticated],
        trace_name="delete_assets",
        trace_attributes={"component": "asset"},
    )
    def delete_assets(self, info: Info, asset_ids: List[uuid.UUID]) -> MutationResponse[bool]:
        """Delete images that are no longer used; all or none. Unknown ids are skipped."""
        asset_uploads.delete_assets(info.context.user, asset_ids)
        return MutationResponse.success_response(True)
