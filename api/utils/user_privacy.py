"""Who may see a user's private profile fields.

Anyone may read a user's public profile (name, picture, bio, links, location):
datasets, use cases and publisher pages show who made them. The email address,
an email-shaped login name, the last login and organisation memberships are for
the user themselves, superusers, and people who work with them: members of a
shared organisation whose role can view it (the organisation's member list
shows emails). A resolver that has already checked a stronger right, such as
editing a publication, can mark a user row with ``SHOW_PRIVATE``.

User ids are sequential and login names are often email addresses, so without
this anyone could walk the ids and collect every address.
"""

from typing import Any, Dict, Optional, Set

from strawberry.types import Info

from authorization.models import OrganizationMembership

# Attribute a resolver sets on a (copied) user row to show its private fields.
SHOW_PRIVATE = "_show_private_profile"

_CACHE_ATTR = "_user_privacy_cache"


def _cache(info: Info) -> Dict[str, Any]:
    """Per-request cache: a list of users asks once per row."""
    context = info.context
    cache = getattr(context, _CACHE_ATTR, None)
    if cache is None:
        cache = {"targets": {}}
        try:
            setattr(context, _CACHE_ATTR, cache)
        except AttributeError:
            pass  # context that takes no attributes: just don't cache
    return cache


def _viewer(info: Info) -> Any:
    return getattr(info.context, "user", None)


def viewer_org_ids(info: Info) -> Set[Any]:
    """Organisations whose members the caller may list (role can view)."""
    cache = _cache(info)
    if "viewer_orgs" not in cache:
        viewer = _viewer(info)
        if not viewer or not getattr(viewer, "is_authenticated", False):
            cache["viewer_orgs"] = set()
        else:
            cache["viewer_orgs"] = set(
                OrganizationMembership.objects.filter(user=viewer, role__can_view=True).values_list(
                    "organization_id", flat=True
                )
            )
    viewer_orgs: Set[Any] = cache["viewer_orgs"]
    return viewer_orgs


def _target_org_ids(info: Info, user: Any) -> Set[Any]:
    targets = _cache(info)["targets"]
    if user.pk not in targets:
        targets[user.pk] = set(
            OrganizationMembership.objects.filter(user_id=user.pk).values_list(
                "organization_id", flat=True
            )
        )
    target_orgs: Set[Any] = targets[user.pk]
    return target_orgs


def sees_everything(info: Info, user: Any) -> bool:
    """The user themselves, a superuser, or a row a resolver marked."""
    if getattr(user, SHOW_PRIVATE, False):
        return True
    viewer = _viewer(info)
    if not viewer or not getattr(viewer, "is_authenticated", False):
        return False
    return bool(viewer.is_superuser or viewer.pk == user.pk)


def can_see_private(info: Info, user: Any) -> bool:
    """Whether the caller may read this user's private fields."""
    if sees_everything(info, user):
        return True
    if hasattr(user, "current_org_memberships"):
        # A row from userByOrganization: that resolver checked the caller may
        # list the organisation, and every row is one of its members.
        return True
    shared = viewer_org_ids(info)
    return bool(shared) and bool(shared & _target_org_ids(info, user))


def visible_membership_org_ids(info: Info, user: Any) -> Optional[Set[Any]]:
    """Organisations whose membership of this user the caller may see; None = all."""
    if sees_everything(info, user):
        return None
    return viewer_org_ids(info)


def public_login_name(username: str) -> str:
    """A login name as others may see it: an email address is never shown."""
    return "" if "@" in (username or "") else username


def public_display_name(username: str) -> str:
    """Name to show for someone with no first or last name, without their email."""
    return (username or "").split("@", 1)[0]
