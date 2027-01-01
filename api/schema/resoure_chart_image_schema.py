import datetime
import uuid
from typing import Any, List, Optional

import strawberry
import strawberry_django
from strawberry.file_uploads import Upload
from strawberry.types import Info
from strawberry_django.mutations import mutations

from api.models import Dataset, ResourceChartImage
from api.services import publishing
from api.types.type_resource_chart_image import TypeResourceChartImage
from api.utils.dataset_access import (
    ChangeDatasetPartPermission,
    can_view_chart,
    visible_charts_q,
)
from api.utils.enums import ChartStatus
from api.utils.input_checks import blank_error, too_long_error
from api.utils.publish_access import require_publisher


@strawberry_django.input(
    ResourceChartImage, fields="__all__", exclude=["datasets", "modified", "status"]
)
class ResourceChartImageInput:
    dataset: uuid.UUID
    image: Optional[Upload] = strawberry.field(default=None)
    name: Optional[str] = strawberry.field(default=None)


@strawberry_django.partial(
    ResourceChartImage, fields="__all__", exclude=["datasets", "modified", "status"]
)
class ResourceChartImageInputPartial:
    id: uuid.UUID
    dataset: uuid.UUID
    image: Optional[Upload] = strawberry.field(default=None)
    name: Optional[str] = strawberry.field(default=None)


@strawberry.type(name="Query")
class Query:
    # Images the caller may not see are hidden by TypeResourceChartImage.get_queryset.
    resource_chart_images: list[TypeResourceChartImage] = strawberry_django.field()

    @strawberry_django.field(pagination=True)
    def dataset_resource_charts(
        self, info: Info, dataset_id: uuid.UUID
    ) -> List[TypeResourceChartImage]:
        """Get all resource chart images for a dataset."""
        images = ResourceChartImage.objects.filter(dataset_id=dataset_id).filter(
            visible_charts_q(info.context.user, "dataset__")
        )
        return [TypeResourceChartImage.from_django(image) for image in images]

    @strawberry_django.field
    def resource_chart_image(self, info: Info, image_id: uuid.UUID) -> TypeResourceChartImage:
        image = ResourceChartImage.objects.select_related("dataset").filter(id=image_id).first()
        # A hidden image gets the same answer as a missing one.
        if (
            not image
            or not image.dataset
            or not can_view_chart(info.context.user, image.status, image.dataset)
        ):
            raise ValueError(f"Resource Chart Image with ID {image_id} does not exist.")
        return TypeResourceChartImage.from_django(image)


class ChangeChartImagePermission(ChangeDatasetPartPermission):
    """Chart images belong to a dataset; changing one needs edit rights on it.

    Moving an image to another dataset needs rights on both.
    """

    message = "You don't have permission to change this dataset's chart images"

    def datasets(self, kwargs: Any) -> Optional[list]:
        data = kwargs.get("input")
        found = []
        for dataset_id in (kwargs.get("dataset"), getattr(data, "dataset", None)):
            if dataset_id:
                dataset = Dataset.objects.filter(id=dataset_id).first()
                if not dataset:
                    return None
                found.append(dataset)
        image_id = self._image_id(kwargs)
        if image_id:
            image = ResourceChartImage.objects.select_related("dataset").filter(id=image_id).first()
            if not image or not image.dataset:
                return None
            found.append(image.dataset)
        return found

    def targets(self, kwargs: Any, datasets: list) -> list:
        """The existing image being changed; a new one locks nothing."""
        image_id = self._image_id(kwargs)
        return list(ResourceChartImage.objects.filter(id=image_id)) if image_id else []

    def _image_id(self, kwargs: Any) -> Any:
        data = kwargs.get("input")
        return kwargs.get("resource_chart_image_id") or getattr(data, "id", None)


class PublishChartImagePermission(ChangeChartImagePermission):
    """Publishing and unpublishing also need the organisation's publisher role."""

    def has_permission(self, source: Any, info: Info, **kwargs: Any) -> bool:
        if not super().has_permission(source, info, **kwargs):
            return False
        for image in self.targets(kwargs, []):
            require_publisher(info.context.user, image)
        return True


def _checked_image_name(name: Optional[str], saved_name: Optional[str]) -> str:
    """Trimmed name, refusing a blank one over a saved name or one too long (#325).

    Too long names used to reach Postgres and return its own error text.
    """
    message = blank_error(name, saved_name, "Chart name") or too_long_error(
        ResourceChartImage, "name", (name or "").strip(), "Chart name"
    )
    if message:
        raise ValueError(message)
    return (name or "").strip()


@strawberry.type
class Mutation:
    @strawberry_django.mutation(
        handle_django_errors=True, permission_classes=[ChangeChartImagePermission]
    )
    def create_resource_chart_image(
        self, info: Info, input: ResourceChartImageInput
    ) -> TypeResourceChartImage:
        """Create a new resource chart image."""
        try:
            dataset_obj = Dataset.objects.get(id=input.dataset)
        except Dataset.DoesNotExist:
            raise ValueError(f"Dataset with ID {input.dataset} does not exist.")
        name = _checked_image_name(input.name, saved_name=None)
        now = datetime.datetime.now()
        image = ResourceChartImage.objects.create(
            name=name or f"New resource_chart_image {now.strftime('%d %b %Y - %H:%M:%S')}",
            dataset=dataset_obj,
            image=input.image,
        )
        return TypeResourceChartImage.from_django(image)

    @strawberry_django.mutation(
        handle_django_errors=True, permission_classes=[ChangeChartImagePermission]
    )
    def update_resource_chart_image(
        self, info: Info, input: ResourceChartImageInputPartial
    ) -> TypeResourceChartImage:
        """Update an existing resource chart image."""
        try:
            image = ResourceChartImage.objects.get(id=input.id)
        except ResourceChartImage.DoesNotExist:
            raise ValueError(f"ResourceChartImage with ID {input.id} does not exist.")
        try:
            dataset_obj = Dataset.objects.get(id=input.dataset)
        except Dataset.DoesNotExist:
            raise ValueError(f"Dataset with ID {input.dataset} does not exist.")
        name = _checked_image_name(input.name, saved_name=image.name)
        if name:
            image.name = name
        if input.image:
            image.image = input.image
        image.dataset = dataset_obj
        image.save()
        return TypeResourceChartImage.from_django(image)

    @strawberry_django.mutation(
        handle_django_errors=True, permission_classes=[ChangeChartImagePermission]
    )
    def add_resource_chart_image(self, info: Info, dataset: uuid.UUID) -> TypeResourceChartImage:
        """Add a new resource chart image to a dataset."""
        try:
            dataset_obj = Dataset.objects.get(id=dataset)
        except Dataset.DoesNotExist:
            raise ValueError(f"Dataset with ID {dataset} does not exist.")

        now = datetime.datetime.now()
        image = ResourceChartImage.objects.create(
            name=f"New resource_chart_image {now.strftime('%d %b %Y - %H:%M:%S')}",
            dataset=dataset_obj,
        )
        return TypeResourceChartImage.from_django(image)

    @strawberry_django.mutation(
        handle_django_errors=False, permission_classes=[PublishChartImagePermission]
    )
    def publish_resource_chart_image(self, info: Info, resource_chart_image_id: uuid.UUID) -> bool:
        try:
            image = ResourceChartImage.objects.get(id=resource_chart_image_id)
            publishing.publish_chart(image, info.context.user)
            return True
        except ResourceChartImage.DoesNotExist as e:
            raise ValueError(
                f"Resource Chart Image with ID {resource_chart_image_id} does not exist."
            )

    @strawberry_django.mutation(
        handle_django_errors=False, permission_classes=[PublishChartImagePermission]
    )
    def unpublish_resource_chart_image(
        self, info: Info, resource_chart_image_id: uuid.UUID
    ) -> bool:
        try:
            image = ResourceChartImage.objects.get(id=resource_chart_image_id)
            image.status = ChartStatus.DRAFT
            image.save()
            return True
        except ResourceChartImage.DoesNotExist as e:
            raise ValueError(
                f"Resource Chart Image with ID {resource_chart_image_id} does not exist."
            )

    @strawberry_django.mutation(
        handle_django_errors=False, permission_classes=[ChangeChartImagePermission]
    )
    def delete_resource_chart_image(self, info: Info, resource_chart_image_id: uuid.UUID) -> bool:
        """Delete a resource chart image."""
        try:
            image = ResourceChartImage.objects.get(id=resource_chart_image_id)
            image.delete()
            return True
        except ResourceChartImage.DoesNotExist:
            raise ValueError(
                f"ResourceChartImage with ID {resource_chart_image_id} does not exist."
            )
