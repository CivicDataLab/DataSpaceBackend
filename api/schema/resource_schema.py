import uuid
from enum import Enum

# mypy: disable-error-code=operator
# mypy: disable-error-code=valid-type
from typing import Any, List, Optional

import strawberry
import strawberry_django
import structlog
from django.db import transaction
from django.db.models import QuerySet
from strawberry.file_uploads import Upload
from strawberry.types import Info

from api.models import (
    Dataset,
    Resource,
    ResourceFileDetails,
    ResourcePreviewDetails,
    ResourceSchema,
    ResourceVersion,
)
from api.models.Resource import _increment_version
from api.schema.extensions import TrackActivity, TrackModelActivity
from api.types.type_resource import TypeResource
from api.utils.constants import FORMAT_MAPPING
from api.utils.data_indexing import index_resource_data
from api.utils.dataset_access import ChangeDatasetPartPermission, can_view_dataset
from api.utils.file_utils import file_validation
from api.utils.graphql_telemetry import trace_resolver
from api.utils.id_lookup import require_all
from api.utils.publish_access import require_no_pending_chart, require_unlocked

logger = structlog.get_logger("dataspace.resource_schema")


def _dataset_from_arguments(kwargs: Any) -> Optional[Dataset]:
    """The dataset a resource mutation acts on, from whichever argument it takes."""
    data = (
        kwargs.get("file_resource_input")
        or kwargs.get("schema_update_input")
        or kwargs.get("input")
    )
    dataset_id = getattr(data, "dataset", None)
    if dataset_id:
        return Dataset.objects.filter(id=dataset_id).first()
    resource_id = (
        kwargs.get("resource_id")
        or getattr(data, "id", None)
        or getattr(data, "resource", None)
        or getattr(data, "resource_id", None)
    )
    if not resource_id:
        return None
    resource = Resource.objects.select_related("dataset").filter(id=resource_id).first()
    return resource.dataset if resource else None


class ChangeResourcePermission(ChangeDatasetPartPermission):
    """Adding, changing or deleting a dataset's resources needs edit rights on the dataset."""

    message = "You don't have permission to change this dataset's resources"

    def datasets(self, kwargs: Any) -> Optional[list]:
        dataset = _dataset_from_arguments(kwargs)
        return [dataset] if dataset else None


@strawberry.input
class CreateFileResourceInput:
    """Input type for creating a file resource."""

    dataset: uuid.UUID = strawberry.field()
    files: List[Upload] = strawberry.field()


@strawberry.input
class CreateEmptyFileResourceInput:
    """Input type for creating an empty file resource."""

    dataset: uuid.UUID = strawberry.field()


@strawberry.input
class PreviewDetails:
    """Input type for preview details."""

    is_all_entries: bool = strawberry.field(default=True)
    start_entry: int = strawberry.field(default=0)
    end_entry: int = strawberry.field(default=10)


@strawberry.input
class UpdateFileResourceInput:
    """Input type for updating a file resource."""

    id: uuid.UUID = strawberry.field()
    file: Optional[Upload] = strawberry.field(default=None)
    name: Optional[str] = strawberry.field(default=None)
    description: Optional[str] = strawberry.field(default=None)
    preview_enabled: bool = strawberry.field(default=False)
    preview_details: Optional[PreviewDetails] = strawberry.field(default=None)


@strawberry.input
class CreateMajorVersionInput:
    """Input type for creating a major version of a resource."""

    resource_id: uuid.UUID = strawberry.field()
    description: str = strawberry.field(
        description="Description of the changes in this major version"
    )


@strawberry.enum
class FieldType(Enum):
    """Enum for field types."""

    STRING = "STRING"
    NUMBER = "NUMBER"
    INTEGER = "INTEGER"
    DATE = "DATE"


@strawberry.input
class SchemaUpdate:
    """Input type for schema updates."""

    id: str = strawberry.field()
    description: str = strawberry.field()
    format: FieldType = strawberry.field()


@strawberry.input
class SchemaUpdateInput:
    """Input type for schema updates."""

    resource: uuid.UUID = strawberry.field()
    updates: List[SchemaUpdate] = strawberry.field()


@strawberry.type
class Query:
    """Queries for resources."""

    @strawberry_django.field
    @trace_resolver(name="get_dataset_resources", attributes={"component": "resource"})
    def dataset_resources(self, info: Info, dataset_id: uuid.UUID) -> List[TypeResource]:
        """Get resources for a dataset."""
        dataset = Dataset.objects.filter(id=dataset_id).first()
        if not dataset or not can_view_dataset(info.context.user, dataset):
            return []
        resources = Resource.objects.filter(dataset=dataset)
        return [TypeResource.from_django(resource) for resource in resources]

    @strawberry_django.field
    @trace_resolver(name="get_resource_by_id", attributes={"component": "resource"})
    def resource_by_id(self, info: Info, resource_id: uuid.UUID) -> TypeResource:
        """Get a resource by ID."""
        resource = Resource.objects.select_related("dataset").get(id=resource_id)
        if not can_view_dataset(info.context.user, resource.dataset):
            # Same answer as a missing ID, so drafts' resources are not revealed.
            raise Resource.DoesNotExist("Resource matching query does not exist.")
        return TypeResource.from_django(resource)


def _validate_file_details_and_update_format(resource: Resource) -> None:
    """Validate file details and update format."""
    file_details = getattr(resource, "resourcefiledetails", None)
    if not file_details:
        raise ValueError("Resource has no file details")

    file = file_details.file
    mime_type = file_validation(file, file, FORMAT_MAPPING)
    if not mime_type:
        raise ValueError("Unsupported file format.")

    file_format = FORMAT_MAPPING.get(mime_type.lower() if mime_type else "")
    if not file_format:
        raise ValueError("Unsupported file format")

    file_details.format = file_format
    file_details.save()


def _create_file_resource_schema(resource: Resource) -> None:
    """Create file resource schema."""
    # TODO: a failed indexing (the file saved, but its rows couldn't be loaded) still
    # reports success, so the download serves the new file while previews, charts and
    # the data API keep the old one. Pending a product decision: enforce the database's
    # limits at upload (e.g. column names within 255 characters) and flag problem
    # columns where people add column descriptions. See
    # api/utils/data_indexing_architecture.md, Limitations.
    # Try to index CSV data if applicable
    data_table = index_resource_data(resource)

    # After indexing, check again if schema was created
    if ResourceSchema.objects.filter(resource=resource).exists():
        logger.info(f"Schema created during indexing for resource {resource.id}")
        return


def _reset_file_resource_schema(resource: Resource) -> None:
    ResourceSchema.objects.filter(resource=resource).delete()
    data_table = index_resource_data(resource)


def _update_file_resource_schema(resource: Resource, updated_schema: List[SchemaUpdate]) -> None:
    """Update file resource schema and re-index if necessary."""
    # Check if we need to re-index after schema update
    format_changes = False

    # Update schema fields
    existing_schema: QuerySet[ResourceSchema] = ResourceSchema.objects.filter(resource=resource)

    for schema in existing_schema:  # type: ResourceSchema
        try:
            schema_change = next(item for item in updated_schema if item.id == str(schema.id))
            # Check if format is changing, which might require re-indexing
            if schema.format != schema_change.format.value:
                format_changes = True

            # Update the schema
            schema.description = schema_change.description
            schema.format = schema_change.format.value
            schema.save()

            logger.info(f"Updated schema field {schema.field_name} for resource {resource.id}")
        except StopIteration:
            continue

    # Re-index if format changes were made
    if format_changes:
        logger.info(f"Re-indexing resource {resource.id} due to schema format changes")
        # Re-index the resource to apply the schema changes to the database
        index_resource_data(resource)


def _update_resource_preview_details(
    file_resource_input: UpdateFileResourceInput, resource: Resource
) -> None:
    """Update resource preview details."""
    preview_details = getattr(resource, "preview_details", None)

    if file_resource_input.preview_details:
        # If preview_details already exists, update it
        if preview_details:
            preview_details.is_all_entries = file_resource_input.preview_details.is_all_entries
            preview_details.start_entry = file_resource_input.preview_details.start_entry
            preview_details.end_entry = file_resource_input.preview_details.end_entry
            preview_details.save()
        # Otherwise, create a new one
        else:
            preview_details = ResourcePreviewDetails.objects.create(
                is_all_entries=file_resource_input.preview_details.is_all_entries,
                start_entry=file_resource_input.preview_details.start_entry,
                end_entry=file_resource_input.preview_details.end_entry,
            )
            resource.preview_details = preview_details
            resource.save()


@strawberry.type
class Mutation:
    """Mutations for resources."""

    @strawberry_django.mutation(
        handle_django_errors=False,
        permission_classes=[ChangeResourcePermission],
        extensions=[
            TrackModelActivity(
                verb="created",
                get_data=lambda result, file_resource_input, **kwargs: {
                    "resource_id": str(result[0].id) if result else "",
                    "resource_name": result[0].name if result else "",
                    "dataset_id": str(file_resource_input.dataset),
                    "file_count": len(file_resource_input.files),
                },
            )
        ],
    )
    @trace_resolver(name="create_file_resources", attributes={"component": "resource"})
    def create_file_resources(
        self, info: Info, file_resource_input: CreateFileResourceInput
    ) -> List[TypeResource]:
        """Create file resources."""
        dataset_id = file_resource_input.dataset
        resources = []
        try:
            dataset = Dataset.objects.get(id=dataset_id)
        except Dataset.DoesNotExist as e:
            raise ValueError(f"Dataset with ID {dataset_id} does not exist.")

        for file in file_resource_input.files:
            # The dataset may have been published or submitted since the upload began.
            # ponytail: not a lock; one file can still land while it is being published.
            require_unlocked(info.context.user, Dataset.objects.get(pk=dataset.pk))
            # A refused file must leave nothing behind: the rows roll back and the
            # stored file is removed (#292).
            file_details = None
            try:
                with transaction.atomic():
                    resource = Resource.objects.create(name=file.name, dataset=dataset)  # type: ignore[attr-defined]
                    file_details = ResourceFileDetails.objects.create(
                        file=file, size=file.size, resource=resource  # type: ignore[attr-defined]
                    )
                    _validate_file_details_and_update_format(resource)
            except Exception:
                if file_details is not None and file_details.file:
                    file_details.file.delete(save=False)
                raise
            _create_file_resource_schema(resource)
            resources.append(TypeResource.from_django(resource))
        return resources

    @strawberry_django.mutation(
        handle_django_errors=True,
        permission_classes=[ChangeResourcePermission],
        extensions=[
            TrackModelActivity(
                verb="created",
                get_data=lambda result, file_resource_input, **kwargs: {
                    "resource_id": str(result.id),
                    "dataset_id": str(file_resource_input.dataset),
                    "empty_resource": True,
                },
            )
        ],
    )
    @trace_resolver(name="create_file_resource", attributes={"component": "resource"})
    def create_file_resource(
        self, info: Info, file_resource_input: CreateEmptyFileResourceInput
    ) -> TypeResource:
        """Create a file resource."""
        dataset_id = file_resource_input.dataset
        try:
            dataset = Dataset.objects.get(id=dataset_id)
        except Dataset.DoesNotExist as e:
            raise ValueError(f"Dataset with ID {dataset_id} does not exist.")

        resource = Resource.objects.create(dataset=dataset)
        return TypeResource.from_django(resource)

    @strawberry_django.mutation(
        handle_django_errors=True,
        permission_classes=[ChangeResourcePermission],
        extensions=[
            TrackModelActivity(
                verb="updated",
                get_data=lambda result, file_resource_input, **kwargs: {
                    "resource_id": str(result.id),
                    "resource_name": result.name,
                    "updated_fields": {
                        "name": (file_resource_input.name if file_resource_input.name else None),
                        "description": (
                            file_resource_input.description
                            if file_resource_input.description is not None
                            else None
                        ),
                        "preview_enabled": file_resource_input.preview_enabled,
                        "file_updated": file_resource_input.file is not None,
                        "preview_details_updated": file_resource_input.preview_details is not None,
                    },
                },
            )
        ],
    )
    @trace_resolver(name="update_file_resource", attributes={"component": "resource"})
    def update_file_resource(
        self, info: Info, file_resource_input: UpdateFileResourceInput
    ) -> TypeResource:
        """Update a file resource."""
        try:
            resource = Resource.objects.get(id=file_resource_input.id)
        except Resource.DoesNotExist as e:
            raise ValueError(f"Resource with ID {file_resource_input.id} does not exist.")
        if file_resource_input.file:
            require_no_pending_chart(info.context.user, resource.dataset, resource)

        if file_resource_input.name:
            resource.name = file_resource_input.name
        if file_resource_input.description is not None:
            resource.description = file_resource_input.description
        resource.preview_enabled = file_resource_input.preview_enabled
        resource.save()

        if file_resource_input.file:
            file_details = getattr(resource, "resourcefiledetails", None)
            if file_details is None:
                file_details = ResourceFileDetails(resource=resource)
            file_details.file = file_resource_input.file
            file_details.size = file_resource_input.file.size  # type: ignore[attr-defined]
            # Saving a replacement deletes the old file on commit (api/signals/media_signals.py),
            # so a refused file must roll back: the resource keeps the file it had.
            try:
                with transaction.atomic():
                    file_details.save()
                    _validate_file_details_and_update_format(resource)
            except Exception:
                if file_details.file and file_details.file._committed:
                    file_details.file.delete(save=False)
                raise
            _create_file_resource_schema(resource)

        if file_resource_input.preview_details:
            _update_resource_preview_details(file_resource_input, resource)

        return TypeResource.from_django(resource)

    @strawberry_django.mutation(
        handle_django_errors=True,
        permission_classes=[ChangeResourcePermission],
    )
    @trace_resolver(name="update_file_resource_schema", attributes={"component": "resource"})
    def update_file_resource_schema(
        self, info: Info, schema_update_input: SchemaUpdateInput
    ) -> TypeResource:
        """Update file resource schema."""
        try:
            resource = Resource.objects.get(id=schema_update_input.resource)
        except Resource.DoesNotExist as e:
            raise ValueError(f"Resource with ID {schema_update_input.resource} does not exist.")

        # Every column must belong to this resource; unknown ones used to be skipped
        # while the call still reported success.
        require_all(
            ResourceSchema.objects.filter(resource=resource),
            [update.id for update in schema_update_input.updates],
            "column",
        )
        _update_file_resource_schema(resource, schema_update_input.updates)
        return TypeResource.from_django(resource)

    @strawberry_django.mutation(
        handle_django_errors=True,
        permission_classes=[ChangeResourcePermission],
    )
    @trace_resolver(name="reset_file_resource_schema", attributes={"component": "resource"})
    def reset_file_resource_schema(self, info: Info, resource_id: uuid.UUID) -> TypeResource:
        """Reset file resource schema."""
        try:
            resource = Resource.objects.get(id=resource_id)
        except Resource.DoesNotExist as e:
            raise ValueError(f"Resource with ID {resource_id} does not exist.")
        # TODO: validate file vs api type for schema
        _create_file_resource_schema(resource)
        resource.save()
        return TypeResource.from_django(resource)

    @strawberry_django.mutation(
        handle_django_errors=False,
        permission_classes=[ChangeResourcePermission],
        extensions=[
            TrackActivity(
                verb="deleted",
                get_data=lambda info, resource_id, **kwargs: {
                    "resource_id": str(resource_id),
                },
            )
        ],
    )
    @trace_resolver(name="delete_file_resource", attributes={"component": "resource"})
    def delete_file_resource(self, info: Info, resource_id: uuid.UUID) -> bool:
        """Delete a file resource."""
        try:
            resource = Resource.objects.get(id=resource_id)
            require_no_pending_chart(info.context.user, resource.dataset, resource)
            resource.delete()
            return True
        except Resource.DoesNotExist as e:
            raise ValueError(f"Resource with ID {resource_id} does not exist.")

    @strawberry_django.mutation(
        handle_django_errors=True,
        permission_classes=[ChangeResourcePermission],
        extensions=[
            TrackModelActivity(
                verb="versioned",
                get_data=lambda result, input, **kwargs: {
                    "resource_id": str(result.id),
                    "resource_name": result.name,
                    "version": result.version,
                    "description": input.description,
                },
            )
        ],
    )
    @trace_resolver(name="create_major_version", attributes={"component": "resource"})
    def create_major_version(self, info: Info, input: CreateMajorVersionInput) -> TypeResource:
        """Create a major version for a resource.

        This should be used when significant changes are made to the resource data structure,
        such as schema changes, column additions/removals, or other breaking changes.
        """
        try:
            resource = Resource.objects.select_related("dataset").get(id=input.resource_id)
        except Resource.DoesNotExist:
            raise ValueError(f"Resource with ID {input.resource_id} does not exist")

        last_version = resource.versions.order_by("-created_at").first()
        # A resource has no history until its first versioned change, but it already
        # carries a version (v1.0 by default): bump that, or v1.0 would become v1.0.0.
        current = last_version.version_number if last_version else resource.version
        new_version = _increment_version(current, increment_type="major")

        with transaction.atomic():
            ResourceVersion.objects.create(
                resource=resource,
                version_number=new_version,
                change_description=input.description,
            )
            resource.version = new_version
            resource.save(update_fields=["version"])

        logger.info(f"Created major version {new_version} for resource {resource.name}")
        return TypeResource.from_django(resource)
