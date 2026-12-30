import os
import uuid
from typing import Any, Optional

from django.utils.text import slugify

# Names are relative to the storage, which already prefixes every key with
# <env>/public or <env>/private; see api/utils/storage.py.
#
# Public files: assets/<place>/<slug>/<kind>_<random id>.<ext>
# Dataset files (private): resources/<dataset id>/<filename>
#
# The id is new for every upload, so a name never points at different content and
# the CDN can cache it. Each row stores its file's full name, so files saved under
# an older layout are still read; move_media_to_new_layout copies them over.
#
# Migrations refer to these functions by name: don't rename or remove them.

ASSETS_FOLDER = "assets"
SHORT_ID_LENGTH = 12
# Room for a record's url_slug (50 characters of title, a dash and its public id).
ASSET_SLUG_LENGTH = 75
# These logo columns hold 100 characters, so a long slug must not crowd out the id.
SHORT_SLUG_LENGTH = 50


def _public_path(
    place: str, slug: Optional[str], kind: str, filename: str, unique_id: Optional[str] = None
) -> str:
    """``assets/<place>/<slug>/<kind>_<id>.<ext>``; only the extension of ``filename`` is kept."""
    _, extension = os.path.splitext(filename)
    unique_id = unique_id or uuid.uuid4().hex[:SHORT_ID_LENGTH]
    folder = slug or "untitled"
    return f"{ASSETS_FOLDER}/{place}/{folder}/{kind}_{unique_id}{extension.lower()}"


def _organization_directory_path(org: Any, filename: str) -> str:
    """Path for an organization's logo."""
    return _public_path("organizations", org.slug, "logo", filename)


def _use_case_directory_path(uc: Any, filename: str) -> str:
    """Path for a use case's logo."""
    return _public_path("use_cases", uc.url_slug, "logo", filename)


def _collaborative_logo_path(collaborative: Any, filename: str) -> str:
    """Path for a collaborative's logo."""
    return _public_path("collaboratives", collaborative.url_slug, "logo", filename)


def _collaborative_cover_path(collaborative: Any, filename: str) -> str:
    """Path for a collaborative's cover image."""
    return _public_path("collaboratives", collaborative.url_slug, "cover", filename)


def _dataspace_directory_path(ds: Any, filename: str) -> str:
    """Path for a dataspace's logo."""
    return _public_path("dataspaces", (ds.slug or "")[:SHORT_SLUG_LENGTH], "logo", filename)


def _catalog_directory_path(catalog: Any, filename: str) -> str:
    """Path for a catalog's logo."""
    return _public_path("catalogs", (catalog.slug or "")[:SHORT_SLUG_LENGTH], "logo", filename)


def _user_profile_image_directory_path(user: Any, filename: str) -> str:
    """Path for a profile picture. Nothing in the public URL identifies the user."""
    _, extension = os.path.splitext(filename)
    unique_id = uuid.uuid4().hex[:SHORT_ID_LENGTH]
    return f"{ASSETS_FOLDER}/users/profile_{unique_id}{extension.lower()}"


def _external_contributor_directory_path(external_contributor: Any, filename: str) -> str:
    """Path for an external contributor's profile image.

    An unapproved contributor is hidden but the storage is public, so the id is a
    full UUID and nothing in the name identifies the person.
    """
    _, extension = os.path.splitext(filename)
    return f"{ASSETS_FOLDER}/external_contributors/profile_{uuid.uuid4().hex}{extension.lower()}"


def _publication_block_directory_path(block: Any, filename: str) -> str:
    """Path for a publication content-block file.

    A draft's files are in public storage too, so the id is a full UUID: the
    link can't be guessed. The original filename is kept in ``block.file_name``.
    """
    return _public_path(
        "publications", block.publication.url_slug, "file", filename, uuid.uuid4().hex
    )


def _asset_directory_path(asset: Any, filename: str) -> str:
    """Path for an image the frontend uploads, in the folder of the item that uses it.

    ``asset.name`` is the item's URL slug (or title) as the frontend sent it.
    """
    slug = slugify(asset.name)[:ASSET_SLUG_LENGTH].strip("-_")
    return _public_path(
        asset.used_in.lower(), slug, "image", filename, asset.id.hex[:SHORT_ID_LENGTH]
    )


def _chart_image_directory_path(chart: Any, filename: str) -> str:
    """
    Create a directory path to upload the chart image (private storage)

    """

    chart_name = chart.name
    _, extension = os.path.splitext(filename)
    return f"chart_images/{chart_name}/{extension[1:]}/{filename}"


def _organization_file_directory_path(org: Any, filename: str) -> str:
    """
    Create a directory path to upload the sample data file.

    """

    org_name = org.name
    _, extension = os.path.splitext(filename)
    return f"resources/{org_name}/sample_data/{extension[1:]}/{filename}"


def _resource_file_directory_path(details: Any, filename: str) -> str:
    """Path for a dataset file, grouped by dataset.

    The id, not the title: titles change, and S3 can't rename folders. Storage adds a
    suffix when the dataset already has a file with this name.
    """
    return f"resources/{details.resource.dataset_id}/{filename}"
