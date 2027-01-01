from django.conf import settings
from django.db import models
from django.db.models import Q

from api.utils.enums import ReviewItemType, ReviewState


class PublishReview(models.Model):
    """A request to publish an organisation's item; one row per submission.

    The item stays a draft while the row is PENDING. Rows are removed with the
    item (api/signals/publish_review_signals.py).
    """

    item_type = models.CharField(max_length=20, choices=ReviewItemType.choices)
    # Text because items have UUID or integer ids
    item_id = models.CharField(max_length=36)
    organization = models.ForeignKey(
        "api.Organization", on_delete=models.CASCADE, related_name="publish_reviews"
    )
    state = models.CharField(
        max_length=20, choices=ReviewState.choices, default=ReviewState.PENDING
    )
    note = models.TextField(blank=True, default="")
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    submitted_at = models.DateTimeField(auto_now_add=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return f"{self.item_type} {self.item_id} {self.state}"

    class Meta:
        db_table = "publish_review"
        indexes = [models.Index(fields=["item_type", "item_id"], name="publish_review_item_idx")]
        constraints = [
            models.UniqueConstraint(
                fields=["item_type", "item_id"],
                condition=Q(state=ReviewState.PENDING),
                name="one_pending_review_per_item",
            )
        ]
