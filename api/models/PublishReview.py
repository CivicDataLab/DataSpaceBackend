from django.conf import settings
from django.db import models
from django.db.models import Q

from api.utils.enums import ReviewAction, ReviewItemType, ReviewState


class PublishReview(models.Model):
    """A request to publish or unpublish an organisation's item; one row each.

    While the row is PENDING the item stays as it was: a draft for PUBLISH,
    published for UNPUBLISH. Rows are removed with the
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
    action = models.CharField(
        max_length=20, choices=ReviewAction.choices, default=ReviewAction.PUBLISH
    )
    # The submitter's reason for unpublishing; ``note`` is the reviewer's
    request_note = models.TextField(blank=True, default="")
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
    # The item's content when this was asked; api/services/review_snapshot.py
    snapshot = models.JSONField(null=True, blank=True, editable=False)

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
