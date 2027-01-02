"""Datasets and use cases linked into a use case or collaborative.

Linking used to load the item by id alone, and the linked lists returned every
item: any signed-in user could link another organisation's draft into their own
collaborative and read it back there (GHSA-g2vp-m7hp-fcvv). Linking now accepts
only items the caller may view, and the lists show each reader only the items
they may view, with the same rules as `getDataset` and `useCase(pk)`. The
read-side filter also covers links made before this check existed.

Publications and events are linked once published, or while still drafts into a
container of their own organisation, so an editor can link them and then submit
both for review. Only that organisation's members are shown the drafts.
"""

from typing import Any, List, Optional

from django.db.models import Manager, Q, QuerySet
from strawberry.types import Info

from api.models import Dataset, UseCase
from api.utils.dataset_access import viewable_datasets_q
from api.utils.organization_access import can_list_organization
from api.utils.owned_item_access import viewable_items_q


def viewer(info: Info) -> Any:
    return getattr(info.context, "user", None)


def viewable_datasets(user: Any) -> "QuerySet[Dataset]":
    """Datasets this user may see: the only ones they may link."""
    return Dataset.objects.filter(viewable_datasets_q(user))


def viewable_use_cases(user: Any) -> "QuerySet[UseCase]":
    """Use cases this user may see: the only ones they may link."""
    return UseCase.objects.filter(viewable_items_q(user))


def find_linkable_dataset(user: Any, dataset_id: Any) -> Optional[Dataset]:
    """The dataset if this user may see it; a hidden draft is None, like a missing id."""
    return viewable_datasets(user).filter(id=dataset_id).first()


def shown_datasets(linked: "Manager[Dataset]", user: Any) -> "QuerySet[Dataset]":
    """Linked datasets this reader may see."""
    return linked.filter(viewable_datasets_q(user))


def shown_use_cases(linked: "Manager[UseCase]", user: Any) -> "QuerySet[UseCase]":
    """Linked use cases this reader may see."""
    return linked.filter(viewable_items_q(user))


def shown_with_drafts(
    items: "Manager[Any] | QuerySet[Any]", user: Any, organization: Any, published: str
) -> "QuerySet[Any]":
    """Published publications or events, plus the drafts of the container's own
    organisation for its members."""
    shown = Q(status=published)
    if organization is not None and can_list_organization(user, organization):
        shown |= Q(organization=organization)
    return items.filter(shown)


def hidden_links(linked: "Manager[Any]", visible: "QuerySet[Any]") -> List[Any]:
    """Linked items the caller cannot see, kept when they replace the list.

    The editor never received them, so a list they send cannot mention them;
    replacing with exactly that list would quietly drop other people's links.
    """
    return list(linked.exclude(pk__in=visible.values("pk")))
