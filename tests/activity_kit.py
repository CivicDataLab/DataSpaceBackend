"""Shared by tests/schema/test_activity_log*.py."""

from typing import Any

from django.core.files.uploadedfile import SimpleUploadedFile

from api.models import (
    CollaborativeOrganizationRelationship,
    OrgActivity,
    PromptDataset,
    PublicationBlock,
    UseCaseOrganizationRelationship,
    VersionProvider,
)
from api.utils.enums import ActivityItemType
from tests import review_kit as kit


def item_type_of(kind: str) -> str:
    if kind == "prompt":
        return ActivityItemType.PROMPT_DATASET
    return ActivityItemType[kind.upper()]


def rows(**filters: Any) -> list:
    return list(OrgActivity.objects.filter(**filters).order_by("id"))


def prepare(mutation: str, item: Any, children: Any, user: Any) -> Any:
    """What a mutation needs to succeed, beyond review_kit's draft. Returns the item."""
    if mutation == "updatePromptMetadata":
        item = PromptDataset.objects.create(
            title="prompts", user=user, organization=item.organization, dataset_type="PROMPT"
        )
        children.id = item.pk
    if mutation in ("publishAiModelVersion", "createVersionProvider"):
        VersionProvider.objects.filter(pk=children.provider).update(api_auth_type="NONE")
    if mutation == "replacePublicationBlockFile":
        PublicationBlock.objects.filter(pk=children.block).update(
            block_type="FILE", youtube_url=None, youtube_video_id="", file="publications/a.pdf"
        )
    for verb, relationship_type in (("Supporting", "SUPPORTER"), ("Partner", "PARTNER")):
        if not mutation.startswith(f"remove{verb}Organization"):
            continue
        if mutation.endswith("UseCase"):
            UseCaseOrganizationRelationship.objects.create(
                usecase=item, organization_id=children.org, relationship_type=relationship_type
            )
        else:
            CollaborativeOrganizationRelationship.objects.create(
                collaborative=item,
                organization_id=children.org,
                relationship_type=relationship_type,
            )
    return item


def run_guarded(mutation: str, item: Any, children: Any, user: Any, org: Any) -> Any:
    """Run one of review_kit.GUARDED against `item`."""
    arguments = kit.GUARDED[mutation][1]
    if mutation == "createVersionProvider":  # the default Bearer wants a key
        arguments = arguments.replace("CUSTOM", "CUSTOM, apiAuthType: NONE")
    arguments = arguments.format(c=children)
    variables, declared = {}, ""
    if "$file" in arguments:
        pdf = SimpleUploadedFile("a.pdf", b"%PDF-1.4 x", content_type="application/pdf")
        file = pdf if "PublicationBlock" in mutation or "FileBlock" in mutation else kit.upload()
        variables, declared = {"file": file}, "$file: Upload!"
    return kit.call(f"{mutation}({arguments})", user, org, variables, types_=declared)
