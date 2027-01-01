"""Items of every reviewable type, and the mutations that act on them.

Shared by tests/schema/test_publish_review*.py. Every item is complete enough
to pass its publish checks, so a refusal can only come from a permission rule.
"""

import datetime
import itertools
import types
from typing import Any, Optional

from django.core.files.uploadedfile import SimpleUploadedFile
from graphql import get_named_type, is_object_type, is_union_type
from strawberry.types import ExecutionResult

from api.models import (
    SDG,
    AccessModel,
    AIModel,
    AIModelVersion,
    Collaborative,
    Dataset,
    Event,
    Geography,
    ModelEndpoint,
    Publication,
    PublicationBlock,
    PublishReview,
    Resource,
    ResourceChartDetails,
    ResourceChartImage,
    ResourceType,
    Sector,
    Tag,
    UseCase,
    UseCaseDashboard,
    VersionProvider,
)
from api.schema.schema import schema
from api.utils.enums import ReviewItemType
from authorization.models import OrganizationMembership, Role, User
from tests.kit import error_messages, run_graphql

KINDS = [
    "dataset",
    "prompt",
    "ai_model",
    "use_case",
    "collaborative",
    "publication",
    "event",
    "chart",
    "chart_image",
]
ITEM_TYPE = {kind: ReviewItemType[kind.upper()] for kind in KINDS if kind != "prompt"}
ITEM_TYPE["prompt"] = ReviewItemType.DATASET
EMBED = "https://lu.ma/embed/event/evt-review/simple"

_serial = itertools.count(1)


def add_publishers(people: Any) -> Any:
    """Add to `people`: an owner, and a "manager" who may change and delete but
    not publish (the strongest role that still goes through review)."""
    for name, flags in (
        ("owner", {"can_add": True, "can_change": True, "can_delete": True}),
        ("manager", {"can_add": True, "can_change": True, "can_delete": True}),
    ):
        role = Role.objects.create(name=name, can_view=True, **flags)
        user = User.objects.create(
            username=f"org_{name}", email=f"org_{name}@example.org", keycloak_id=f"org_{name}"
        )
        OrganizationMembership.objects.create(user=user, organization=people.org, role=role)
        setattr(people, f"org_{name}", user)
    return people


def _sector() -> Sector:
    return Sector.objects.get_or_create(name="Health", defaults={"slug": "health"})[0]


def _sdg() -> SDG:
    return SDG.objects.get_or_create(code="SDG3", defaults={"name": "Health", "slug": "sdg3"})[0]


def _resource_type() -> ResourceType:
    return ResourceType.objects.get_or_create(name="Report")[0]


def _geography() -> Geography:
    return Geography.objects.get_or_create(name="India", defaults={"type": "COUNTRY"})[0]


def _dataset(user: Any, org: Any, status: str = "DRAFT", **fields: Any) -> Dataset:
    dataset = Dataset.objects.create(
        title=f"ds {next(_serial)}",
        description="d",
        license="CC_BY_4_0_ATTRIBUTION",
        user=user,
        organization=org,
        status=status,
        **fields,
    )
    dataset.sectors.add(_sector())
    dataset.tags.add(Tag.objects.get_or_create(value="review")[0])
    Resource.objects.create(name="a.csv", dataset=dataset)
    return dataset


def make(kind: str, user: Any, org: Any, live: bool = False) -> Any:
    """A complete item of this kind, created by `user`, draft unless `live`."""
    status = "PUBLISHED" if live else "DRAFT"
    n = next(_serial)
    if kind in ("dataset", "prompt"):
        fields = {"dataset_type": "PROMPT"} if kind == "prompt" else {}
        return _dataset(user, org, status, **fields)
    if kind == "ai_model":
        return AIModel.objects.create(
            name=f"model-{n}",
            display_name=f"model {n}",
            description="d",
            model_type="TEXT_GENERATION",
            user=user,
            organization=org,
            status="ACTIVE" if live else "REGISTERED",
            is_public=live,
            is_active=live,
        )
    if kind == "use_case":
        item = UseCase.objects.create(
            title=f"uc {n}", summary="<p>s</p>", user=user, organization=org, status=status
        )
        UseCase.objects.filter(pk=item.pk).update(logo="logos/uc.png")
        item.sectors.add(_sector())
        item.sdgs.add(_sdg())
        item.datasets.add(_dataset(user, org, "PUBLISHED"))
        item.refresh_from_db()
        return item
    if kind == "collaborative":
        item = Collaborative.objects.create(
            title=f"co {n}", summary="<p>s</p>", user=user, organization=org, status=status
        )
        item.sectors.add(_sector())
        item.sdgs.add(_sdg())
        item.datasets.add(_dataset(user, org, "PUBLISHED"))
        return item
    if kind == "publication":
        item = Publication.objects.create(
            title=f"pub {n}",
            description="d",
            publication_date=datetime.date(2024, 1, 1),
            license="CC_BY_4_0_ATTRIBUTION",
            resource_type=_resource_type(),
            user=user,
            organization=org,
            status=status,
        )
        item.contributors.add(user)
        item.sectors.add(_sector())
        item.geographies.add(_geography())
        return item
    if kind == "event":
        return Event.objects.create(
            name=f"event {n}",
            location="Pune",
            start_date=datetime.date(2030, 1, 1),
            end_date=datetime.date(2030, 1, 2),
            luma_embed={"src": EMBED},
            user=user,
            organization=org,
            status=status,
        )
    parent = _dataset(user, org)
    if kind == "chart":
        return ResourceChartDetails.objects.create(
            name=f"chart {n}", resource=parent.resources.first(), status=status
        )
    assert kind == "chart_image", kind
    return ResourceChartImage.objects.create(name=f"image {n}", dataset=parent, status=status)


def org_of(item: Any) -> Any:
    if isinstance(item, ResourceChartDetails):
        return item.resource.dataset.organization
    if isinstance(item, ResourceChartImage):
        return item.dataset.organization
    return item.organization


def set_pending(kind: str, item: Any, user: Any) -> PublishReview:
    return PublishReview.objects.create(
        item_type=ITEM_TYPE[kind],
        item_id=str(item.pk),
        organization=org_of(item),
        submitted_by=user,
    )


def is_published(item: Any) -> bool:
    item.refresh_from_db()
    if isinstance(item, AIModel):
        return item.is_public and item.is_active and item.status == "ACTIVE"
    return item.status == "PUBLISHED"


def name_of(item: Any) -> str:
    item.refresh_from_db()
    if isinstance(item, AIModel):
        return item.display_name
    return getattr(item, "title", None) or item.name


# ─── Mutations ────────────────────────────────────────────────────────────────

# The main publish / unpublish / edit / delete mutation of each kind
ACTIONS = {
    "dataset": {
        "publish": 'publishDataset(datasetId: "{id}")',
        "unpublish": 'unPublishDataset(datasetId: "{id}")',
        "edit": 'updateDataset(updateDatasetInput: {{dataset: "{id}", title: "changed"}})',
        "delete": 'deleteDataset(datasetId: "{id}")',
    },
    "ai_model": {
        "publish": "updateAiModel(input: {{id: {id}, status: ACTIVE, isPublic: true, isActive: true}})",
        "unpublish": "updateAiModel(input: {{id: {id}, status: REGISTERED, isPublic: false, isActive: false}})",
        "edit": 'updateAiModel(input: {{id: {id}, displayName: "changed"}})',
        "delete": "deleteAiModel(modelId: {id})",
    },
    "use_case": {
        "publish": 'publishUseCase(useCaseId: "{id}")',
        "unpublish": 'unpublishUseCase(useCaseId: "{id}")',
        "edit": 'updateUseCase(data: {{id: "{id}", title: "changed"}})',
        "delete": 'deleteUseCase(useCaseId: "{id}")',
    },
    "collaborative": {
        "publish": 'publishCollaborative(collaborativeId: "{id}")',
        "unpublish": 'unpublishCollaborative(collaborativeId: "{id}")',
        "edit": 'updateCollaborative(data: {{id: "{id}", title: "changed"}})',
        "delete": 'deleteCollaborative(collaborativeId: "{id}")',
    },
    "publication": {
        "publish": 'publishPublication(publicationId: "{id}")',
        "unpublish": 'unpublishPublication(publicationId: "{id}")',
        "edit": 'updatePublication(input: {{id: "{id}", title: "changed"}})',
        "delete": 'deletePublication(publicationId: "{id}")',
    },
    "event": {
        "publish": 'publishEvent(eventId: "{id}")',
        "unpublish": 'unpublishEvent(eventId: "{id}")',
        "edit": 'updateEvent(input: {{id: "{id}", name: "changed"}})',
        "delete": 'deleteEvent(eventId: "{id}")',
    },
    "chart": {
        "publish": 'publishResourceChart(chartId: "{id}")',
        "unpublish": 'unpublishResourceChart(chartId: "{id}")',
        "edit": 'editResourceChart(chartInput: {{chartId: "{id}", resource: "{resource}", name: "changed"}})',
        "delete": 'deleteResourceChart(chartId: "{id}")',
    },
    "chart_image": {
        "publish": 'publishResourceChartImage(resourceChartImageId: "{id}")',
        "unpublish": 'unpublishResourceChartImage(resourceChartImageId: "{id}")',
        "edit": 'updateResourceChartImage(input: {{id: "{id}", dataset: "{dataset}", name: "changed"}})',
        "delete": 'deleteResourceChartImage(resourceChartImageId: "{id}")',
    },
}
ACTIONS["prompt"] = ACTIONS["dataset"]


def _selection(mutation: str) -> str:
    """A selection that shows a refusal in whatever shape the mutation uses."""
    returned = get_named_type(schema._schema.mutation_type.fields[mutation].type)
    if is_union_type(returned):
        return "{ __typename ... on OperationInfo { messages { message } } }"
    if not is_object_type(returned):
        return ""
    if "success" in returned.fields:
        return "{ success errors { nonFieldErrors fieldErrors { field messages } } }"
    return "{ __typename }"


def call(
    mutation: str, user: Any, org: Any, variables: Optional[dict] = None, types_: str = ""
) -> ExecutionResult:
    """Run one mutation given as `name(arguments)`."""
    name = mutation.split("(")[0]
    head = f"mutation({types_})" if types_ else "mutation"
    return run_graphql(
        f"{head} {{ {mutation} {_selection(name)} }}", user, org, **(variables or {})
    )


def act(kind: str, action: str, item: Any, user: Any) -> ExecutionResult:
    template = ACTIONS[kind][action]
    ids = {"id": item.pk}
    if kind == "chart":
        ids["resource"] = item.resource_id
    if kind == "chart_image":
        ids["dataset"] = item.dataset_id
    return call(template.format(**ids), user, org_of(item))


def went_through(result: ExecutionResult) -> bool:
    return not error_messages(result) and False not in (result.data or {}).values()


# ─── Every mutation that changes an item ──────────────────────────────────────


def children(kind: str, item: Any, user: Any) -> types.SimpleNamespace:
    """The sub-objects the item's other mutations need."""
    c = types.SimpleNamespace(id=item.pk, org=org_of(item).pk, user=user.pk)
    if kind in ("dataset", "prompt"):
        c.resource = item.resources.first().pk
        c.access_model = AccessModel.objects.create(name="am", dataset=item).pk
    if kind == "ai_model":
        c.endpoint = ModelEndpoint.objects.create(model=item, url="https://example.org/e").pk
        version = AIModelVersion.objects.create(ai_model=item, version="1")
        c.version = version.pk
        c.provider = VersionProvider.objects.create(version=version, provider="CUSTOM").pk
    if kind in ("use_case", "collaborative"):
        c.dataset = _dataset(user, org_of(item), "PUBLISHED").pk
        c.publication = make("publication", user, org_of(item), live=True).pk
        c.use_case = make("use_case", user, org_of(item), live=True).pk
        c.event = make("event", user, org_of(item), live=True).pk
    if kind == "use_case":
        c.dashboard = UseCaseDashboard.objects.create(usecase=item, name="d", link="").pk
    if kind == "publication":
        c.block = PublicationBlock.objects.create(
            publication=item, block_type="YOUTUBE", youtube_url="https://youtu.be/dQw4w9WgXcQ"
        ).pk
    if kind == "chart":
        c.resource = item.resource_id
    if kind == "chart_image":
        c.dataset = item.dataset_id
    return c


def upload() -> SimpleUploadedFile:
    return SimpleUploadedFile("a.csv", b"a,b\n1,2\n", content_type="text/csv")


# mutation name -> (kind whose item it changes, arguments)
GUARDED = {
    # datasets, their files, access models and prompt details
    "publishDataset": ("dataset", 'datasetId: "{c.id}"'),
    "unPublishDataset": ("dataset", 'datasetId: "{c.id}"'),
    "deleteDataset": ("dataset", 'datasetId: "{c.id}"'),
    "updateDataset": ("dataset", 'updateDatasetInput: {{dataset: "{c.id}", title: "x"}}'),
    "addUpdateDatasetMetadata": (
        "dataset",
        'updateMetadataInput: {{dataset: "{c.id}", metadata: []}}',
    ),
    "updatePromptMetadata": ("prompt", 'updateInput: {{dataset: "{c.id}"}}'),
    "updatePromptResource": ("prompt", 'updateInput: {{resource: "{c.resource}"}}'),
    "createFileResource": ("dataset", 'fileResourceInput: {{dataset: "{c.id}"}}'),
    "createFileResources": ("dataset", 'fileResourceInput: {{dataset: "{c.id}", files: [$file]}}'),
    "updateFileResource": (
        "dataset",
        'fileResourceInput: {{id: "{c.resource}", previewEnabled: false}}',
    ),
    "updateFileResourceSchema": (
        "dataset",
        'schemaUpdateInput: {{resource: "{c.resource}", updates: []}}',
    ),
    "resetFileResourceSchema": ("dataset", 'resourceId: "{c.resource}"'),
    "createMajorVersion": ("dataset", 'input: {{resourceId: "{c.resource}", description: "x"}}'),
    "deleteFileResource": ("dataset", 'resourceId: "{c.resource}"'),
    "createAccessModel": (
        "dataset",
        'accessModelInput: {{dataset: "{c.id}", name: "x", description: null, type: PUBLIC, resources: []}}',
    ),
    "editAccessModel": (
        "dataset",
        'accessModelInput: {{accessModelId: "{c.access_model}", dataset: "{c.id}", name: "x", '
        "description: null, type: null, resources: null}}",
    ),
    "deleteAccessModel": ("dataset", 'accessModelId: "{c.access_model}"'),
    # AI models
    "updateAiModel": ("ai_model", 'input: {{id: {c.id}, displayName: "x"}}'),
    "deleteAiModel": ("ai_model", "modelId: {c.id}"),
    "createModelEndpoint": (
        "ai_model",
        'input: {{modelId: {c.id}, url: "https://example.org/x"}}',
    ),
    "updateModelEndpoint": ("ai_model", "input: {{id: {c.endpoint}}}"),
    "deleteModelEndpoint": ("ai_model", "endpointId: {c.endpoint}"),
    "createAiModelVersion": ("ai_model", 'input: {{modelId: {c.id}, version: "2"}}'),
    "updateAiModelVersion": ("ai_model", "input: {{id: {c.version}}}"),
    "deleteAiModelVersion": ("ai_model", "versionId: {c.version}"),
    "publishAiModelVersion": ("ai_model", "versionId: {c.version}"),
    "createVersionProvider": ("ai_model", "input: {{versionId: {c.version}, provider: CUSTOM}}"),
    "updateVersionProvider": ("ai_model", "input: {{id: {c.provider}}}"),
    "deleteVersionProvider": ("ai_model", "providerId: {c.provider}"),
    "setPrimaryProvider": ("ai_model", "providerId: {c.provider}"),
    # use cases
    "publishUseCase": ("use_case", 'useCaseId: "{c.id}"'),
    "unpublishUseCase": ("use_case", 'useCaseId: "{c.id}"'),
    "deleteUseCase": ("use_case", 'useCaseId: "{c.id}"'),
    "updateUseCase": ("use_case", 'data: {{id: "{c.id}", title: "x"}}'),
    "addUpdateUsecaseMetadata": (
        "use_case",
        'updateMetadataInput: {{id: "{c.id}", metadata: [], tags: null, sectors: []}}',
    ),
    "addDatasetToUseCase": ("use_case", 'useCaseId: "{c.id}", datasetId: "{c.dataset}"'),
    "removeDatasetFromUseCase": ("use_case", 'useCaseId: "{c.id}", datasetId: "{c.dataset}"'),
    "updateUsecaseDatasets": ("use_case", 'useCaseId: "{c.id}", datasetIds: []'),
    "addPublicationToUseCase": (
        "use_case",
        'useCaseId: "{c.id}", publicationId: "{c.publication}"',
    ),
    "removePublicationFromUseCase": (
        "use_case",
        'useCaseId: "{c.id}", publicationId: "{c.publication}"',
    ),
    "updateUsecasePublications": ("use_case", 'useCaseId: "{c.id}", publicationIds: []'),
    "addContributorToUseCase": ("use_case", 'useCaseId: "{c.id}", userId: "{c.user}"'),
    "removeContributorFromUseCase": ("use_case", 'useCaseId: "{c.id}", userId: "{c.user}"'),
    "updateUsecaseContributors": ("use_case", 'useCaseId: "{c.id}", userIds: []'),
    "addSupportingOrganizationToUseCase": (
        "use_case",
        'useCaseId: "{c.id}", organizationId: "{c.org}"',
    ),
    "removeSupportingOrganizationFromUseCase": (
        "use_case",
        'useCaseId: "{c.id}", organizationId: "{c.org}"',
    ),
    "addPartnerOrganizationToUseCase": (
        "use_case",
        'useCaseId: "{c.id}", organizationId: "{c.org}"',
    ),
    "removePartnerOrganizationFromUseCase": (
        "use_case",
        'useCaseId: "{c.id}", organizationId: "{c.org}"',
    ),
    "updateUsecaseOrganizationRelationships": (
        "use_case",
        'useCaseId: "{c.id}", supporterOrganizationIds: [], partnerOrganizationIds: []',
    ),
    "addUsecaseDashboard": ("use_case", 'usecaseId: {c.id}, name: "x"'),
    "addUsecaseDashboards": ("use_case", "input: {{usecaseId: {c.id}, dashboards: []}}"),
    "updateUsecaseDashboard": ("use_case", 'id: "{c.dashboard}", name: "x"'),
    "deleteUsecaseDashboard": ("use_case", "id: {c.dashboard}"),
    # collaboratives
    "publishCollaborative": ("collaborative", 'collaborativeId: "{c.id}"'),
    "unpublishCollaborative": ("collaborative", 'collaborativeId: "{c.id}"'),
    "deleteCollaborative": ("collaborative", 'collaborativeId: "{c.id}"'),
    "updateCollaborative": ("collaborative", 'data: {{id: "{c.id}", title: "x"}}'),
    "addUpdateCollaborativeMetadata": (
        "collaborative",
        'updateMetadataInput: {{id: "{c.id}", metadata: [], tags: null, sectors: [], '
        "sdgs: null, geographies: null}}",
    ),
    "addDatasetToCollaborative": (
        "collaborative",
        'collaborativeId: "{c.id}", datasetId: "{c.dataset}"',
    ),
    "removeDatasetFromCollaborative": (
        "collaborative",
        'collaborativeId: "{c.id}", datasetId: "{c.dataset}"',
    ),
    "updateCollaborativeDatasets": ("collaborative", 'collaborativeId: "{c.id}", datasetIds: []'),
    "addUsecaseToCollaborative": (
        "collaborative",
        'collaborativeId: "{c.id}", usecaseId: "{c.use_case}"',
    ),
    "removeUsecaseFromCollaborative": (
        "collaborative",
        'collaborativeId: "{c.id}", usecaseId: "{c.use_case}"',
    ),
    "updateCollaborativeUseCases": ("collaborative", 'collaborativeId: "{c.id}", useCaseIds: []'),
    "addPublicationToCollaborative": (
        "collaborative",
        'collaborativeId: "{c.id}", publicationId: "{c.publication}"',
    ),
    "removePublicationFromCollaborative": (
        "collaborative",
        'collaborativeId: "{c.id}", publicationId: "{c.publication}"',
    ),
    "updateCollaborativePublications": (
        "collaborative",
        'collaborativeId: "{c.id}", publicationIds: []',
    ),
    "addEventToCollaborative": ("collaborative", 'collaborativeId: "{c.id}", eventId: "{c.event}"'),
    "removeEventFromCollaborative": (
        "collaborative",
        'collaborativeId: "{c.id}", eventId: "{c.event}"',
    ),
    "addContributorToCollaborative": (
        "collaborative",
        'collaborativeId: "{c.id}", userId: "{c.user}"',
    ),
    "removeContributorFromCollaborative": (
        "collaborative",
        'collaborativeId: "{c.id}", userId: "{c.user}"',
    ),
    "updateCollaborativeContributors": (
        "collaborative",
        'collaborativeId: "{c.id}", userIds: []',
    ),
    "addSupportingOrganizationToCollaborative": (
        "collaborative",
        'collaborativeId: "{c.id}", organizationId: "{c.org}"',
    ),
    "removeSupportingOrganizationFromCollaborative": (
        "collaborative",
        'collaborativeId: "{c.id}", organizationId: "{c.org}"',
    ),
    "addPartnerOrganizationToCollaborative": (
        "collaborative",
        'collaborativeId: "{c.id}", organizationId: "{c.org}"',
    ),
    "removePartnerOrganizationFromCollaborative": (
        "collaborative",
        'collaborativeId: "{c.id}", organizationId: "{c.org}"',
    ),
    "updateCollaborativeOrganizationRelationships": (
        "collaborative",
        'collaborativeId: "{c.id}", supporterOrganizationIds: [], partnerOrganizationIds: []',
    ),
    # publications and events
    "publishPublication": ("publication", 'publicationId: "{c.id}"'),
    "unpublishPublication": ("publication", 'publicationId: "{c.id}"'),
    "deletePublication": ("publication", 'publicationId: "{c.id}"'),
    "updatePublication": ("publication", 'input: {{id: "{c.id}", title: "x"}}'),
    "addPublicationFileBlock": ("publication", 'publicationId: "{c.id}", file: $file'),
    "addPublicationYoutubeBlock": (
        "publication",
        'publicationId: "{c.id}", youtubeUrl: "https://youtu.be/dQw4w9WgXcQ"',
    ),
    "replacePublicationBlockFile": ("publication", 'blockId: "{c.block}", file: $file'),
    "updatePublicationBlock": ("publication", 'blockId: "{c.block}", title: "x"'),
    "removePublicationBlock": ("publication", 'blockId: "{c.block}"'),
    "reorderPublicationBlocks": ("publication", 'publicationId: "{c.id}", blockIds: ["{c.block}"]'),
    "publishEvent": ("event", 'eventId: "{c.id}"'),
    "unpublishEvent": ("event", 'eventId: "{c.id}"'),
    "deleteEvent": ("event", 'eventId: "{c.id}"'),
    "updateEvent": ("event", 'input: {{id: "{c.id}", name: "x"}}'),
    # charts and chart images
    "publishResourceChart": ("chart", 'chartId: "{c.id}"'),
    "unpublishResourceChart": ("chart", 'chartId: "{c.id}"'),
    "deleteResourceChart": ("chart", 'chartId: "{c.id}"'),
    "editResourceChart": (
        "chart",
        'chartInput: {{chartId: "{c.id}", resource: "{c.resource}", name: "x"}}',
    ),
    "createResourceChart": (
        "chart",
        'chartInput: {{chartId: "{c.id}", resource: "{c.resource}", name: "x"}}',
    ),
    "publishResourceChartImage": ("chart_image", 'resourceChartImageId: "{c.id}"'),
    "unpublishResourceChartImage": ("chart_image", 'resourceChartImageId: "{c.id}"'),
    "deleteResourceChartImage": ("chart_image", 'resourceChartImageId: "{c.id}"'),
    "updateResourceChartImage": (
        "chart_image",
        'input: {{id: "{c.id}", dataset: "{c.dataset}", name: "x"}}',
    ),
}

# Mutations that cannot publish or change a reviewable item, and why
EXEMPT = {
    # Creating: always a new draft (AI models: never with a published status)
    "addDataset",
    "importPlatformDataset",
    "addUseCase",
    "createUseCase",
    "addCollaborative",
    "createCollaborative",
    "createPublication",
    "createEvent",
    "createAiModel",
    # A new chart starts as a draft and follows its own state, even on a published dataset
    "addResourceChart",
    "addResourceChartImage",
    "createResourceChartImage",
    # A dataset grant: publishing an organisation item ignores it
    "assignDatasetPermission",
    # Memberships decide who publishes. Only the organisation's admins may call
    # these (HasOrganizationAdminRole, for the header organisation), checked in
    # test_publish_review_guards.py
    "assignOrganizationRole",
    "addUserToOrganization",
    "removeUserFromOrganization",
    # Not one of the reviewed types
    "createOrganization",
    "updateOrganization",
    "deleteOrganization",
    "updateUser",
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
    "requestAssetUpload",
    "confirmAssetUpload",
    "deleteAssets",
    # The review calls themselves (test_publish_review.py)
    "submitForReview",
    "requestUnpublish",
    "withdrawReview",
    "approveReview",
    "sendBackReview",
}
