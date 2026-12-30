"""What an organisation has contributed: its published use cases and their sectors.

One rule for the organisation page, the organisation type's counts and the
publisher search entry. The sector queries used to follow only partner/supporter
links, so use cases the organisation owns were listed but their sectors were not
counted (DataSpaceBackend#346).
"""

from typing import Any

from django.db.models import Q, QuerySet

from api.models import Sector, UseCase
from api.utils.enums import DatasetStatus, UseCaseStatus


def published_use_cases(organization_id: Any) -> "QuerySet[UseCase]":
    """Published use cases the organisation owns or is a partner/supporter of."""
    return UseCase.objects.filter(
        Q(organization_id=organization_id)
        | Q(usecaseorganizationrelationship__organization_id=organization_id),
        status=UseCaseStatus.PUBLISHED.value,
    ).distinct()


def contributed_sectors(organization_id: Any) -> "QuerySet[Sector]":
    """Sectors of the organisation's published datasets and published use cases."""
    dataset_sectors = Sector.objects.filter(
        datasets__organization_id=organization_id,
        datasets__status=DatasetStatus.PUBLISHED.value,
    ).values("id")
    usecase_sectors = Sector.objects.filter(
        usecases__in=published_use_cases(organization_id).values("id")
    ).values("id")
    return Sector.objects.filter(Q(id__in=dataset_sectors) | Q(id__in=usecase_sectors))
