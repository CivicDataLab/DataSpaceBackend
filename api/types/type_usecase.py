# mypy: disable-error-code="valid-type"

from typing import List, Optional, cast

import strawberry
import strawberry_django
from strawberry import Info, auto, field
from strawberry.enum import EnumType

from api.activities import usecase
from api.models import (
    Organization,
    UseCase,
    UseCaseDashboard,
    UseCaseMetadata,
    UseCaseOrganizationRelationship,
)
from api.types.base_type import BaseType
from api.types.type_dataset import TypeDataset, TypeTag
from api.types.type_external_contributor import TypeExternalContributor
from api.types.type_geo import TypeGeo
from api.types.type_organization import TypeOrganization
from api.types.type_publication import TypePublication
from api.types.type_sdg import TypeSDG
from api.types.type_sector import TypeSector
from api.types.type_usecase_dashboard import TypeUseCaseDashboard
from api.types.type_usecase_metadata import TypeUseCaseMetadata
from api.types.type_usecase_organization import TypeUseCaseOrganizationRelationship
from api.utils.enums import (
    OrganizationRelationshipType,
    PublicationStatus,
    UseCaseStatus,
)
from api.utils.linked_items import shown_datasets, viewer
from api.utils.qs_utils import StatusCount
from authorization.types import TypeUser

use_case_status = strawberry.enum(UseCaseStatus)  # type: ignore


@strawberry_django.filter(UseCase)
class UseCaseFilter:
    """Filter class for UseCase model."""

    id: auto
    slug: auto
    status: Optional[use_case_status]


@strawberry_django.order(UseCase)
class UseCaseOrder:
    """Order class for UseCase model."""

    title: auto
    created: auto
    modified: auto


@strawberry_django.type(
    UseCase,
    pagination=True,
    fields="__all__",
    filters=UseCaseFilter,
    order=UseCaseOrder,  # type:ignore
)
class TypeUseCase(BaseType):
    """GraphQL type for UseCase model."""

    user: TypeUser = strawberry.field(description="User who created this use case")
    organization: Optional[TypeOrganization] = strawberry.field(
        description="Organization associated with this use case"
    )
    platform_url: Optional[str] = strawberry.field(
        description="URL of the platform where this use case is published"
    )

    @strawberry.field(description="Link part for the use case page: title words + publicId.")
    def url_slug(self) -> str:
        return cast(UseCase, self).url_slug

    @strawberry.field(description="Check if this use case is created by an individual user.")
    def is_individual_usecase(self) -> bool:
        """Check if this use case is created by an individual user."""
        return self.organization is None

    @strawberry.field(description="Get datasets associated with this use case.")
    def datasets(self, info: Info) -> Optional[List["TypeDataset"]]:
        """Get datasets associated with this use case that the reader may see."""
        try:
            queryset = shown_datasets(self.datasets, viewer(info))  # type: ignore
            if not queryset.exists():
                return []
            return TypeDataset.from_django_list(queryset)
        except Exception:
            return []

    @strawberry.field(description="Get the count of datasets associated with this use case.")
    def dataset_count(self: "TypeUseCase", info: Info) -> int:
        """Get the count of datasets associated with this use case."""
        try:
            return shown_datasets(self.datasets, viewer(info)).count()  # type: ignore
        except Exception:
            return 0

    @strawberry.field(description="Get published resources linked to this use case.")
    def publications(self) -> Optional[List["TypePublication"]]:
        """Get published resources linked to this use case (drafts hidden)."""
        try:
            # Only published resources render — an unpublished one drops out.
            queryset = self.publications.filter(status=PublicationStatus.PUBLISHED)  # type: ignore
            return TypePublication.from_django_list(queryset)
        except Exception:
            return []

    @strawberry.field(description="Get publishers associated with this use case.")
    def publishers(self, info: Info) -> Optional[List["TypeOrganization"]]:
        """Get publishers associated with this use case."""
        try:
            datasets = shown_datasets(self.datasets, viewer(info))  # type: ignore
            queryset = Organization.objects.filter(datasets__in=datasets).distinct()
            if not queryset.exists():
                return []
            return TypeOrganization.from_django_list(queryset)
        except Exception:
            return []

    @strawberry.field(description="Get sectors associated with this use case.")
    def sectors(self) -> Optional[List["TypeSector"]]:
        """Get sectors associated with this use case."""
        try:
            queryset = self.sectors.all()  # type: ignore
            if not queryset.exists():
                return []
            return TypeSector.from_django_list(queryset)
        except Exception:
            return []

    @strawberry.field(description="Get SDGs associated with this use case.")
    def sdgs(self) -> Optional[List["TypeSDG"]]:
        """Get SDGs associated with this use case."""
        try:
            queryset = self.sdgs.all()  # type: ignore
            if not queryset.exists():
                return []
            return TypeSDG.from_django_list(queryset)
        except Exception:
            return []

    @strawberry.field(description="Get geographies associated with this use case.")
    def geographies(self) -> Optional[List["TypeGeo"]]:
        """Get geographies associated with this use case."""
        try:
            queryset = self.geographies.all()  # type: ignore
            if not queryset.exists():
                return []
            return TypeGeo.from_django_list(queryset)
        except Exception:
            return []

    @strawberry.field(description="Get tags associated with this use case.")
    def tags(self) -> Optional[List["TypeTag"]]:
        """Get tags associated with this use case."""
        try:
            queryset = self.tags.all()  # type: ignore
            if not queryset.exists():
                return []
            return TypeTag.from_django_list(queryset)
        except Exception:
            return []

    @strawberry.field(description="Get metadata associated with this use case.")
    def metadata(self) -> Optional[List["TypeUseCaseMetadata"]]:
        """Get metadata associated with this use case."""
        try:
            queryset = UseCaseMetadata.objects.filter(usecase=self)  # type: ignore
            if not queryset.exists():
                return []
            return TypeUseCaseMetadata.from_django_list(queryset)
        except Exception:
            return []

    @strawberry.field(description="Get contributors associated with this use case.")
    def contributors(self) -> Optional[List["TypeUser"]]:
        """Get contributors associated with this use case."""
        try:
            queryset = self.contributors.all()  # type: ignore
            if not queryset.exists():
                return []
            return TypeUser.from_django_list(queryset)
        except Exception:
            return []

    @strawberry.field(description="Get external contributors associated with this use case.")
    def external_contributors(self) -> Optional[List["TypeExternalContributor"]]:
        """Get external contributors associated with this use case."""
        try:
            queryset = self.external_contributors.all()  # type: ignore
            if not queryset.exists():
                return []
            return TypeExternalContributor.from_django_list(queryset)
        except Exception:
            return []

    @strawberry.field(description="Get organization relationships associated with this use case.")
    def organization_relationships(
        self,
    ) -> Optional[List["TypeUseCaseOrganizationRelationship"]]:
        """Get organization relationships associated with this use case."""
        try:
            queryset = UseCaseOrganizationRelationship.objects.filter(usecase=self)  # type: ignore
            if not queryset.exists():
                return []
            return TypeUseCaseOrganizationRelationship.from_django_list(queryset)
        except Exception:
            return []

    @strawberry.field(description="Get supporting organizations for this use case.")
    def supporting_organizations(self) -> Optional[List["TypeOrganization"]]:
        """Get supporting organizations for this use case."""
        try:
            relationships = UseCaseOrganizationRelationship.objects.filter(
                usecase=self,  # type: ignore
                relationship_type=OrganizationRelationshipType.SUPPORTER,
            ).select_related("organization")

            if not relationships.exists():
                return []

            organizations = [rel.organization for rel in relationships]  # type: ignore
            return TypeOrganization.from_django_list(organizations)
        except Exception:
            return []

    @strawberry.field(description="Get partner organizations for this use case.")
    def partner_organizations(self) -> Optional[List["TypeOrganization"]]:
        """Get partner organizations for this use case."""
        try:
            relationships = UseCaseOrganizationRelationship.objects.filter(
                usecase=self,  # type: ignore
                relationship_type=OrganizationRelationshipType.PARTNER,
            ).select_related("organization")

            if not relationships.exists():
                return []

            organizations = [rel.organization for rel in relationships]  # type: ignore
            return TypeOrganization.from_django_list(organizations)
        except Exception:
            return []

    @strawberry.field(description="Get Usecase dashboard associated with this use case.")
    def usecase_dashboard(self) -> Optional[List["TypeUseCaseDashboard"]]:
        """Get Usecase dashboard associated with this use case."""
        try:
            usecase_dashboards = UseCaseDashboard.objects.filter(usecase=self)  # type: ignore
            if not usecase_dashboards.exists():
                return []
            return TypeUseCaseDashboard.from_django_list(usecase_dashboards)
        except Exception:
            return []


@strawberry.type
class UseCaseResponse:
    """One page of a table listing (`useCasesTable`): rows, the total after
    filters, and per-status counts for tab labels."""

    data: List[TypeUseCase]
    total_items_count: int
    status_counts: List[StatusCount] = strawberry.field(
        default_factory=list,
        description="Counts per status with the same filters applied, except any status filter, "
        "so tab labels stay stable when switching tabs.",
    )
