from django.conf import settings
from django.db import models
from django.utils import timezone

from api.utils.enums import ActivityAction, ActivityItemType


class OrgActivity(models.Model):
    """One action on an organisation's items, for its admins to read.

    Names only, never values. Rows outlive the item, the member and the
    organisation, and are removed after a year (api/services/activity_log.py).
    """

    organization = models.ForeignKey(
        "api.Organization", on_delete=models.SET_NULL, null=True, related_name="+"
    )
    # Null for downloads by people outside the organisation
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    actor_name = models.CharField(max_length=300)
    action = models.CharField(max_length=20, choices=ActivityAction.choices)
    item_type = models.CharField(max_length=20, choices=ActivityItemType.choices)
    # Text because items have UUID or integer ids
    item_id = models.CharField(max_length=36)
    item_name = models.CharField(max_length=500, blank=True, default="")
    changed_fields = models.JSONField(default=list, blank=True)
    count = models.PositiveIntegerField(default=1)
    # Not auto_now_add: a merged edit or download moves it to the latest time
    created_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"{self.action} {self.item_type} {self.item_id}"

    class Meta:
        db_table = "org_activity"
        indexes = [
            models.Index(fields=["organization", "-created_at"], name="org_activity_org_idx"),
            models.Index(
                fields=["organization", "actor", "-created_at"], name="org_activity_actor_idx"
            ),
            models.Index(fields=["created_at"], name="org_activity_age_idx"),
        ]
