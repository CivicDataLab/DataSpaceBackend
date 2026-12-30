"""Remove stored files when their record is deleted or gets a new file.

Django never deletes files on its own, so deleting a dataset, use case, logo owner
and so on used to leave its files in S3 for good, including data people believed
was gone. Signals cover every way a row goes: GraphQL, the admin and cascades (a
dataset takes its resources, a resource takes its file).

Replacing or clearing a file leaves the old one behind the same way, so saves are
compared with the stored row. ``QuerySet.update()`` sends no signals, which is what
lets move_media_to_new_layout keep the originals.

Images the frontend uploaded are separate ``Asset`` rows without a link to the
item. The frontend names them after the item's URL slug, whose public id never
changes, so they are found by that id. An organization's slug changes with its
name and can then be taken by another one, so its images are found by the
organization they were uploaded for.

Files go after the transaction commits, so a rolled-back change loses nothing.
``Asset`` files have their own handler.
"""

from typing import Any, Dict, FrozenSet, List, Optional, Type, cast

from django.db import models
from django.db.models.signals import post_delete, post_save, pre_delete, pre_save

from api.models import (
    AIModel,
    Asset,
    Catalog,
    Collaborative,
    Dataset,
    DataSpace,
    Event,
    ExternalContributor,
    Organization,
    Publication,
    PublicationBlock,
    ResourceChartImage,
    ResourceFileDetails,
    UseCase,
)
from api.utils.enums import AssetUsage
from api.utils.storage import delete_on_commit
from authorization.models import User

FILE_OWNERS: List[Type[models.Model]] = [
    Catalog,
    Collaborative,
    DataSpace,
    ExternalContributor,
    Organization,
    PublicationBlock,
    ResourceChartImage,
    ResourceFileDetails,
    UseCase,
    User,
]

ASSET_USAGE: Dict[Type[models.Model], AssetUsage] = {
    AIModel: AssetUsage.AI_MODELS,
    Collaborative: AssetUsage.COLLABORATIVES,
    Dataset: AssetUsage.DATASETS,
    Event: AssetUsage.EVENTS,
    Publication: AssetUsage.PUBLICATIONS,
    UseCase: AssetUsage.USE_CASES,
}


def _file_fields(model: Type[models.Model]) -> List[models.FileField]:
    return [field for field in model._meta.concrete_fields if isinstance(field, models.FileField)]


def note_stored_files(
    sender: Type[models.Model],
    instance: Any,
    raw: bool = False,
    update_fields: Optional[FrozenSet[str]] = None,
    **kwargs: Any,
) -> None:
    """Before a save, remember the files the row holds now."""
    instance._files_before_save = {}
    names = [
        field.name
        for field in _file_fields(sender)
        if update_fields is None or field.name in update_fields
    ]
    if raw or instance._state.adding or not names:
        return
    row = sender._default_manager.filter(pk=instance.pk).values(*names).first()
    instance._files_before_save = {name: stored for name, stored in (row or {}).items() if stored}


def remove_replaced_files(sender: Type[models.Model], instance: Any, **kwargs: Any) -> None:
    """After a save, delete the files the row no longer holds."""
    for field_name, old_name in instance.__dict__.pop("_files_before_save", {}).items():
        if old_name != getattr(instance, field_name).name:
            field = cast(models.FileField, sender._meta.get_field(field_name))
            delete_on_commit(sender, field, old_name)


def remove_record_files(sender: Type[models.Model], instance: models.Model, **kwargs: Any) -> None:
    """Delete every file a removed record held."""
    for field in _file_fields(sender):
        stored = getattr(instance, field.name)
        if stored:
            delete_on_commit(sender, field, stored.name)


def remove_record_assets(sender: Type[models.Model], instance: Any, **kwargs: Any) -> None:
    """Delete the images the frontend uploaded for a removed item, with their files."""
    # The title words in the slug change with the title; the id at its end doesn't.
    if not instance.public_id:
        return
    for asset in Asset.objects.filter(
        used_in=ASSET_USAGE[sender], name__endswith=instance.public_id
    ):
        asset.delete()


def remove_organization_assets(sender: Any, instance: Organization, **kwargs: Any) -> None:
    """Delete the images uploaded for an organization's own page.

    Runs before the delete, which clears ``Asset.organization``. Images uploaded without
    an organization header are kept: only their name hints at an owner, and names get reused.
    """
    for asset in Asset.objects.filter(used_in=AssetUsage.ORGANIZATIONS, organization=instance):
        asset.delete()


for _model in FILE_OWNERS:
    pre_save.connect(note_stored_files, sender=_model, dispatch_uid=f"note_files_{_model.__name__}")
    post_save.connect(
        remove_replaced_files, sender=_model, dispatch_uid=f"replaced_files_{_model.__name__}"
    )
    post_delete.connect(
        remove_record_files, sender=_model, dispatch_uid=f"remove_files_{_model.__name__}"
    )
for _model in ASSET_USAGE:
    post_delete.connect(
        remove_record_assets, sender=_model, dispatch_uid=f"remove_assets_{_model.__name__}"
    )
pre_delete.connect(
    remove_organization_assets, sender=Organization, dispatch_uid="remove_assets_Organization"
)
