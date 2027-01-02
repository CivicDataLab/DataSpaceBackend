import uuid
from typing import TYPE_CHECKING, Any, Optional

from django.db import models
from django.db.models import Sum
from django.utils.text import slugify

from api.models.keeps_publish_state import KeepsPublishState
from api.utils.enums import (
    ChartStatus,
    DatasetAccessType,
    DatasetLicense,
    DatasetStatus,
    DatasetType,
)
from api.utils.public_links import PUBLIC_ID_LENGTH, build_url_slug, save_with_public_id

if TYPE_CHECKING:
    from api.models.DataSpace import DataSpace
    from api.models.Organization import Organization
    from api.models.Sector import Sector
    from authorization.models import User


class Tag(models.Model):
    value = models.CharField(max_length=50, unique=True, blank=False)

    class Meta:
        verbose_name = "Tag"
        verbose_name_plural = "Tags"
        db_table = "tag"

    def __str__(self) -> str:
        return str(self.value)


class Dataset(KeepsPublishState, models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    title = models.CharField(max_length=300, unique=False, blank=True)
    description = models.CharField(max_length=1000, unique=False, blank=True, null=True)
    # Kept for older readers (SDK, search); no longer unique. Links use
    # public_id, see api/utils/public_links.py.
    slug = models.SlugField(max_length=255)
    public_id = models.CharField(max_length=PUBLIC_ID_LENGTH, unique=True, editable=False)
    organization = models.ForeignKey(
        "api.Organization",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="datasets",
    )
    user = models.ForeignKey(
        "authorization.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="datasets",
    )
    dataspace = models.ForeignKey(
        "api.DataSpace",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="datasets",
    )
    created = models.DateTimeField(auto_now_add=True)
    modified = models.DateTimeField(auto_now=True)
    tags = models.ManyToManyField("api.Tag", blank=True)
    status = models.CharField(
        max_length=50, default=DatasetStatus.DRAFT, choices=DatasetStatus.choices
    )
    sectors = models.ManyToManyField("api.Sector", blank=True, related_name="datasets")
    geographies = models.ManyToManyField("api.Geography", blank=True, related_name="datasets")
    access_type = models.CharField(
        max_length=50,
        default=DatasetAccessType.PUBLIC,
        choices=DatasetAccessType.choices,
    )
    license = models.CharField(
        max_length=50,
        default=DatasetLicense.CC_BY_4_0_ATTRIBUTION,
        choices=DatasetLicense.choices,
    )
    dataset_type = models.CharField(
        max_length=50,
        default=DatasetType.DATA,
        choices=DatasetType.choices,
    )

    def save(self, *args: Any, **kwargs: Any) -> None:
        if not self.slug:
            self.slug = slugify(self.title)[:255]
        save_with_public_id(self, lambda: super(Dataset, self).save(*args, **kwargs))

    @property
    def url_slug(self) -> str:
        """Link part for the dataset page, e.g. ``city-air-quality-index-k3x9m2qa7b1z``."""
        return build_url_slug(self.title, self.public_id)

    @property
    def tags_indexing(self) -> list[str]:
        """Tags for indexing.

        Used in Elasticsearch indexing.
        """
        return [tag.value for tag in self.tags.all()]  # type: ignore

    @property
    def sectors_indexing(self) -> list[str]:
        """Sectors for indexing.

        Used in Elasticsearch indexing.
        """
        return [sector.name for sector in self.sectors.all()]  # type: ignore

    @property
    def geographies_indexing(self) -> list[str]:
        """Geographies for indexing.

        Used in Elasticsearch indexing.
        """
        return [geo.name for geo in self.geographies.all()]  # type: ignore

    @property
    def formats_indexing(self) -> list[str]:
        """Formats for indexing.

        Used in Elasticsearch indexing.
        """
        formats: set[str] = set()
        for resource in self.resources.all():
            # Link-only (EXTERNAL) resources have no file details; skip them.
            file_details = getattr(resource, "resourcefiledetails", None)
            if file_details is not None and file_details.format:
                formats.add(file_details.format)
        return list(formats)

    @property
    def source_platform_indexing(self) -> Optional[str]:
        """Platform this dataset was imported from, or None for native datasets.

        Used in Elasticsearch indexing.
        """
        source = getattr(self, "source", None)
        return source.platform if source is not None else None

    @property
    def catalogs_indexing(self) -> list[str]:
        """Catalogs for indexing.

        Used in Elasticsearch indexing.
        """
        return [catalog.name for catalog in self.catalogs.all()]  # type: ignore

    @property
    def has_charts(self) -> bool:
        """Has published charts or chart images (draft ones are not shown publicly).

        Used in Elasticsearch indexing.
        """
        published = ChartStatus.PUBLISHED.value
        has_charts = self.resources.filter(resourcechartdetails__status=published).exists()
        has_chart_images = self.chart_images.filter(status=published).exists()
        return has_charts or has_chart_images

    @property
    def download_count(self) -> int:
        return (
            self.resources.aggregate(total_downloads=Sum("download_count"))["total_downloads"] or 0
        )

    @property
    def is_individual_dataset(self) -> bool:
        """Check if the dataset is an created by an individual."""
        return self.organization is None and self.user is not None

    @property
    def trending_score(self) -> float:
        """
        Calculate a trending score based on download count and recency.

        This score prioritizes datasets with recent download activity.
        Higher scores indicate more trending datasets.
        """
        from datetime import timedelta

        from django.db.models import ExpressionWrapper, F, fields
        from django.utils import timezone

        # Get recent downloads (last 30 days)
        thirty_days_ago = timezone.now() - timedelta(days=30)

        # Get resources with recent download activity
        recent_resources = self.resources.filter(modified__gte=thirty_days_ago)

        # Base score is the total download count
        base_score = self.download_count

        # If no recent activity, return a lower score
        if not recent_resources.exists():
            return float(base_score) * 0.1

        # Calculate recency factor (more recent = higher score)
        recent_downloads = recent_resources.aggregate(total=Sum("download_count"))["total"] or 0

        # Calculate trending score: base score + (recent downloads * recency factor)
        recency_factor = 2.0  # Weight for recent downloads
        trending_score = float(base_score) + (float(recent_downloads) * recency_factor)

        return trending_score

    def __str__(self) -> str:
        return self.title

    class Meta:
        verbose_name = "Dataset"
        verbose_name_plural = "Datasets"
        db_table = "dataset"
        ordering = ["-modified"]
