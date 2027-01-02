# mypy: disable-error-code=union-attr
# mypy: disable-error-code=valid-type
import datetime
import uuid
from typing import Any, List, Optional, Union

import strawberry
import strawberry_django
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Count, Q, QuerySet
from strawberry.permission import BasePermission
from strawberry.types import Info
from strawberry_django.pagination import OffsetPaginationInput

from api.models import (
    Dataset,
    Geography,
    Metadata,
    Organization,
    PromptDataset,
    Resource,
    ResourceChartDetails,
    ResourceChartImage,
    Sector,
    UseCase,
)
from api.models.Dataset import Tag
from api.models.DatasetMetadata import DatasetMetadata
from api.schema.base_mutation import (
    BaseMutation,
    GraphQLValidationError,
    MutationResponse,
)
from api.schema.extensions import TrackActivity, TrackModelActivity
from api.services import publishing
from api.types.type_dataset import (
    DatasetFilter,
    DatasetOrder,
    DatasetResponse,
    DatasetStatusCount,
    TypeDataset,
)
from api.types.type_organization import TypeOrganization
from api.types.type_prompt_metadata import TypePromptDataset, prompt_task_type_enum
from api.types.type_resource import TypeResource
from api.types.type_resource_chart import TypeResourceChart
from api.types.type_resource_chart_image import TypeResourceChartImage
from api.utils.dataset_access import (
    ChangeDatasetPartPermission,
    can_change_dataset,
    can_delete_dataset,
    log_access_denied,
    visible_charts_q,
)
from api.utils.enums import (
    DatasetAccessType,
    DatasetLicense,
    DatasetStatus,
    DatasetType,
    PromptDomain,
    PromptFormat,
    PromptPurpose,
    PromptTaskType,
    UseCaseStatus,
)
from api.utils.graphql_telemetry import trace_resolver
from api.utils.input_checks import choice_error, range_error, too_long_error
from api.utils.organization_access import can_list_organization
from api.utils.public_links import parse_public_id
from api.utils.publish_access import require_no_pending_chart, require_unlocked
from api.utils.qs_utils import (
    FilterSpec,
    SortSpec,
    get_pagination_window,
    status_counts,
)
from authorization.models import DatasetPermission, OrganizationMembership, Role, User
from authorization.permissions import (
    DatasetPermissionGraphQL,
    HasOrganizationRoleGraphQL,
    PublishDatasetPermission,
)
from authorization.types import TypeUser

DatasetAccessTypeENUM = strawberry.enum(DatasetAccessType)  # type: ignore
DatasetLicenseENUM = strawberry.enum(DatasetLicense)  # type: ignore
DatasetTypeENUM = strawberry.enum(DatasetType)  # type: ignore
PromptTaskTypeENUM = strawberry.enum(PromptTaskType)  # type: ignore
PromptFormatENUM = strawberry.enum(PromptFormat)  # type: ignore
PromptPurposeENUM = strawberry.enum(PromptPurpose)  # type: ignore


def _find_dataset(dataset_id: Optional[uuid.UUID], public_id: Optional[str]) -> Optional[Dataset]:
    """The dataset for a UUID or a public link part, or None if there is none."""
    if dataset_id:
        return Dataset.objects.filter(id=dataset_id).first()
    parsed = parse_public_id(public_id)
    return Dataset.objects.filter(public_id=parsed).first() if parsed else None


# Create permission classes dynamically with different operations
class ViewDatasetPermission(DatasetPermissionGraphQL):
    def __init__(self) -> None:
        super().__init__(operation="view")


class ChangeDatasetPermission(DatasetPermissionGraphQL):
    def __init__(self) -> None:
        super().__init__(operation="change")


class DeleteDatasetPermission(BasePermission):
    """Deleting needs delete rights on the dataset named by `dataset_id`.

    The organisation is the dataset's own, never the request header. A missing ID
    is refused like a forbidden one, so the answer does not reveal whether it exists.
    """

    message = "You don't have permission to delete this dataset"

    def has_permission(self, source: Any, info: Info, **kwargs: Any) -> bool:
        user = getattr(info.context, "user", None)
        if not user or not user.is_authenticated:
            return log_access_denied(info, user, "not_signed_in")
        dataset_id = kwargs.get("dataset_id")
        dataset = Dataset.objects.filter(id=dataset_id).first() if dataset_id else None
        if dataset is None:
            return log_access_denied(info, user, "target_not_found")
        if not can_delete_dataset(user, dataset):
            return log_access_denied(info, user, "not_allowed", dataset)
        require_unlocked(user, dataset)
        require_no_pending_chart(user, dataset)
        return True


# Create organization permission class for 'add' operation
class AddOrganizationPermission(HasOrganizationRoleGraphQL):
    def __init__(self) -> None:
        super().__init__(operation="add")


from authorization.graphql_permissions import IsAuthenticated
from authorization.permissions import CreateDatasetPermission, UserDatasetPermission


class AllowPublishedDatasets(BasePermission):
    """Permission class that allows access to published datasets for non-authenticated users."""

    message = "You need to be authenticated to access non-published datasets"

    def has_permission(self, source: Any, info: Info, **kwargs: Any) -> bool:
        request = info.context

        # For queries/mutations that don't have a source yet (e.g., getting a dataset by ID)
        if source is None:
            dataset_id = kwargs.get("dataset_id")
            public_id = kwargs.get("public_id")
            if dataset_id or public_id:
                dataset = _find_dataset(dataset_id, public_id)
                # Allow access to published datasets for everyone
                if dataset is not None and dataset.status == DatasetStatus.PUBLISHED.value:
                    return True

                # For non-published datasets, require authentication
                user = request.user
                if not user.is_authenticated:
                    return False
                if dataset is None:
                    return True  # the resolver returns null for a missing dataset
                if user.is_superuser:
                    return True
                dataset_perm = DatasetPermission.objects.filter(user=user, dataset=dataset).first()
                if dataset_perm:
                    return dataset_perm.role.can_view
                org_perm = OrganizationMembership.objects.filter(
                    user=user, organization=dataset.organization
                ).first()
                if org_perm:
                    return org_perm.role.can_view
                return False

        # For queries/mutations that have a source (e.g., accessing a dataset object)
        if hasattr(source, "status"):
            # Allow access to published datasets for everyone
            if source.status == DatasetStatus.PUBLISHED.value:
                return True

        # For non-published datasets, require authentication
        return hasattr(request, "user") and request.user.is_authenticated


class ChartDataPermission(BasePermission):
    """Permission class specifically for accessing chart data.
    Allows anonymous access to published datasets and checks permissions for non-published datasets.
    """

    message = "You don't have permission to access this dataset's chart data"

    def has_permission(self, source: Any, info: Info, **kwargs: Any) -> bool:
        request = info.context
        dataset_id = kwargs.get("dataset_id")

        try:
            organization = info.context.context.get("organization")
            user = request.user
            # Superusers have access to everything
            if user.is_superuser:
                return True
            if dataset_id:
                dataset = Dataset.objects.get(id=dataset_id)
                # Allow access to published datasets for everyone
                if dataset.status == DatasetStatus.PUBLISHED.value:
                    return True
                if not user or not user.is_authenticated:
                    return False
                # Check if user owns the dataset
                if dataset.user and dataset.user == user:
                    return True
                # Check if user has specific dataset permissions
                dataset_perm = DatasetPermission.objects.filter(user=user, dataset=dataset).first()
                if dataset_perm:
                    return dataset_perm.role.can_view
                return False

            # For  all datasets' charts, require authentication
            if not user or not user.is_authenticated:
                return False
            # If no organization is provided, allow access to authenticated users for individual charts
            if not organization:
                return bool(user.is_authenticated)
            # Check if user is a member of the dataset's organization
            org_member = OrganizationMembership.objects.filter(
                user=user, organization=organization
            ).first()
            if org_member:
                return org_member.role.can_view
            return False

        except Dataset.DoesNotExist:
            return False


class UpdateDatasetPermission(BasePermission):
    """Permission class for updating dataset basic information.
    Checks if the user has permission to update the dataset.
    """

    message = "You don't have permission to update this dataset"

    def has_permission(self, source: Any, info: Info, **kwargs: Any) -> bool:
        request = info.context
        user = request.user

        # Check if user is authenticated
        if not user or not user.is_authenticated:
            return False

        # Superusers have access to everything
        if user.is_superuser:
            return True

        # Get the dataset ID from the input
        update_dataset_input = kwargs.get("update_dataset_input")
        if not update_dataset_input:
            update_dataset_input = kwargs.get("update_metadata_input")
        if not update_dataset_input:
            update_dataset_input = kwargs.get("update_input")
        if not update_dataset_input or not hasattr(update_dataset_input, "dataset"):
            return False

        dataset = Dataset.objects.filter(id=update_dataset_input.dataset).first()
        if not dataset or not can_change_dataset(user, dataset):
            return False
        require_unlocked(user, dataset)
        return True


class ChangePromptResourcePermission(ChangeDatasetPartPermission):
    """Prompt details of a file need edit rights on the file's dataset."""

    message = "You don't have permission to update this dataset"

    def datasets(self, kwargs: Any) -> Optional[list]:
        resource_id = getattr(kwargs.get("update_input"), "resource", None)
        resource = (
            Resource.objects.select_related("dataset").filter(id=resource_id).first()
            if resource_id
            else None
        )
        return [resource.dataset] if resource else None


@strawberry.input
class DSMetadataItemType:
    id: str
    value: str


@strawberry.input
class UpdateMetadataInput:
    dataset: uuid.UUID
    metadata: List[DSMetadataItemType]
    description: Optional[str] = None
    tags: Optional[List[str]] = None
    sectors: Optional[List[uuid.UUID]] = None
    geographies: Optional[List[int]] = None
    # No defaults: an omitted field must keep the stored value (#291).
    access_type: Optional[DatasetAccessTypeENUM] = None
    license: Optional[DatasetLicenseENUM] = None


@strawberry.input
class UpdateDatasetInput:
    dataset: uuid.UUID
    title: Optional[str] = None
    description: Optional[str] = None
    tags: Optional[List[str]] = None
    # No defaults: an omitted field must keep the stored value (#291).
    access_type: Optional[DatasetAccessTypeENUM] = None
    license: Optional[DatasetLicenseENUM] = None


@strawberry.input
class CreateDatasetInput:
    """Input for creating a new dataset with optional type specification."""

    dataset_type: Optional[DatasetTypeENUM] = DatasetTypeENUM.DATA


@strawberry.input
class PromptMetadataInput:
    """Input for prompt-specific metadata."""

    task_type: Optional[PromptTaskTypeENUM] = None
    target_languages: Optional[List[str]] = None
    domain: Optional[str] = None
    target_model_types: Optional[List[str]] = None
    prompt_format: Optional[str] = None
    has_system_prompt: Optional[bool] = False
    has_example_responses: Optional[bool] = False
    avg_prompt_length: Optional[int] = None
    prompt_count: Optional[int] = None
    evaluation_criteria: Optional[strawberry.scalars.JSON] = None
    purpose: Optional[PromptPurposeENUM] = None


@strawberry.input
class UpdatePromptMetadataInput:
    """Input for updating prompt-specific metadata (dataset-level fields)."""

    dataset: uuid.UUID
    task_type: Optional[PromptTaskTypeENUM] = None
    target_languages: Optional[List[str]] = None
    domain: Optional[str] = None
    target_model_types: Optional[List[str]] = None
    evaluation_criteria: Optional[strawberry.scalars.JSON] = None
    purpose: Optional[PromptPurposeENUM] = None


@strawberry.input
class UpdatePromptResourceInput:
    """Input for updating prompt-specific resource metadata (file-level fields)."""

    resource: uuid.UUID
    prompt_format: Optional[str] = None
    has_system_prompt: Optional[bool] = None
    has_example_responses: Optional[bool] = None
    avg_prompt_length: Optional[int] = None
    prompt_count: Optional[int] = None


@trace_resolver(name="add_update_dataset_metadata", attributes={"component": "dataset"})
def _add_update_dataset_metadata(
    dataset: Dataset, metadata_input: List[DSMetadataItemType]
) -> None:
    if not metadata_input:
        return
    _delete_existing_metadata(dataset)
    for metadata_input_item in metadata_input:
        try:
            metadata_field = Metadata.objects.get(id=metadata_input_item.id)
            if not metadata_field.enabled:
                _delete_existing_metadata(dataset)
                raise ValueError(f"Metadata with ID {metadata_input_item.id} is not enabled.")
            ds_metadata = DatasetMetadata(
                dataset=dataset,
                metadata_item=metadata_field,
                value=metadata_input_item.value,
            )
            ds_metadata.save()
        except Metadata.DoesNotExist as e:
            _delete_existing_metadata(dataset)
            raise ValueError(f"Metadata with ID {metadata_input_item.id} does not exist.")


def _tag_length_error(tags: Optional[List[str]]) -> Optional[str]:
    """Message for tags the tag table cannot store, checked before anything is saved.

    Postgres would reject them mid-update with its own error text (#291).
    """
    max_length = Tag._meta.get_field("value").max_length or 0
    if any(len(tag) > max_length for tag in tags or []):
        return f"Tags cannot exceed {max_length} characters."
    return None


@trace_resolver(name="update_dataset_tags", attributes={"component": "dataset"})
def _update_dataset_tags(dataset: Dataset, tags: Optional[List[str]]) -> None:
    if tags is None:
        return
    dataset.tags.clear()
    for tag in tags:
        dataset.tags.add(Tag.objects.get_or_create(defaults={"value": tag}, value__iexact=tag)[0])
    dataset.save()


@trace_resolver(name="delete_existing_metadata", attributes={"component": "dataset"})
def _delete_existing_metadata(dataset: Dataset) -> None:
    try:
        existing_metadata = DatasetMetadata.objects.filter(dataset=dataset)
        existing_metadata.delete()
    except DatasetMetadata.DoesNotExist:
        pass


@trace_resolver(name="add_update_dataset_sectors", attributes={"component": "dataset"})
def _add_update_dataset_sectors(dataset: Dataset, sectors: List[uuid.UUID]) -> None:
    sectors_objs = Sector.objects.filter(id__in=sectors)
    dataset.sectors.clear()
    dataset.sectors.add(*sectors_objs)
    dataset.save()


@trace_resolver(name="add_update_dataset_geographies", attributes={"component": "dataset"})
def _add_update_dataset_geographies(dataset: Dataset, geography_ids: List[int]) -> None:
    """Update geographies for a dataset."""
    dataset.geographies.clear()
    geographies = Geography.objects.filter(id__in=geography_ids)
    dataset.geographies.add(*geographies)
    dataset.save()


# Fields a table client may filter or sort on. Explicit allowlists are what
# stop arbitrary columns (and relations) from becoming queryable.
DATASETS_TABLE_FILTER_FIELDS = [
    "id",
    "title",
    "status",
    "dataset_type",
    "access_type",
    "license",
    "organization",
    "organization__slug",
    "sectors__id",
    "sectors__slug",
    "sectors__name",
    "geographies__id",
    "geographies__name",
    "geographies__code",
    "tags__value",
    "created",
    "modified",
]
DATASETS_TABLE_SORT_FIELDS = [
    "title",
    "created",
    "modified",
    "status",
    "dataset_type",
    "access_type",
]


def _visible_datasets(info: Info, include_public: Optional[bool] = False) -> QuerySet:
    """The datasets a caller may list. Same rules as `datasets`."""
    organization = info.context.context.get("organization")
    user = info.context.user
    if organization:
        queryset = (
            Dataset.objects.filter(organization=organization)
            if can_list_organization(user, organization)
            else Dataset.objects.none()
        )
    elif not user.is_authenticated:
        queryset = Dataset.objects.none()
    elif user.is_superuser:
        queryset = Dataset.objects.all()
    else:
        queryset = Dataset.objects.filter(user=user, organization=None)
    if include_public:
        queryset = queryset | Dataset.objects.filter(status=DatasetStatus.PUBLISHED)
    return queryset.distinct()


@strawberry.type
class Query:
    @strawberry.field
    @trace_resolver(name="datasets", attributes={"component": "dataset"})
    def datasets(
        self,
        info: Info,
        filters: Optional[DatasetFilter] = None,
        pagination: Optional[OffsetPaginationInput] = None,
        order: Optional[DatasetOrder] = None,
        include_public: Optional[bool] = False,
    ) -> list[TypeDataset]:
        """Get all datasets."""
        organization = info.context.context.get("organization")
        user = info.context.user

        if organization:
            # Only members whose role can view may list an organisation's datasets
            if can_list_organization(user, organization):
                queryset = Dataset.objects.filter(organization=organization)
            else:
                queryset = Dataset.objects.none()
        else:
            # If user is authenticated
            if user.is_authenticated:
                # If user is superuser, show all datasets
                if user.is_superuser:
                    queryset = Dataset.objects.all()
                else:
                    # For non-organization authenticated users, only owned datasets
                    queryset = Dataset.objects.filter(user=user, organization=None)
            else:
                # For non-authenticated users, return empty queryset
                queryset = Dataset.objects.none()

        # Include public datasets if requested (BEFORE filters/pagination)
        if include_public:
            queryset = queryset | Dataset.objects.filter(status=DatasetStatus.PUBLISHED)

        # Apply filters FIRST (before any slicing)
        if filters is not None:
            queryset = strawberry_django.filters.apply(filters, queryset, info)

        # Apply ordering SECOND
        if order is not None:
            queryset = strawberry_django.ordering.apply(order, queryset, info)

        # Apply pagination LAST (this will slice the queryset)
        if pagination is not None:
            queryset = strawberry_django.pagination.apply(pagination, queryset)

        return TypeDataset.from_django_list(queryset)

    @strawberry.field
    @trace_resolver(name="datasets_table", attributes={"component": "dataset"})
    def datasets_table(
        self,
        info: Info,
        filters: Optional[List[FilterSpec]] = None,
        sort_options: Optional[List[SortSpec]] = None,
        limit: int = 50,
        offset: int = 0,
        include_public: Optional[bool] = False,
    ) -> DatasetResponse:
        """Datasets for a table UI: client-driven filters, sortable columns and
        page controls backed by a real total count.

        Additive next to `datasets`, with the same visibility rules: the current
        organisation's datasets in an organisation context, otherwise the
        caller's own datasets (everything for a superuser), plus published
        datasets when `include_public` is set. Filters are `{field, condition,
        value}` and sorts are `{field, direction}`, limited to the allowlists
        below; anything else is a GraphQL error naming the allowed fields.
        """
        visible = _visible_datasets(info, include_public)
        queryset = visible.annotate(_resource_count=Count("resources", distinct=True))
        window = get_pagination_window(
            queryset,
            limit=limit,
            offset=offset,
            filters=filters,
            filtering_allowed_fields=DATASETS_TABLE_FILTER_FIELDS,
            sort_options=sort_options or [SortSpec(field="created", direction="desc")],
            sorting_allowed_fields=DATASETS_TABLE_SORT_FIELDS,
        )
        return DatasetResponse(
            data=TypeDataset.from_django_list(window["data"]),
            total_items_count=window["total_items_count"],
            status_counts=status_counts(
                visible, filters, DATASETS_TABLE_FILTER_FIELDS, item_type=DatasetStatusCount
            ),
        )

    @strawberry.field(
        permission_classes=[AllowPublishedDatasets],  # type: ignore[list-item]
    )
    @trace_resolver(name="get_dataset", attributes={"component": "dataset"})
    def get_dataset(
        self,
        info: Info,
        dataset_id: Optional[uuid.UUID] = None,
        public_id: Optional[str] = None,
    ) -> Optional[TypeDataset]:
        """Get a dataset by ID, or by its public link.

        ``public_id`` takes the id itself or the whole link part
        (``city-air-quality-index-k3x9m2qa7b1z``); only the id at the end is used.
        """
        dataset = _find_dataset(dataset_id, public_id)
        return TypeDataset.from_django(dataset) if dataset is not None else None

    @strawberry.field(
        permission_classes=[ChartDataPermission],  # type: ignore[list-item]
    )
    @trace_resolver(name="get_chart_data", attributes={"component": "dataset"})
    def get_chart_data(
        self, info: Info, dataset_id: Optional[uuid.UUID] = None
    ) -> List[Union[TypeResourceChartImage, TypeResourceChart]]:
        organization = info.context.context.get("organization")
        user = info.context.user
        # Check if the dataset exists
        if dataset_id:
            try:
                dataset = Dataset.objects.get(id=dataset_id)
                # Fetch ResourceChartImage for the dataset; draft and unpublished
                # charts only for people working on it (the dataset page is public)
                chart_images = list(
                    ResourceChartImage.objects.filter(dataset_id=dataset_id)
                    .filter(visible_charts_q(user, "dataset__"))
                    .order_by("modified")
                )
                resource_ids = Resource.objects.filter(dataset_id=dataset_id).values_list(
                    "id", flat=True
                )
                chart_filter = visible_charts_q(user, "resource__dataset__")
            except Dataset.DoesNotExist:
                raise ValueError(f"Dataset with ID {dataset_id} does not exist.")
        else:
            chart_filter = Q()  # the caller's own or organisation's charts
            organization = info.context.context.get("organization")
            if organization:
                chart_images = list(
                    ResourceChartImage.objects.filter(dataset__organization=organization).order_by(
                        "modified"
                    )
                )
            else:
                chart_images = list(
                    ResourceChartImage.objects.filter(dataset__user=user).order_by("modified")
                )
            if organization:
                resource_ids = Resource.objects.filter(
                    dataset__organization=organization
                ).values_list("id", flat=True)
            else:
                resource_ids = Resource.objects.filter(dataset__user=user).values_list(
                    "id", flat=True
                )

        # Fetch ResourceChartDetails based on the related Resources
        chart_details = list(
            ResourceChartDetails.objects.filter(resource_id__in=resource_ids)
            .filter(chart_filter)
            .order_by("modified")
        )

        # Convert to Strawberry types after getting lists
        chart_images_typed = TypeResourceChartImage.from_django_list(chart_images)
        chart_details_typed = TypeResourceChart.from_django_list(chart_details)

        # Combine both chart_images and chart_details into a single list
        combined_list: List[Union[TypeResourceChart, TypeResourceChartImage]] = (
            chart_images_typed + chart_details_typed
        )

        # Sort the combined list by the 'modified' field in descending order
        sorted_list = sorted(combined_list, key=lambda x: x.modified, reverse=True)

        return sorted_list

    @strawberry.field
    @trace_resolver(
        name="get_publishers",
        attributes={"component": "dataset", "operation": "query"},
    )
    def get_publishers(self, info: Info) -> List[Union[TypeOrganization, TypeUser]]:
        """Get all publishers (both individual publishers and organizations) who have published datasets."""
        # Get all published datasets
        published_datasets = Dataset.objects.filter(status=DatasetStatus.PUBLISHED.value)
        published_ds_organizations = published_datasets.values_list("organization_id", flat=True)
        published_usecases = UseCase.objects.filter(status=UseCaseStatus.PUBLISHED.value)
        published_uc_organizations = published_usecases.values_list("organization_id", flat=True)
        published_organizations = set(published_ds_organizations) | set(published_uc_organizations)

        # Get unique organizations that have published datasets
        org_publishers = Organization.objects.filter(id__in=published_organizations).distinct()

        published_ds_users = published_datasets.values_list("user_id", flat=True)
        published_uc_users = published_usecases.values_list("user_id", flat=True)
        published_users = set(published_ds_users) | set(published_uc_users)

        # Get unique individual users who have published datasets without an organization
        individual_publishers = User.objects.filter(id__in=published_users).distinct()

        # Convert to GraphQL types
        org_types = [TypeOrganization.from_django(org) for org in org_publishers]
        user_types = [TypeUser.from_django(user) for user in individual_publishers]

        # Return combined list of publishers
        return org_types + user_types


@strawberry.type
class Mutation:
    @strawberry.mutation
    @BaseMutation.mutation(
        permission_classes=[IsAuthenticated, CreateDatasetPermission],
        trace_name="add_dataset",
        trace_attributes={"component": "dataset"},
        track_activity={
            "verb": "created",
            "get_data": lambda result, **kwargs: {
                "dataset_id": str(result.id),
                "dataset_title": result.title,
                "dataset_type": result.dataset_type,
                "organization": (str(result.organization.id) if result.organization else None),
            },
        },
    )
    def add_dataset(
        self, info: Info, create_input: Optional[CreateDatasetInput] = None
    ) -> MutationResponse[TypeDataset]:
        # Get organization from context
        organization = info.context.context.get("organization")
        dataspace = info.context.context.get("dataspace")
        user = info.context.user

        # Determine dataset type
        dataset_type = DatasetType.DATA
        if create_input and create_input.dataset_type:
            dataset_type = create_input.dataset_type

        # Create title based on dataset type
        type_label = "prompt dataset" if dataset_type == DatasetType.PROMPT else "dataset"
        title = f"New {type_label} {datetime.datetime.now().strftime('%d %b %Y - %H:%M:%S')}"

        # Create PromptDataset or regular Dataset based on type
        dataset: Dataset
        if dataset_type == DatasetType.PROMPT:
            dataset = PromptDataset.objects.create(
                organization=organization,
                dataspace=dataspace,
                title=title,
                description="",
                user=user,
                access_type=DatasetAccessType.PUBLIC,
                license=DatasetLicense.CC_BY_4_0_ATTRIBUTION,
                # dataset_type is set automatically in PromptDataset.save()
            )
        else:
            dataset = Dataset.objects.create(
                organization=organization,
                dataspace=dataspace,
                title=title,
                description="",
                user=user,
                access_type=DatasetAccessType.PUBLIC,
                license=DatasetLicense.CC_BY_4_0_ATTRIBUTION,
                dataset_type=dataset_type,
            )

        DatasetPermission.objects.create(
            user=user, dataset=dataset, role=Role.objects.get(name="owner")
        )

        return MutationResponse.success_response(TypeDataset.from_django(dataset))

    @strawberry.mutation
    @BaseMutation.mutation(
        permission_classes=[UpdateDatasetPermission],
        track_activity={
            "verb": "updated",
            "get_data": lambda result, update_metadata_input=None, **kwargs: {
                "dataset_id": str(result.id),
                "dataset_title": result.title,
                "organization": (str(result.organization.id) if result.organization else None),
                "updated_fields": {
                    "metadata": True,
                    "description": bool(
                        update_metadata_input and update_metadata_input.description
                    ),
                },
            },
        },
        trace_name="add_update_dataset_metadata",
        trace_attributes={"component": "dataset"},
    )
    def add_update_dataset_metadata(
        self, info: Info, update_metadata_input: UpdateMetadataInput
    ) -> MutationResponse[TypeDataset]:
        dataset_id = update_metadata_input.dataset
        metadata_input = update_metadata_input.metadata
        try:
            dataset = Dataset.objects.get(id=dataset_id)
        except Dataset.DoesNotExist as e:
            raise DjangoValidationError(f"Dataset with ID {dataset_id} does not exist.")
        if dataset.status != DatasetStatus.DRAFT.value:
            raise DjangoValidationError(f"Dataset with ID {dataset_id} is not in draft status.")

        input_error = _tag_length_error(update_metadata_input.tags) or too_long_error(
            Dataset, "description", update_metadata_input.description, "Description"
        )
        if input_error:
            raise DjangoValidationError(input_error)

        if update_metadata_input.description:
            dataset.description = update_metadata_input.description
        if update_metadata_input.access_type:
            dataset.access_type = update_metadata_input.access_type
        if update_metadata_input.license:
            dataset.license = update_metadata_input.license
        # All or nothing: a bad metadata item must not leave the fields above saved.
        with transaction.atomic():
            dataset.save()
            if update_metadata_input.tags is not None:
                _update_dataset_tags(dataset, update_metadata_input.tags)
            _add_update_dataset_metadata(dataset, metadata_input)
            if update_metadata_input.sectors is not None:
                _add_update_dataset_sectors(dataset, update_metadata_input.sectors)
            if update_metadata_input.geographies is not None:
                _add_update_dataset_geographies(dataset, update_metadata_input.geographies)
        return MutationResponse.success_response(TypeDataset.from_django(dataset))

    @strawberry_django.mutation(
        handle_django_errors=True,
        permission_classes=[UpdateDatasetPermission],  # type: ignore[list-item]
        extensions=[
            TrackModelActivity(
                verb="updated",
                get_data=lambda result, **kwargs: {
                    "dataset_id": str(result.id),
                    "dataset_title": result.title,
                    "organization": (str(result.organization.id) if result.organization else None),
                    "updated_fields": {
                        "title": kwargs.get("update_dataset_input").title is not None,
                        "description": kwargs.get("update_dataset_input").description is not None,
                        "access_type": kwargs.get("update_dataset_input").access_type is not None,
                        "license": kwargs.get("update_dataset_input").license is not None,
                        "tags": kwargs.get("update_dataset_input").tags is not None,
                    },
                },
            )
        ],
    )
    @trace_resolver(
        name="update_dataset",
        attributes={"component": "dataset", "operation": "mutation"},
    )
    def update_dataset(self, info: Info, update_dataset_input: UpdateDatasetInput) -> TypeDataset:
        dataset_id = update_dataset_input.dataset
        try:
            dataset = Dataset.objects.get(id=dataset_id)
        except Dataset.DoesNotExist as e:
            raise ValueError(f"Dataset with ID {dataset_id} does not exist.")
        if dataset.status != DatasetStatus.DRAFT.value:
            raise ValueError(f"Dataset with ID {dataset_id} is not in draft status.")
        input_error = (
            _tag_length_error(update_dataset_input.tags)
            or too_long_error(Dataset, "title", (update_dataset_input.title or "").strip(), "Title")
            or too_long_error(
                Dataset,
                "description",
                (update_dataset_input.description or "").strip(),
                "Description",
            )
        )
        if input_error:
            raise ValueError(input_error)
        if update_dataset_input.title:
            if update_dataset_input.title.strip() == "":
                raise ValueError("Title cannot be empty.")
            dataset.title = update_dataset_input.title.strip()
        if update_dataset_input.description:
            dataset.description = update_dataset_input.description.strip()
        if update_dataset_input.access_type:
            dataset.access_type = update_dataset_input.access_type
        if update_dataset_input.license:
            dataset.license = update_dataset_input.license
        with transaction.atomic():
            dataset.save()
            _update_dataset_tags(dataset, update_dataset_input.tags)
        return TypeDataset.from_django(dataset)

    @strawberry.mutation(
        permission_classes=[UpdateDatasetPermission],
    )
    @trace_resolver(
        name="update_prompt_metadata",
        attributes={"component": "dataset"},
    )
    def update_prompt_metadata(
        self, info: Info, update_input: UpdatePromptMetadataInput
    ) -> MutationResponse[TypePromptDataset]:
        """Update prompt-specific metadata for a prompt dataset (dataset-level fields)."""
        dataset_id = update_input.dataset

        # Get the PromptDataset directly (it's a child of Dataset via multi-table inheritance)
        try:
            prompt_dataset = PromptDataset.objects.get(dataset_ptr_id=dataset_id)
        except PromptDataset.DoesNotExist:
            raise DjangoValidationError(
                f"Dataset with ID {dataset_id} is not a prompt dataset or does not exist."
            )

        if prompt_dataset.status != DatasetStatus.DRAFT.value:
            raise DjangoValidationError(f"Dataset with ID {dataset_id} is not in draft status.")

        # Update dataset-level fields if provided
        if update_input.task_type is not None:
            prompt_dataset.task_type = update_input.task_type
        if update_input.target_languages is not None:
            prompt_dataset.target_languages = update_input.target_languages
        if update_input.domain is not None:
            domain_error = choice_error(update_input.domain, PromptDomain.values, "Domain")
            if domain_error:
                # success: false like other refused input, not a GraphQL error (#292).
                return MutationResponse.error_response(
                    GraphQLValidationError.from_message(domain_error)
                )
            prompt_dataset.domain = update_input.domain
        if update_input.target_model_types is not None:
            prompt_dataset.target_model_types = update_input.target_model_types
        if update_input.evaluation_criteria is not None:
            prompt_dataset.evaluation_criteria = update_input.evaluation_criteria
        if update_input.purpose is not None:
            prompt_dataset.purpose = update_input.purpose

        prompt_dataset.save()
        return MutationResponse.success_response(TypePromptDataset.from_django(prompt_dataset))

    @strawberry.mutation(
        permission_classes=[ChangePromptResourcePermission],
    )
    @trace_resolver(
        name="update_prompt_resource",
        attributes={"component": "resource"},
    )
    def update_prompt_resource(
        self, info: Info, update_input: UpdatePromptResourceInput
    ) -> MutationResponse[TypeResource]:
        """Update prompt-specific metadata for a resource (file-level fields)."""
        from api.models import PromptResource, Resource

        resource_id = update_input.resource

        # Get the Resource
        try:
            resource = Resource.objects.get(id=resource_id)
        except Resource.DoesNotExist:
            raise DjangoValidationError(f"Resource with ID {resource_id} does not exist.")

        # Check if the dataset is in draft status
        if resource.dataset.status != DatasetStatus.DRAFT.value:
            raise DjangoValidationError(f"Cannot update resource - dataset is not in draft status.")

        input_error = (
            choice_error(update_input.prompt_format, PromptFormat.values, "Prompt format")
            or range_error(update_input.prompt_count, "Prompt count", 0)
            or range_error(update_input.avg_prompt_length, "Average prompt length", 0)
        )
        if input_error:
            return MutationResponse.error_response(GraphQLValidationError.from_message(input_error))

        # Get or create PromptResource
        prompt_resource, created = PromptResource.objects.get_or_create(resource=resource)

        # Update file-level fields if provided
        if update_input.prompt_format is not None:
            prompt_resource.prompt_format = update_input.prompt_format
        if update_input.has_system_prompt is not None:
            prompt_resource.has_system_prompt = update_input.has_system_prompt
        if update_input.has_example_responses is not None:
            prompt_resource.has_example_responses = update_input.has_example_responses
        if update_input.avg_prompt_length is not None:
            prompt_resource.avg_prompt_length = update_input.avg_prompt_length
        if update_input.prompt_count is not None:
            prompt_resource.prompt_count = update_input.prompt_count

        prompt_resource.save()
        return MutationResponse.success_response(TypeResource.from_django(resource))

    @strawberry_django.mutation(
        handle_django_errors=True,
        permission_classes=[PublishDatasetPermission],  # type: ignore[list-item]
        extensions=[
            TrackModelActivity(
                verb="published",
                get_data=lambda result, **kwargs: {
                    "dataset_id": str(result.id),
                    "dataset_title": result.title,
                    "organization": (str(result.organization.id) if result.organization else None),
                },
            )
        ],
    )
    @trace_resolver(
        name="publish_dataset",
        attributes={"component": "dataset", "operation": "mutation"},
    )
    def publish_dataset(self, info: Info, dataset_id: uuid.UUID) -> TypeDataset:
        try:
            dataset = Dataset.objects.get(id=dataset_id)
        except Dataset.DoesNotExist as e:
            raise ValueError(f"Dataset with ID {dataset_id} does not exist.")

        publishing.publish_dataset(dataset, info.context.user)
        return TypeDataset.from_django(dataset)

    @strawberry_django.mutation(
        handle_django_errors=True,
        permission_classes=[PublishDatasetPermission],  # type: ignore[list-item]
        extensions=[
            TrackModelActivity(
                verb="updated",
                get_data=lambda result, **kwargs: {
                    "dataset_id": str(result.id),
                    "dataset_title": result.title,
                    "organization": (str(result.organization.id) if result.organization else None),
                    "updated_fields": {"status": "DRAFT", "action": "unpublished"},
                },
            )
        ],
    )
    @trace_resolver(
        name="un_publish_dataset",
        attributes={"component": "dataset", "operation": "mutation"},
    )
    def un_publish_dataset(self, info: Info, dataset_id: uuid.UUID) -> TypeDataset:
        try:
            dataset = Dataset.objects.get(id=dataset_id)
        except Dataset.DoesNotExist as e:
            raise ValueError(f"Dataset with ID {dataset_id} does not exist.")

        # TODO: validate dataset
        publishing.unpublish(dataset, info.context.user)
        return TypeDataset.from_django(dataset)

    @strawberry_django.mutation(
        handle_django_errors=False,
        permission_classes=[IsAuthenticated, DeleteDatasetPermission],  # type: ignore[list-item]
        extensions=[
            TrackActivity(
                verb="deleted dataset",
                get_data=lambda result, **kwargs: {
                    "dataset_id": str(kwargs.get("dataset_id")),
                    "success": result,
                },
            )
        ],
    )
    @trace_resolver(
        name="delete_dataset",
        attributes={"component": "dataset", "operation": "mutation"},
    )
    def delete_dataset(self, info: Info, dataset_id: uuid.UUID) -> bool:
        try:
            dataset = Dataset.objects.get(id=dataset_id)
            dataset.delete()
            return True
        except Dataset.DoesNotExist as e:
            raise ValueError(f"Dataset with ID {dataset_id} does not exist.")
