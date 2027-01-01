"""Deleting an item removes its publish reviews, including cascaded deletes."""

from typing import Any

from django.db.models.signals import post_delete

from api.models import (
    AIModel,
    Collaborative,
    Dataset,
    Event,
    Publication,
    ResourceChartDetails,
    ResourceChartImage,
    UseCase,
)
from api.utils.publish_access import reviews_of


def remove_reviews(sender: Any, instance: Any, **kwargs: Any) -> None:
    reviews_of(instance).delete()


# Deleting a prompt dataset also sends this for its Dataset parent.
REVIEWED: tuple = (
    Dataset,
    AIModel,
    UseCase,
    Collaborative,
    Publication,
    Event,
    ResourceChartDetails,
    ResourceChartImage,
)
for model in REVIEWED:
    post_delete.connect(remove_reviews, sender=model, dispatch_uid=f"reviews_{model.__name__}")
