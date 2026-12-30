"""Images the frontend uploads straight to S3 (requestAssetUpload / confirmAssetUpload /
deleteAssets) and the cleanup of abandoned uploads.

The browser uploads to a private key with a presigned POST; confirming checks the bytes
and moves them to public storage. These tests cover who may do each step, that only real
images are published, and that deleting removes the stored objects.
"""

import base64
import io
import json
import types
import uuid
from datetime import timedelta
from typing import Any, Callable, Optional
from unittest.mock import patch

import pytest
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import InMemoryStorage
from django.core.management import call_command
from PIL import Image
from storages.backends.s3 import S3Storage

from api.models import Asset
from api.services import asset_uploads
from api.services.asset_uploads import PresignedUpload, presigned_post
from api.utils.enums import AssetStatus
from api.utils.file_paths import _asset_directory_path
from api.utils.storage import (
    ASSET_CACHE_CONTROL,
    PublicS3Storage,
    private_storage,
    public_storage,
)
from DataSpace import settings as project_settings
from tests.conftest import OUTSIDERS
from tests.kit import assert_ok, assert_refused, run_graphql

REQUEST = """mutation ($contentType: String!, $usedIn: AssetUsage! = USE_CASES, $name: String) {
  requestAssetUpload(contentType: $contentType, usedIn: $usedIn, name: $name) {
    success errors { nonFieldErrors fieldErrors { field messages } }
    data { url expiresIn maxSizeBytes fields { name value } asset { id status url } }
  }
}"""

CONFIRM = """mutation ($id: UUID!) {
  confirmAssetUpload(assetId: $id) {
    success errors { nonFieldErrors fieldErrors { field messages } }
    data { id status url contentType size }
  }
}"""

DELETE = """mutation ($ids: [UUID!]!) {
  deleteAssets(assetIds: $ids) { success errors { nonFieldErrors fieldErrors { field messages } } data }
}"""


def png_bytes() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), "red").save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.fixture(autouse=True)
def fake_presign() -> Any:
    """Tests use InMemoryStorage, which can't sign a POST; the real signer is tested below."""
    upload = PresignedUpload(url="https://s3.example/bucket", fields={"key": "k"}, expires_in=600)
    with patch.object(asset_uploads, "presigned_post", return_value=upload):
        yield


@pytest.fixture
def make_asset(people: types.SimpleNamespace) -> Callable[..., Asset]:
    """A PENDING asset, with `content` already uploaded to its private key when given."""

    def make(
        uploaded_by: Any = None, organization: Any = None, content: Optional[bytes] = None
    ) -> Asset:
        asset_id = uuid.uuid4()
        asset = Asset.objects.create(
            id=asset_id,
            uploaded_by=uploaded_by or people.editor,
            organization=organization,
            content_type="image/png",
            used_in="USE_CASES",
            name="FY26-27 Budget",
            upload_key=f"asset_uploads/{asset_id}",
        )
        if content is not None:
            private_storage().save(asset.upload_key, ContentFile(content))
        return asset

    return make


def make_ready(make_asset: Callable[..., Asset], **kwargs: Any) -> Asset:
    asset = make_asset(content=png_bytes(), **kwargs)
    return asset_uploads.confirm_asset_upload(asset)


@pytest.mark.django_db
class TestRequestAssetUpload:
    def test_signed_in_user_gets_an_upload_for_a_pending_asset(
        self, people: types.SimpleNamespace
    ) -> None:
        data = assert_ok(run_graphql(REQUEST, people.stranger, contentType="image/png"))
        upload = data["requestAssetUpload"]["data"]

        assert upload["url"] == "https://s3.example/bucket"
        assert upload["fields"] == [{"name": "key", "value": "k"}]
        assert upload["maxSizeBytes"] == asset_uploads.MAX_ASSET_SIZE_BYTES
        assert upload["asset"]["status"] == "PENDING" and upload["asset"]["url"] is None
        asset = Asset.objects.get(id=upload["asset"]["id"])
        assert asset.uploaded_by == people.stranger
        assert asset.organization is None
        assert asset.upload_key == f"asset_uploads/{asset.id}"

    def test_member_with_add_role_uploads_for_the_organization(
        self, people: types.SimpleNamespace
    ) -> None:
        data = assert_ok(run_graphql(REQUEST, people.editor, people.org, contentType="image/png"))

        asset = Asset.objects.get(id=data["requestAssetUpload"]["data"]["asset"]["id"])
        assert asset.organization == people.org

    @pytest.mark.parametrize("who", OUTSIDERS + ["viewer"])
    def test_others_cannot_upload_for_the_organization(
        self, people: types.SimpleNamespace, who: str
    ) -> None:
        result = run_graphql(REQUEST, getattr(people, who), people.org, contentType="image/png")

        assert_refused(result)
        assert not Asset.objects.exists()

    def test_anonymous_is_refused(self, people: types.SimpleNamespace) -> None:
        assert_refused(run_graphql(REQUEST, people.anonymous, contentType="image/png"))
        assert not Asset.objects.exists()

    @pytest.mark.parametrize("content_type", ["image/svg+xml", "text/html", "application/pdf", ""])
    def test_only_image_types_are_accepted(
        self, people: types.SimpleNamespace, content_type: str
    ) -> None:
        result = run_graphql(REQUEST, people.stranger, contentType=content_type)

        assert_refused(result, "not an allowed image type")
        assert not Asset.objects.exists()


@pytest.mark.django_db
class TestAssetNames:
    def test_place_and_title_are_kept_for_the_file_name(
        self, people: types.SimpleNamespace
    ) -> None:
        data = assert_ok(
            run_graphql(
                REQUEST,
                people.stranger,
                contentType="image/png",
                usedIn="AI_MODELS",
                name="  Crop Yield (v2) ",
            )
        )

        asset = Asset.objects.get(id=data["requestAssetUpload"]["data"]["asset"]["id"])
        assert _asset_directory_path(asset, "image.PNG") == (
            f"assets/ai_models/crop-yield-v2/image_{asset.id.hex[:12]}.png"
        )

    def test_unknown_place_is_refused(self, people: types.SimpleNamespace) -> None:
        result = run_graphql(REQUEST, people.stranger, contentType="image/png", usedIn="../x")

        assert_refused(result)
        assert not Asset.objects.exists()

    @pytest.mark.parametrize(
        "name, readable",
        [
            ("../../private/x", "privatex"),
            ("", "untitled"),
            ("बजट", "untitled"),  # slugify keeps ASCII only
            ("a" * 200, "a" * 75),
            # a full url_slug: its public id at the end must survive
            ("w" * 50 + "-k3x9m2qa7b1z", "w" * 50 + "-k3x9m2qa7b1z"),
        ],
    )
    def test_readable_part_is_always_safe_and_short(self, name: str, readable: str) -> None:
        asset = Asset(used_in="DATASETS", name=name)

        assert _asset_directory_path(asset, "image.png") == (
            f"assets/datasets/{readable}/image_{asset.id.hex[:12]}.png"
        )

    def test_a_long_title_does_not_fail_the_upload(self, people: types.SimpleNamespace) -> None:
        assert_ok(run_graphql(REQUEST, people.stranger, contentType="image/png", name="x" * 5000))


FAKE_KEYS = {"access_key": "AKIAEXAMPLEKEY000000", "secret_key": "not-a-real-secret"}


class TestPresignedPost:
    def test_pins_key_type_and_size_under_the_private_prefix(self) -> None:
        # Signing is local; no request reaches AWS.
        storage = S3Storage(**{**project_settings._S3_PRIVATE_OPTIONS, **FAKE_KEYS})

        upload = presigned_post(storage, "asset_uploads/abc", "image/png")

        assert upload.fields["key"] == f"{project_settings.STORAGE_ENV}/private/asset_uploads/abc"
        assert upload.fields["Content-Type"] == "image/png"
        policy = json.loads(base64.b64decode(upload.fields["policy"]))
        assert {"Content-Type": "image/png"} in policy["conditions"]
        assert ["content-length-range", 1, asset_uploads.MAX_ASSET_SIZE_BYTES] in policy[
            "conditions"
        ]

    def test_url_is_the_regional_host(self) -> None:
        options = {"bucket_name": "media", "region_name": "ap-south-1"}
        storage = S3Storage(**{**project_settings._S3_PRIVATE_OPTIONS, **FAKE_KEYS, **options})

        upload = presigned_post(storage, "asset_uploads/abc", "image/png")

        assert upload.url == "https://media.s3.ap-south-1.amazonaws.com/"

    def test_refuses_storage_that_cannot_sign(self) -> None:
        with pytest.raises(ValidationError):
            presigned_post(InMemoryStorage(), "asset_uploads/abc", "image/png")


class TestAssetsOnTheCdn:
    def _storage(self, **options: Any) -> PublicS3Storage:
        return PublicS3Storage(**{**project_settings._S3_PUBLIC_OPTIONS, **FAKE_KEYS, **options})

    def test_project_public_storage_is_the_cdn_one(self) -> None:
        backend = project_settings.STORAGES["public"]["BACKEND"]
        assert backend == "api.utils.storage.PublicS3Storage"

    def test_url_uses_the_cdn_host_unsigned(self) -> None:
        url = self._storage(custom_domain="cdn.example.org").url("assets/a.png")

        assert url == f"https://cdn.example.org/{project_settings.STORAGE_ENV}/public/assets/a.png"

    @pytest.mark.parametrize(
        "name, cache_control",
        [
            ("assets/use_cases/a.png", ASSET_CACHE_CONTROL),
            ("organizations/a/png/logo.png", None),
            ("organizations/assets/png/logo.png", None),
        ],
    )
    def test_only_assets_are_sent_with_a_cache_header(
        self, name: str, cache_control: Optional[str]
    ) -> None:
        storage = self._storage()
        with patch.object(PublicS3Storage, "bucket") as bucket:
            storage._save(name, ContentFile(b"x"))

        sent = bucket.Object.return_value.upload_fileobj.call_args.kwargs["ExtraArgs"]
        assert sent.get("CacheControl") == cache_control
        assert sent["ContentType"] == "image/png"


@pytest.mark.django_db
class TestConfirmAssetUpload:
    def test_real_image_moves_to_public_storage(
        self, people: types.SimpleNamespace, make_asset: Callable[..., Asset]
    ) -> None:
        asset = make_asset(content=png_bytes())
        pending_key = asset.upload_key

        data = assert_ok(run_graphql(CONFIRM, people.editor, id=str(asset.id)))

        confirmed = data["confirmAssetUpload"]["data"]
        assert confirmed["status"] == "READY"
        assert confirmed["contentType"] == "image/png"
        assert confirmed["size"] == len(png_bytes())
        asset.refresh_from_db()
        assert asset.file.name == f"assets/use_cases/fy26-27-budget/image_{asset.id.hex[:12]}.png"
        assert confirmed["url"] == asset.file.url
        assert public_storage().exists(asset.file.name)
        assert not private_storage().exists(pending_key)
        assert asset.upload_key == ""

    def test_confirming_twice_returns_the_same_asset(
        self, people: types.SimpleNamespace, make_asset: Callable[..., Asset]
    ) -> None:
        asset = make_ready(make_asset)

        data = assert_ok(run_graphql(CONFIRM, people.editor, id=str(asset.id)))

        assert data["confirmAssetUpload"]["data"]["url"] == asset.file.url

    def test_extension_follows_the_bytes_not_the_requested_type(
        self, people: types.SimpleNamespace, make_asset: Callable[..., Asset]
    ) -> None:
        buffer = io.BytesIO()
        Image.new("RGB", (4, 4)).save(buffer, format="JPEG")
        asset = make_asset(content=buffer.getvalue())  # requested as image/png

        assert_ok(run_graphql(CONFIRM, people.editor, id=str(asset.id)))

        asset.refresh_from_db()
        assert asset.content_type == "image/jpeg"
        assert asset.file.name.endswith(".jpg")

    @pytest.mark.parametrize(
        "content",
        [
            b"<html><script>alert(1)</script></html>",
            b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
            png_bytes()[:40],  # a PNG header with the image cut off
            b"",
        ],
        ids=["html", "svg", "truncated-png", "empty"],
    )
    def test_non_images_are_rejected_and_deleted(
        self,
        people: types.SimpleNamespace,
        make_asset: Callable[..., Asset],
        django_capture_on_commit_callbacks: Any,
        content: bytes,
    ) -> None:
        asset = make_asset(content=content)
        pending_key = asset.upload_key

        with django_capture_on_commit_callbacks(execute=True):
            assert_refused(run_graphql(CONFIRM, people.editor, id=str(asset.id)))

        assert not Asset.objects.filter(id=asset.id).exists()
        assert not private_storage().exists(pending_key)

    def test_too_large_is_rejected(
        self, people: types.SimpleNamespace, make_asset: Callable[..., Asset]
    ) -> None:
        asset = make_asset(content=png_bytes())

        with patch.object(asset_uploads, "MAX_ASSET_SIZE_BYTES", 10):
            assert_refused(run_graphql(CONFIRM, people.editor, id=str(asset.id)), "larger")

        assert not Asset.objects.filter(id=asset.id).exists()

    def test_huge_dimensions_are_rejected_and_deleted(
        self, people: types.SimpleNamespace, make_asset: Callable[..., Asset]
    ) -> None:
        """Pillow's DecompressionBombError is a plain Exception: it used to escape as an
        "unexpected error" and leave the asset behind."""
        asset = make_asset(content=png_bytes())

        with patch.object(Image, "MAX_IMAGE_PIXELS", 1):
            assert_refused(run_graphql(CONFIRM, people.editor, id=str(asset.id)), "too large")

        assert not Asset.objects.filter(id=asset.id).exists()

    # Two requests can both load the PENDING asset before either finishes. SQLite has no row
    # locks, so these pass the copy the slower request would hold.
    def test_a_second_confirm_does_not_publish_another_copy(
        self, make_asset: Callable[..., Asset]
    ) -> None:
        first = make_asset(content=png_bytes())
        second = Asset.objects.get(id=first.id)

        published = asset_uploads.confirm_asset_upload(first)
        private_storage().save(second.upload_key, ContentFile(png_bytes()))
        again = asset_uploads.confirm_asset_upload(second)

        assert again.file.name == published.file.name

    def test_confirm_does_not_bring_back_a_deleted_asset(
        self, make_asset: Callable[..., Asset]
    ) -> None:
        stale = make_asset(content=png_bytes())
        Asset.objects.get(id=stale.id).delete()

        with pytest.raises(ValidationError, match="deleted"):
            asset_uploads.confirm_asset_upload(stale)

        assert not Asset.objects.filter(id=stale.id).exists()

    def test_nothing_uploaded_yet_keeps_the_asset(
        self, people: types.SimpleNamespace, make_asset: Callable[..., Asset]
    ) -> None:
        asset = make_asset()

        assert_refused(run_graphql(CONFIRM, people.editor, id=str(asset.id)), "No file")

        asset.refresh_from_db()
        assert asset.status == AssetStatus.PENDING

    @pytest.mark.parametrize("who", OUTSIDERS + ["viewer"])
    def test_others_cannot_confirm(
        self, people: types.SimpleNamespace, make_asset: Callable[..., Asset], who: str
    ) -> None:
        asset = make_asset(content=png_bytes(), organization=people.org)

        assert_refused(run_graphql(CONFIRM, getattr(people, who), people.org, id=str(asset.id)))

        asset.refresh_from_db()
        assert asset.status == AssetStatus.PENDING

    def test_unknown_id_is_refused_cleanly(self, people: types.SimpleNamespace) -> None:
        assert_refused(run_graphql(CONFIRM, people.editor, id=str(uuid.uuid4())), "not found")


@pytest.mark.django_db
class TestDeleteAssets:
    def test_uploader_deletes_and_files_are_removed(
        self,
        people: types.SimpleNamespace,
        make_asset: Callable[..., Asset],
        django_capture_on_commit_callbacks: Any,
    ) -> None:
        ready = make_ready(make_asset)
        pending = make_asset(content=png_bytes())
        public_name, pending_key = ready.file.name, pending.upload_key

        with django_capture_on_commit_callbacks(execute=True):
            data = assert_ok(
                run_graphql(DELETE, people.editor, ids=[str(ready.id), str(pending.id)])
            )

        assert data["deleteAssets"]["data"] is True
        assert not Asset.objects.exists()
        assert not public_storage().exists(public_name)
        assert not private_storage().exists(pending_key)

    def test_organization_admin_deletes_a_members_asset(
        self, people: types.SimpleNamespace, make_asset: Callable[..., Asset]
    ) -> None:
        asset = make_ready(make_asset, organization=people.org)

        assert_ok(run_graphql(DELETE, people.admin, people.org, ids=[str(asset.id)]))

        assert not Asset.objects.filter(id=asset.id).exists()

    def test_superuser_deletes_any_asset(
        self, people: types.SimpleNamespace, make_asset: Callable[..., Asset]
    ) -> None:
        asset = make_ready(make_asset)

        assert_ok(run_graphql(DELETE, people.superuser, ids=[str(asset.id)]))

        assert not Asset.objects.filter(id=asset.id).exists()

    @pytest.mark.parametrize("who", OUTSIDERS + ["viewer"])
    def test_others_cannot_delete(
        self, people: types.SimpleNamespace, make_asset: Callable[..., Asset], who: str
    ) -> None:
        asset = make_ready(make_asset, organization=people.org)

        result = run_graphql(DELETE, getattr(people, who), people.org, ids=[str(asset.id)])

        assert_refused(result)
        assert Asset.objects.filter(id=asset.id).exists()

    def test_a_non_admin_member_cannot_delete_another_members_asset(
        self, people: types.SimpleNamespace, make_asset: Callable[..., Asset]
    ) -> None:
        asset = make_ready(make_asset, uploaded_by=people.admin, organization=people.org)

        assert_refused(run_graphql(DELETE, people.editor, people.org, ids=[str(asset.id)]))

        assert Asset.objects.filter(id=asset.id).exists()

    def test_one_forbidden_id_deletes_nothing(
        self, people: types.SimpleNamespace, make_asset: Callable[..., Asset]
    ) -> None:
        mine = make_ready(make_asset, uploaded_by=people.stranger)
        theirs = make_ready(make_asset, uploaded_by=people.editor)

        result = run_graphql(DELETE, people.stranger, ids=[str(mine.id), str(theirs.id)])

        assert_refused(result)
        assert Asset.objects.count() == 2

    def test_unknown_ids_are_skipped(
        self, people: types.SimpleNamespace, make_asset: Callable[..., Asset]
    ) -> None:
        asset = make_ready(make_asset)

        assert_ok(run_graphql(DELETE, people.editor, ids=[str(asset.id), str(uuid.uuid4())]))

        assert not Asset.objects.exists()

    def test_too_many_ids_are_refused(self, people: types.SimpleNamespace) -> None:
        ids = [str(uuid.uuid4()) for _ in range(asset_uploads.MAX_ASSETS_PER_DELETE + 1)]

        assert_refused(run_graphql(DELETE, people.editor, ids=ids), "at most")


@pytest.mark.django_db
class TestDeleteAbandonedAssets:
    def test_deletes_only_old_pending_uploads(
        self,
        make_asset: Callable[..., Asset],
        django_capture_on_commit_callbacks: Any,
    ) -> None:
        old_pending = make_asset(content=png_bytes())
        new_pending = make_asset()
        old_ready = make_ready(make_asset)
        day_ago = old_pending.created - timedelta(hours=25)
        Asset.objects.filter(id__in=[old_pending.id, old_ready.id]).update(created=day_ago)

        with django_capture_on_commit_callbacks(execute=True):
            call_command("delete_abandoned_assets", stdout=io.StringIO())

        assert set(Asset.objects.values_list("id", flat=True)) == {new_pending.id, old_ready.id}
        assert not private_storage().exists(old_pending.upload_key)

    def test_dry_run_deletes_nothing(self, make_asset: Callable[..., Asset]) -> None:
        asset = make_asset()
        Asset.objects.filter(id=asset.id).update(created=asset.created - timedelta(days=2))
        out = io.StringIO()

        call_command("delete_abandoned_assets", "--dry-run", stdout=out)

        assert "1 abandoned" in out.getvalue()
        assert Asset.objects.filter(id=asset.id).exists()
