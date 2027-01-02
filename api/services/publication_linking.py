"""
publication_linking
────────────────────
Helpers for pulling Resources into Use Cases and Collaboratives, and Events into
Collaboratives.

Resources are the first non-Dataset entity that can be linked. Another
organisation's must be PUBLISHED, like a public library; a draft can only be
linked into a container of its own organisation. Readers outside that
organisation see published ones only (api/utils/linked_items.py), so an
unpublished resource drops out of the public render.
"""

from typing import Any, List

from api.models import Event, Publication
from api.utils.enums import EventStatus, PublicationStatus
from api.utils.linked_items import shown_with_drafts
from api.utils.organization_access import can_list_organization
from api.utils.publish_access import may_publish


def _may_link_draft(item: Any, container: Any, user: Any) -> bool:
    return (
        item.organization_id is not None
        and item.organization_id == container.organization_id
        and can_list_organization(user, item.organization)
    )


def assert_linkable(items: List[Any], linked: Any, container: Any, user: Any, what: str) -> None:
    """Datasets and use cases going into an organisation's ``container`` are
    published, or drafts of that organisation. Links it already has are kept,
    and the organisation's publishers may link any item they can see.

    The caller has checked that the user may see each item.
    """
    if container.organization_id is None or may_publish(user, container):
        return
    kept = set(linked.values_list("pk", flat=True))
    for item in items:
        if item.status != "PUBLISHED" and item.pk not in kept:
            if not _may_link_draft(item, container, user):
                raise ValueError(f"Only a published {what}, or your organisation's, can be linked.")


def get_linkable_publication(publication_id: Any, container: Any, user: Any) -> Publication:
    """Load a resource that is allowed to be linked into ``container``, or raise."""
    try:
        publication = Publication.objects.get(id=publication_id)
    except Publication.DoesNotExist:
        raise ValueError(f"Resource {publication_id} does not exist.")
    if publication.status != PublicationStatus.PUBLISHED.value and not _may_link_draft(
        publication, container, user
    ):
        raise ValueError("Only a published resource can be linked.")
    return publication


def get_linkable_event(event_id: Any, container: Any, user: Any) -> Event:
    """Load an event that is allowed to be linked into ``container``, or raise."""
    try:
        event = Event.objects.get(id=event_id)
    except Event.DoesNotExist:
        raise ValueError(f"Event {event_id} does not exist.")
    if event.status != EventStatus.PUBLISHED.value and not _may_link_draft(event, container, user):
        raise ValueError("Only a published event can be linked.")
    return event


def linkable_publications(
    publication_ids: List[Any], container: Any, user: Any
) -> List[Publication]:
    """The given resources that may be linked into ``container`` (others dropped)."""
    return list(
        shown_with_drafts(
            Publication.objects.filter(id__in=publication_ids),
            user,
            container.organization,
            PublicationStatus.PUBLISHED,
        )
    )


def assert_can_manage_links(user: Any, owner_user: Any, organization: Any) -> None:
    """Raise unless the caller may edit this Use Case / Collaborative's links.

    Editing links changes the container, so it needs the container's own
    authorization: its owner, or an org member with the change role (superusers
    always). This is independent of the linked resource, so the intentional
    cross-org affordance — org B's use case linking org A's published resource —
    still works: the caller is authorized on *their own* use case.
    """
    if getattr(user, "is_superuser", False):
        return
    if not getattr(user, "is_authenticated", False):
        raise ValueError("Authentication required.")
    if owner_user and owner_user == user:
        return
    if organization:
        from authorization.models import OrganizationMembership

        membership = OrganizationMembership.objects.filter(
            user=user, organization=organization
        ).first()
        if membership and membership.role.can_change:
            return
    raise ValueError("You don't have permission to modify this.")
