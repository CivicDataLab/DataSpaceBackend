"""Schema definitions for organization-related data queries."""

from typing import List, Optional

import strawberry
import strawberry_django
import structlog
from strawberry.types import Info

from api.models import Dataset, Organization, Sector, UseCase
from api.types.type_dataset import TypeDataset
from api.types.type_organization import TypeOrganization
from api.types.type_sector import TypeSector
from api.types.type_usecase import TypeUseCase
from api.utils.enums import DatasetStatus
from api.utils.graphql_telemetry import trace_resolver
from api.utils.organization_access import can_list_organization
from api.utils.organization_contributions import (
    contributed_sectors,
    published_use_cases,
)
from authorization.models import OrganizationMembership, User
from authorization.permissions import IsAuthenticated, IsOrganizationMemberGraphQL
from authorization.types import TypeUser

logger = structlog.get_logger(__name__)


@strawberry.type
class Query:
    """Queries for organization-related data."""

    @strawberry_django.field
    @trace_resolver(
        name="get_organization_published_datasets",
        attributes={"component": "organization"},
    )
    def organization_published_datasets(
        self, info: Info, organization_id: strawberry.ID
    ) -> List[TypeDataset]:
        """Get published datasets for an organization.

        Returns a list of datasets that have been published by the specified organization.
        """
        try:
            # Get published datasets for this organization
            queryset = Dataset.objects.filter(
                organization_id=organization_id, status=DatasetStatus.PUBLISHED.value
            )
            return TypeDataset.from_django_list(queryset)
        except Dataset.DoesNotExist:
            logger.warning(f"No datasets found for organization {organization_id}")
            return []
        except Exception as e:
            logger.error(
                f"Error fetching datasets for organization {organization_id}: {str(e)}"
            )
            return []

    @strawberry_django.field
    @trace_resolver(
        name="get_organization_published_use_cases",
        attributes={"component": "organization"},
    )
    def organization_published_use_cases(
        self, info: Info, organization_id: strawberry.ID
    ) -> List[TypeUseCase]:
        """Get published use cases for an organization.

        Returns a list of use cases that have been published by the specified organization.
        """
        try:
            queryset = published_use_cases(organization_id)
            return TypeUseCase.from_django_list(queryset)
        except UseCase.DoesNotExist:
            logger.warning(f"No use cases found for organization {organization_id}")
            return []
        except Exception as e:
            logger.error(
                f"Error fetching use cases for organization {organization_id}: {str(e)}"
            )
            return []

    @strawberry_django.field
    @trace_resolver(
        name="get_organization_contributed_sectors",
        attributes={"component": "organization"},
    )
    def organization_contributed_sectors(
        self, info: Info, organization_id: strawberry.ID
    ) -> List[TypeSector]:
        """Get sectors that an organization has contributed to.

        Returns a list of unique sectors from all datasets and use cases published by the specified organization.
        """
        try:
            # Includes use cases the organisation owns, not only partner/supporter links.
            return TypeSector.from_django_list(contributed_sectors(organization_id))
        except Sector.DoesNotExist:
            logger.warning(f"No sectors found for organization {organization_id}")
            return []
        except Exception as e:
            logger.error(
                f"Error fetching sectors for organization {organization_id}: {str(e)}"
            )
            return []

    @strawberry_django.field
    @trace_resolver(
        name="get_organization_members", attributes={"component": "organization"}
    )
    def organization_members(
        self, info: Info, organization_id: strawberry.ID
    ) -> List[TypeUser]:
        """The members of an organization, for its own members."""
        organization = Organization.objects.filter(id=organization_id).first()
        if not organization or not can_list_organization(info.context.user, organization):
            return []
        try:
            user_ids = OrganizationMembership.objects.filter(
                organization_id=organization_id
            ).values_list("user_id", flat=True)
            users = User.objects.filter(id__in=user_ids)
            return TypeUser.from_django_list(users)
        except OrganizationMembership.DoesNotExist:
            logger.warning(f"No members found for organization {organization_id}")
            return []
        except Exception as e:
            logger.error(
                f"Error fetching members for organization {organization_id}: {str(e)}"
            )
            return []
