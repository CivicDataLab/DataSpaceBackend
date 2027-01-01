"""Which GraphQL mutation is which activity, and the schema extension that records it.

``RULES`` names every mutation that is recorded, ``EXEMPT`` every one that is
not; tests/schema/test_activity_log_guard.py fails for a mutation in neither.

The object is read before the mutation runs (so a deleted item still has its
name) and again after it. The organisation comes from that object, never from
the request header, except for memberships, which the mutation itself applies to
the header organisation.

Docs: ./activity_log_architecture.md
"""

from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional

import structlog
from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from graphql import OperationType
from strawberry.extensions import SchemaExtension

from api.models import (
    AccessModel,
    AIModel,
    AIModelVersion,
    Collaborative,
    Dataset,
    Event,
    ModelEndpoint,
    Organization,
    PromptDataset,
    Publication,
    PublicationBlock,
    PublishReview,
    Resource,
    ResourceChartDetails,
    ResourceChartImage,
    UseCase,
    UseCaseDashboard,
    VersionProvider,
)
from api.services import activity_log
from api.services.publishing import find_item
from api.utils.aimodel_access import is_published_ai_model
from api.utils.enums import ActivityAction as Action
from api.utils.enums import ActivityItemType, ReviewAction
from authorization.models import OrganizationMembership, User

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class Rule:
    """A mutation that creates, changes or deletes an item or a part of one."""

    action: str
    # The model of the object the id argument names (or, for a create, returned)
    model: type
    # Dotted path of that id in the arguments; None when the result has it
    path: Optional[str] = None
    # Set when the mutation changes a part of the item named by ``path``
    part: str = ""


def _edit(model: type, path: str, part: str = "") -> Rule:
    return Rule(Action.EDIT, model, path, part)


# A part of an item: how to reach the item, and the name it has in changed_fields
PARTS: Dict[type, "tuple[str, Callable[[Any], Any]]"] = {
    Resource: ("resources", lambda part: part.dataset),
    AccessModel: ("access_models", lambda part: part.dataset),
    ModelEndpoint: ("endpoints", lambda part: part.model),
    AIModelVersion: ("versions", lambda part: part.ai_model),
    VersionProvider: ("providers", lambda part: part.version.ai_model),
    PublicationBlock: ("blocks", lambda part: part.publication),
    UseCaseDashboard: ("dashboards", lambda part: part.usecase),
}

_USE_CASE_LINKS = [
    "addUpdateUsecaseMetadata",
    "addDatasetToUseCase",
    "removeDatasetFromUseCase",
    "updateUsecaseDatasets",
    "addPublicationToUseCase",
    "removePublicationFromUseCase",
    "updateUsecasePublications",
    "addContributorToUseCase",
    "removeContributorFromUseCase",
    "updateUsecaseContributors",
    "addSupportingOrganizationToUseCase",
    "removeSupportingOrganizationFromUseCase",
    "addPartnerOrganizationToUseCase",
    "removePartnerOrganizationFromUseCase",
    "updateUsecaseOrganizationRelationships",
]
_COLLABORATIVE_LINKS = [
    "addUpdateCollaborativeMetadata",
    "addDatasetToCollaborative",
    "removeDatasetFromCollaborative",
    "updateCollaborativeDatasets",
    "addUsecaseToCollaborative",
    "removeUsecaseFromCollaborative",
    "updateCollaborativeUseCases",
    "addPublicationToCollaborative",
    "removePublicationFromCollaborative",
    "updateCollaborativePublications",
    "addEventToCollaborative",
    "removeEventFromCollaborative",
    "addContributorToCollaborative",
    "removeContributorFromCollaborative",
    "updateCollaborativeContributors",
    "addSupportingOrganizationToCollaborative",
    "removeSupportingOrganizationFromCollaborative",
    "addPartnerOrganizationToCollaborative",
    "removePartnerOrganizationFromCollaborative",
    "updateCollaborativeOrganizationRelationships",
]

RULES: Dict[str, Rule] = {
    # datasets, prompt datasets and their parts
    "addDataset": Rule(Action.CREATE, Dataset),
    "importPlatformDataset": Rule(Action.CREATE, Dataset),
    "updateDataset": _edit(Dataset, "updateDatasetInput.dataset"),
    "addUpdateDatasetMetadata": _edit(Dataset, "updateMetadataInput.dataset"),
    "updatePromptMetadata": _edit(PromptDataset, "updateInput.dataset"),
    "updatePromptResource": _edit(Resource, "updateInput.resource"),
    "publishDataset": Rule(Action.PUBLISH, Dataset, "datasetId"),
    "unPublishDataset": Rule(Action.UNPUBLISH, Dataset, "datasetId"),
    "deleteDataset": Rule(Action.DELETE, Dataset, "datasetId"),
    "createFileResource": _edit(Dataset, "fileResourceInput.dataset", "resources"),
    "createFileResources": _edit(Dataset, "fileResourceInput.dataset", "resources"),
    "updateFileResource": _edit(Resource, "fileResourceInput.id"),
    "updateFileResourceSchema": _edit(Resource, "schemaUpdateInput.resource"),
    "resetFileResourceSchema": _edit(Resource, "resourceId"),
    "createMajorVersion": _edit(Resource, "input.resourceId"),
    "deleteFileResource": _edit(Resource, "resourceId"),
    "createAccessModel": _edit(Dataset, "accessModelInput.dataset", "access_models"),
    "editAccessModel": _edit(AccessModel, "accessModelInput.accessModelId"),
    "deleteAccessModel": _edit(AccessModel, "accessModelId"),
    "assignDatasetPermission": _edit(Dataset, "input.datasetId", "permissions"),
    # AI models
    "createAiModel": Rule(Action.CREATE, AIModel),
    "updateAiModel": _edit(AIModel, "input.id"),
    "deleteAiModel": Rule(Action.DELETE, AIModel, "modelId"),
    "createModelEndpoint": _edit(AIModel, "input.modelId", "endpoints"),
    "updateModelEndpoint": _edit(ModelEndpoint, "input.id"),
    "deleteModelEndpoint": _edit(ModelEndpoint, "endpointId"),
    "createAiModelVersion": _edit(AIModel, "input.modelId", "versions"),
    "updateAiModelVersion": _edit(AIModelVersion, "input.id"),
    "deleteAiModelVersion": _edit(AIModelVersion, "versionId"),
    "publishAiModelVersion": _edit(AIModelVersion, "versionId"),
    "createVersionProvider": _edit(AIModelVersion, "input.versionId", "providers"),
    "updateVersionProvider": _edit(VersionProvider, "input.id"),
    "deleteVersionProvider": _edit(VersionProvider, "providerId"),
    "setPrimaryProvider": _edit(VersionProvider, "providerId"),
    # use cases
    "addUseCase": Rule(Action.CREATE, UseCase),
    "createUseCase": Rule(Action.CREATE, UseCase),
    "updateUseCase": _edit(UseCase, "data.id"),
    "publishUseCase": Rule(Action.PUBLISH, UseCase, "useCaseId"),
    "unpublishUseCase": Rule(Action.UNPUBLISH, UseCase, "useCaseId"),
    "deleteUseCase": Rule(Action.DELETE, UseCase, "useCaseId"),
    **{name: _edit(UseCase, "useCaseId") for name in _USE_CASE_LINKS},
    "addUpdateUsecaseMetadata": _edit(UseCase, "updateMetadataInput.id"),
    "addUsecaseDashboard": _edit(UseCase, "usecaseId", "dashboards"),
    "addUsecaseDashboards": _edit(UseCase, "input.usecaseId", "dashboards"),
    "updateUsecaseDashboard": _edit(UseCaseDashboard, "id"),
    "deleteUsecaseDashboard": _edit(UseCaseDashboard, "id"),
    # collaboratives
    "addCollaborative": Rule(Action.CREATE, Collaborative),
    "createCollaborative": Rule(Action.CREATE, Collaborative),
    "updateCollaborative": _edit(Collaborative, "data.id"),
    "publishCollaborative": Rule(Action.PUBLISH, Collaborative, "collaborativeId"),
    "unpublishCollaborative": Rule(Action.UNPUBLISH, Collaborative, "collaborativeId"),
    "deleteCollaborative": Rule(Action.DELETE, Collaborative, "collaborativeId"),
    **{name: _edit(Collaborative, "collaborativeId") for name in _COLLABORATIVE_LINKS},
    "addUpdateCollaborativeMetadata": _edit(Collaborative, "updateMetadataInput.id"),
    # publications
    "createPublication": Rule(Action.CREATE, Publication),
    "updatePublication": _edit(Publication, "input.id"),
    "publishPublication": Rule(Action.PUBLISH, Publication, "publicationId"),
    "unpublishPublication": Rule(Action.UNPUBLISH, Publication, "publicationId"),
    "deletePublication": Rule(Action.DELETE, Publication, "publicationId"),
    "addPublicationFileBlock": _edit(Publication, "publicationId", "blocks"),
    "addPublicationYoutubeBlock": _edit(Publication, "publicationId", "blocks"),
    "replacePublicationBlockFile": _edit(PublicationBlock, "blockId"),
    "updatePublicationBlock": _edit(PublicationBlock, "blockId"),
    "removePublicationBlock": _edit(PublicationBlock, "blockId"),
    "reorderPublicationBlocks": _edit(Publication, "publicationId"),
    # events
    "createEvent": Rule(Action.CREATE, Event),
    "updateEvent": _edit(Event, "input.id"),
    "publishEvent": Rule(Action.PUBLISH, Event, "eventId"),
    "unpublishEvent": Rule(Action.UNPUBLISH, Event, "eventId"),
    "deleteEvent": Rule(Action.DELETE, Event, "eventId"),
    # charts. createResourceChart always makes a new one, whatever id it is sent;
    # editResourceChart does so when it is sent none
    "addResourceChart": Rule(Action.CREATE, ResourceChartDetails),
    "createResourceChart": Rule(Action.CREATE, ResourceChartDetails),
    "editResourceChart": _edit(ResourceChartDetails, "chartInput.chartId"),
    "publishResourceChart": Rule(Action.PUBLISH, ResourceChartDetails, "chartId"),
    "unpublishResourceChart": Rule(Action.UNPUBLISH, ResourceChartDetails, "chartId"),
    "deleteResourceChart": Rule(Action.DELETE, ResourceChartDetails, "chartId"),
    "addResourceChartImage": Rule(Action.CREATE, ResourceChartImage),
    "createResourceChartImage": Rule(Action.CREATE, ResourceChartImage),
    "updateResourceChartImage": _edit(ResourceChartImage, "input.id"),
    "publishResourceChartImage": Rule(Action.PUBLISH, ResourceChartImage, "resourceChartImageId"),
    "unpublishResourceChartImage": Rule(
        Action.UNPUBLISH, ResourceChartImage, "resourceChartImageId"
    ),
    "deleteResourceChartImage": Rule(Action.DELETE, ResourceChartImage, "resourceChartImageId"),
    # organisations
    "createOrganization": Rule(Action.CREATE, Organization),
    "updateOrganization": _edit(Organization, "input.id"),
    "deleteOrganization": Rule(Action.DELETE, Organization, "organizationId"),
}

REVIEWS = {
    "submitForReview": Action.SUBMIT,
    "requestUnpublish": Action.UNPUBLISH_REQUEST,
    "withdrawReview": Action.WITHDRAW,
    "approveReview": Action.APPROVE,
    "sendBackReview": Action.SEND_BACK,
}

MEMBERSHIPS = {"addUserToOrganization", "assignOrganizationRole", "removeUserFromOrganization"}

# Platform-level mutations, a user's own profile, and the image library (an
# Asset has an organisation, but the log has no item type for it)
EXEMPT = {
    "createDataspace",
    "updateDataspace",
    "deleteDataspace",
    "createMetadata",
    "updateMetadata",
    "deleteMetadata",
    "createSdg",
    "updateSdg",
    "deleteSdg",
    "createSector",
    "updateSector",
    "deleteSector",
    "deleteTag",
    "deleteTags",
    "updateUser",
    # Using an uploaded image is recorded as an edit of the item
    "requestAssetUpload",
    "confirmAssetUpload",
    "deleteAssets",
}


# ─── Reading the object ──────────────────────────────────────────────────────

# Reverse relations that are content of the item itself
_ROWS = ("metadata", "blocks", "resourceschema_set")
_ONE_TO_ONE = ("resourcefiledetails", "prompt_details")


def _values(obj: Any, skip: "tuple[str, ...]" = ()) -> Dict[str, str]:
    return {
        field.name: str(field.value_from_object(obj))
        for field in obj._meta.concrete_fields
        if not field.primary_key
        and field.name not in skip
        and not getattr(field, "auto_now", False)
        and not getattr(field, "auto_now_add", False)
    }


def _content(obj: Any) -> Dict[str, Any]:
    """Enough of an object to say which of its fields a mutation really changed."""
    content: Dict[str, Any] = dict(_values(obj))
    for field in obj._meta.many_to_many:
        through = field.remote_field.through
        if through._meta.auto_created:
            rows = getattr(obj, field.name).values_list("pk", flat=True)
        else:  # the relationship itself carries data (partner or supporter)
            rows = through.objects.filter(**{field.m2m_field_name(): obj}).values_list(
                field.m2m_reverse_field_name(), "relationship_type"
            )
        content[field.name] = sorted(map(str, rows))
    relations = {field.get_accessor_name() for field in obj._meta.related_objects}
    for name in _ROWS:
        if name in relations:  # AIModel.metadata is a plain JSON field
            rows = getattr(obj, name).all()
            content[name] = sorted(
                str(_values(row, skip=("dataset", "collaborative", "usecase"))) for row in rows
            )
    for name in _ONE_TO_ONE:
        try:
            content[name] = _values(getattr(obj, name), skip=("resource",))
        except (AttributeError, ObjectDoesNotExist):
            pass
    return content


def _changed(before: Dict[str, Any], after: Dict[str, Any]) -> "list[str]":
    names = {name for name in {*before, *after} if before.get(name) != after.get(name)}
    renamed = {"resourceschema_set": "schema", "resourcefiledetails": "file"}
    return sorted(renamed.get(name, name) for name in names)


def _item_of(obj: Any) -> Any:
    return PARTS[type(obj)][1](obj) if type(obj) in PARTS else obj


def _item_type(item: Any) -> str:
    if isinstance(item, Dataset):
        return activity_log.dataset_item_type(item)
    return {
        AIModel: ActivityItemType.AI_MODEL,
        UseCase: ActivityItemType.USE_CASE,
        Collaborative: ActivityItemType.COLLABORATIVE,
        Publication: ActivityItemType.PUBLICATION,
        Event: ActivityItemType.EVENT,
        ResourceChartDetails: ActivityItemType.CHART,
        ResourceChartImage: ActivityItemType.CHART_IMAGE,
        Organization: ActivityItemType.ORGANIZATION,
    }[type(item)]


def _organization_id(item: Any) -> Optional[int]:
    if isinstance(item, Organization):
        return item.pk  # type: ignore[no-any-return]
    if isinstance(item, ResourceChartDetails):
        return item.resource.dataset.organization_id  # type: ignore[no-any-return]
    if isinstance(item, ResourceChartImage):
        return item.dataset.organization_id if item.dataset else None
    return item.organization_id  # type: ignore[no-any-return]


def _name(item: Any) -> str:
    for attribute in ("title", "display_name", "name"):
        if value := getattr(item, attribute, None):
            return str(value)
    return ""


def _is_live(item: Any) -> bool:
    if isinstance(item, AIModel):
        return is_published_ai_model(item)
    return getattr(item, "status", None) == "PUBLISHED"


@dataclass
class Seen:
    """What the log needs of an object, read while it exists."""

    item_type: str
    item_id: Any
    name: str
    organization_id: Optional[int]
    live: bool
    content: Dict[str, Any]


def _see(model: type, pk: Any) -> Optional[Seen]:
    obj = model._default_manager.filter(pk=pk).first()  # type: ignore[attr-defined]
    if obj is None:
        return None
    item = _item_of(obj)
    return Seen(
        _item_type(item),
        item.pk,
        _name(item),
        _organization_id(item),
        _is_live(item),
        _content(obj),
    )


def _argument(args: Dict[str, Any], path: str) -> Any:
    value: Any = args
    for key in path.split("."):
        value = value.get(key) if isinstance(value, dict) else getattr(value, key, None)
    return value


def _result_id(result: Any) -> Any:
    return getattr(getattr(result, "data", result), "id", None)


# ─── One recorder per family of mutations: called before, returns "after" ───

After = Callable[[Any], None]


def _items(rule: Rule, info: Any, args: Dict[str, Any]) -> After:
    pk = _argument(args, rule.path) if rule.path else None
    before = _see(rule.model, pk) if pk is not None else None

    def after(result: Any) -> None:
        user = info.context.user
        if rule.action == Action.DELETE:
            if before:
                gone = before.item_type == ActivityItemType.ORGANIZATION
                activity_log.record(
                    None if gone else before.organization_id,
                    user,
                    rule.action,
                    before.item_type,
                    before.item_id,
                    before.name,
                )
            return
        action, changed = rule.action, []
        # A deleted part (a file, a block) is read back through its item
        now = _see(rule.model, pk if before else _result_id(result))
        if now is None and before is None:
            return
        seen = now or before
        assert seen is not None
        if before is None:
            action = Action.CREATE
        elif rule.part or rule.model in PARTS:
            part = rule.part or PARTS[rule.model][0]
            if rule.part or now is None or now.content != before.content:
                changed = [part]
        elif now:
            changed = _changed(before.content, now.content)
        # updateAiModel and the like publish by writing fields
        if action == Action.EDIT and before and now and before.live != now.live:
            action = Action.PUBLISH if now.live else Action.UNPUBLISH
        if seen.organization_id is None:
            return  # an individual's item
        activity_log.record(
            seen.organization_id,
            user,
            action,
            seen.item_type,
            seen.item_id,
            seen.name,
            changed,
        )

    return after


def _review(action: str, info: Any, args: Dict[str, Any]) -> After:
    def after(result: Any) -> None:
        # The result is the review; the log is about its item
        review = PublishReview.objects.get(pk=result.id)
        item = find_item(review.item_type, review.item_id)
        if item is None:
            return
        who = (review.organization_id, info.context.user)
        what = (_item_type(item), item.pk, _name(item))
        activity_log.record(*who, action, *what)
        if action == Action.APPROVE:
            # The approver published or unpublished it
            done = Action.UNPUBLISH if review.action == ReviewAction.UNPUBLISH else Action.PUBLISH
            activity_log.record(*who, done, *what)

    return after


def _membership(info: Any, args: Dict[str, Any]) -> After:
    organization = info.context.context.get("organization")
    user_id = _argument(args, "input.userId")

    def role() -> Optional[str]:
        return (
            OrganizationMembership.objects.filter(user_id=user_id, organization=organization)
            .values_list("role__name", flat=True)
            .first()
        )

    before = role()

    def after(result: Any) -> None:
        now = role()
        if organization is None or (before is None and now is None):
            return
        action = Action.MEMBER_ROLE
        if before is None:
            action = Action.MEMBER_ADD
        elif now is None:
            action = Action.MEMBER_REMOVE
        member = User.objects.get(pk=user_id)
        activity_log.record(
            organization.id,
            info.context.user,
            action,
            ActivityItemType.MEMBER,
            member.pk,
            activity_log.display_name(member),
            ["role"] if action == Action.MEMBER_ROLE and before != now else [],
        )

    return after


def _recorder(name: str, info: Any, args: Dict[str, Any]) -> Optional[After]:
    if name in RULES:
        return _items(RULES[name], info, args)
    if name in REVIEWS:
        return _review(REVIEWS[name], info, args)
    if name in MEMBERSHIPS:
        return _membership(info, args)
    return None


def _failed(result: Any) -> bool:
    """Mutations report failure by raising, or in one of these shapes."""
    return (
        result is False
        or type(result).__name__ == "OperationInfo"
        or getattr(result, "success", True) is False
        or getattr(result, "data", None) is False
    )


def _safely(step: Callable[[], Any], name: str) -> Any:
    """Logging must never break the mutation. The savepoint keeps a failed
    query from poisoning the request's transaction."""
    try:
        with transaction.atomic():
            return step()
    except Exception:
        logger.exception("org_activity_mutation_failed", mutation=name)
        return None


class ActivityLogExtension(SchemaExtension):
    """Records each successful root mutation field, one at a time."""

    def resolve(self, _next: Callable, root: Any, info: Any, *args: Any, **kwargs: Any) -> Any:
        if (
            info.path.prev is not None
            or info.operation.operation != OperationType.MUTATION
            or not activity_log.enabled()
        ):
            return _next(root, info, *args, **kwargs)
        name = info.field_name
        after = _safely(lambda: _recorder(name, info, kwargs), name)
        result = _next(root, info, *args, **kwargs)
        if after and not _failed(result):
            _safely(lambda: after(result), name)
        return result
