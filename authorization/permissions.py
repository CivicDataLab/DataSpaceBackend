from typing import Any, Optional, Union, cast

from django.db.models import Q
from rest_framework import permissions
from strawberry.permission import BasePermission
from strawberry.types import Info

from api.models import (
    Collaborative,
    Dataset,
    Event,
    Organization,
    Publication,
    UseCase,
    UseCaseDashboard,
)
from api.utils.dataset_access import can_change_dataset
from api.utils.enums import EventStatus, PublicationStatus
from api.utils.organization_access import can_add_to_organization
from api.utils.owned_item_access import can_manage_item, find_by_id
from api.utils.public_links import parse_public_id
from api.utils.publish_access import require_publisher, require_unlocked
from authorization.models import DatasetPermission, OrganizationMembership, Role

# Roles that pass the publish operation's first check on an org publication or
# event. Only admins and owners actually publish (api/utils/publish_access.py);
# an editor gets that refusal instead of a generic one.
PUBLICATION_MANAGER_ROLE_NAMES = ["admin", "editor", "owner"]


# REST Framework Permissions
class IsOrganizationMember(permissions.BasePermission):
    """
    Permission class to check if a user is a member of the organization
    that owns the object being accessed.
    """

    def has_object_permission(self, request: Any, view: Any, obj: Any) -> bool:
        # If the user is a superuser, grant permission
        if request.user.is_superuser:
            return True

        # Get the organization from the object
        organization = self._get_organization(obj)
        if not organization:
            return False

        # Check if the user is a member of the organization
        return OrganizationMembership.objects.filter(
            user=request.user, organization=organization
        ).exists()

    def _get_organization(self, obj: Any) -> Optional[Organization]:
        """
        Get the organization from the object.
        Override this method in subclasses for specific object types.
        """
        if hasattr(obj, "organization"):
            return obj.organization  # type: ignore[attr-defined,no-any-return]
        return None


class HasOrganizationRole(permissions.BasePermission):
    """
    Permission class to check if a user has a specific role in the organization
    that owns the object being accessed.
    """

    def has_permission(self, request: Any, view: Any) -> bool:
        # For list views, check if user has access to any organization
        if request.user.is_superuser:
            return True

        # For organization-specific endpoints
        org_id = request.query_params.get("organization") or request.data.get("organization")
        if org_id:
            return OrganizationMembership.objects.filter(
                user=request.user, organization_id=org_id
            ).exists()  # type: ignore[no-any-return]

        # For general list views, allow if user belongs to any organization
        return OrganizationMembership.objects.filter(user=request.user).exists()

    def has_object_permission(self, request: Any, view: Any, obj: Any) -> bool:
        # If the user is a superuser, grant permission
        if request.user.is_superuser:
            return True

        # Get the organization from the object
        organization = self._get_organization(obj)
        if not organization:
            return False

        # Get the user's role in the organization
        try:
            membership = OrganizationMembership.objects.get(
                user=request.user, organization=organization
            )
            role = membership.role  # type: ignore[attr-defined]

            # Map the HTTP method to an action
            method = request.method.lower()
            action = self._get_action_from_method(method)

            # Check if the user's role allows the action
            if action == "view":
                return role.can_view  # type: ignore[attr-defined]
            elif action == "add":
                return role.can_add  # type: ignore[attr-defined]
            elif action == "change":
                return role.can_change  # type: ignore[attr-defined]
            elif action == "delete":
                return role.can_delete  # type: ignore[attr-defined]
            return False

        except OrganizationMembership.DoesNotExist:
            return False

    def _get_organization(self, obj: Any) -> Optional[Organization]:
        """
        Get the organization from the object.
        Override this method in subclasses for specific object types.
        """
        if hasattr(obj, "organization"):
            return obj.organization  # type: ignore[attr-defined,no-any-return]
        return None

    def _get_action_from_method(self, method: str) -> Optional[str]:
        """
        Map HTTP method to a permission action.
        """
        if method == "get":
            return "view"
        elif method == "post":
            return "add"
        elif method in ["put", "patch"]:
            return "change"
        elif method == "delete":
            return "delete"
        return None


# Strawberry GraphQL Permissions
class IsAuthenticated(BasePermission):
    """
    Permission class that checks if the user is authenticated.
    """

    message = "User is not authenticated"

    def has_permission(self, source: Any, info: Info, **kwargs: Any) -> bool:
        request = info.context
        return request.user.is_authenticated  # type: ignore[no-any-return]


class IsSuperuser(BasePermission):
    """Platform-wide records (sectors, SDGs, metadata fields, dataspaces): superusers only.

    Every organisation's datasets, use cases and filters use them, so no
    organisation role is enough to change them.
    """

    message = "You don't have permission to perform this action."

    def has_permission(self, source: Any, info: Info, **kwargs: Any) -> bool:
        user = info.context.user
        return bool(user.is_authenticated and user.is_superuser)


class IsOrganizationMemberGraphQL(BasePermission):  # type: ignore[misc]
    """
    Permission class to check if a user is a member of the organization
    that owns the object being accessed.
    """

    message = "User is not a member of the organization"

    def has_permission(self, source: Any, info: Info, **kwargs: Any) -> bool:
        request = info.context

        # If the user is a superuser, grant permission
        if request.user.is_superuser:
            return True

        # For queries/mutations that don't have a source yet (e.g., creating a new object)
        if source is None:
            # Check if organization_id is provided in the arguments
            organization_id = kwargs.get("organization_id")
            if organization_id:
                return OrganizationMembership.objects.filter(
                    user=request.user, organization_id=organization_id
                ).exists()
            return True  # If no organization specified, allow and check later

        # For queries/mutations that have a source (e.g., updating an existing object)
        organization = self._get_organization(source)
        if not organization:
            return False

        return OrganizationMembership.objects.filter(
            user=request.user, organization=organization
        ).exists()

    def _get_organization(self, obj: Any) -> Optional[Organization]:
        """
        Get the organization from the object.
        Override this method in subclasses for specific object types.
        """
        if hasattr(obj, "organization"):
            return obj.organization  # type: ignore[attr-defined,no-any-return]
        return None


class HasOrganizationRoleGraphQL(BasePermission):  # type: ignore[misc]
    """
    Permission class to check if a user has a specific role in the organization
    that owns the object being accessed.
    """

    message = "User does not have the required role in the organization"

    def __init__(self, operation: str = "view"):
        self.operation = operation

    def has_permission(self, source: Any, info: Info, **kwargs: Any) -> bool:
        request = info.context

        # If the user is a superuser, grant permission
        if request.user.is_superuser:
            return True

        # For queries/mutations that don't have a source yet (e.g., creating a new object)
        if source is None:
            # Check if organization_id is provided in the arguments
            organization_id = kwargs.get("organization_id")
            # Also check if organization is in the context
            organization = None
            if hasattr(info.context, "context") and isinstance(info.context.context, dict):
                organization = info.context.context.get("organization")

            if organization_id:
                try:
                    membership = OrganizationMembership.objects.get(
                        user=request.user, organization_id=organization_id
                    )
                    role = membership.role
                    return self._check_role_permission(role)  # type: ignore[no-any-return]
                except OrganizationMembership.DoesNotExist:
                    return False
            elif organization:
                try:
                    membership = OrganizationMembership.objects.get(
                        user=request.user, organization=organization
                    )
                    role = membership.role
                    return self._check_role_permission(role)  # type: ignore[no-any-return]
                except OrganizationMembership.DoesNotExist:
                    return False

            # If we're creating something that doesn't need organization permission yet,
            # we'll check later when the specific object is accessed
            return request.user.is_authenticated  # type: ignore[no-any-return]

        # For queries/mutations that have a source (e.g., updating an existing object)
        organization = self._get_organization(source)
        if not organization:
            return False

        try:
            membership = OrganizationMembership.objects.get(
                user=request.user, organization=organization
            )
            role = membership.role
            return self._check_role_permission(role)
        except OrganizationMembership.DoesNotExist:
            return False

    def _get_organization(self, obj: Any) -> Optional[Organization]:
        """
        Get the organization from the object.
        Override this method in subclasses for specific object types.
        """
        if hasattr(obj, "organization"):
            return obj.organization  # type: ignore[attr-defined,no-any-return]
        return None

    def _check_role_permission(self, role: Role) -> bool:
        """
        Check if the role has the required permission for the operation.
        """
        if self.operation == "view":
            return role.can_view
        elif self.operation == "add":
            return role.can_add
        elif self.operation == "change":
            return role.can_change
        elif self.operation == "delete":
            return role.can_delete
        return False


# Specialized permission classes for specific models
class DatasetPermissionGraphQL(HasOrganizationRoleGraphQL):  # type: ignore[misc]
    """
    Permission class specifically for Dataset objects.
    Also checks for dataset-specific permissions and user ownership.
    """

    def has_permission(self, source: Any, info: Info, **kwargs: Any) -> bool:
        # First check organization-level permissions
        if super().has_permission(source, info, **kwargs):
            return True

        # If not allowed at organization level, check dataset-specific permissions
        request = info.context

        # Check if user is authenticated before proceeding with permission checks
        if not hasattr(request, "user") or not request.user.is_authenticated:
            return False

        # For queries/mutations that don't have a source yet
        if source is None:
            dataset_id = kwargs.get("dataset_id")
            if not dataset_id:
                return False
            try:
                # Check if the user owns this dataset
                dataset = Dataset.objects.get(id=dataset_id)
                if dataset.user and dataset.user == request.user:
                    return True

                # If not owned by user, check dataset-specific permissions
                dataset_perm = DatasetPermission.objects.get(
                    user=request.user, dataset_id=dataset_id
                )
                role = dataset_perm.role
                return self._check_role_permission(role)
            except (Dataset.DoesNotExist, DatasetPermission.DoesNotExist):
                return False

        # For queries/mutations that have a source
        if hasattr(source, "id"):
            # Check if the user owns this dataset
            if hasattr(source, "user") and source.user == request.user:
                return True

            try:
                dataset_perm = DatasetPermission.objects.get(user=request.user, dataset=source)
                role = dataset_perm.role
                return self._check_role_permission(role)
            except DatasetPermission.DoesNotExist:
                return False

        return False


class UserDatasetPermission(BasePermission):
    """
    Permission class that allows users to access their own datasets.
    """

    message = "You don't have permission to access this dataset"

    def has_permission(self, source: Any, info: Info, **kwargs: Any) -> bool:
        request = info.context

        # Check if user is authenticated
        if not hasattr(request, "user") or not request.user.is_authenticated:
            return False

        # For queries/mutations that don't have a source yet
        if source is None:
            dataset_id = kwargs.get("dataset_id")
            if dataset_id:
                try:
                    dataset = Dataset.objects.get(id=dataset_id)
                    # Allow access if user owns the dataset
                    return bool(dataset.user == request.user)
                except Dataset.DoesNotExist:
                    pass  # Let the resolver handle the non-existent dataset
            return False

        # For queries/mutations that have a source
        if hasattr(source, "user"):
            # Allow access if user owns the dataset
            return bool(source.user == request.user)

        return False


class CreateDatasetPermission(BasePermission):
    """
    Permission class for dataset creation.
    Allows users to create datasets either as part of an organization (if they have the right role)
    or as individual users.
    """

    message = "You don't have permission to create a dataset"

    def has_permission(self, source: Any, info: Info, **kwargs: Any) -> bool:
        request = info.context

        # Check if user is authenticated - basic requirement for all dataset creation
        if not hasattr(request, "user") or not request.user.is_authenticated:
            return False

        # If creating in organization context, check organization permissions
        organization = info.context.context.get("organization")
        if organization:
            try:
                # Check if user has the 'add' permission in the organization
                membership = OrganizationMembership.objects.get(
                    user=request.user, organization=organization
                )
                role = membership.role
                return role.can_add
            except OrganizationMembership.DoesNotExist:
                return False

        # If not in organization context, any authenticated user can create their own dataset
        return True


class PublishDatasetPermission(BasePermission):
    """Permission class for publishing a dataset.
    Checks if the user has permission to publish the dataset.
    """

    message = "You don't have permission to publish/unpublish this dataset"

    def has_permission(self, source: Any, info: Info, **kwargs: Any) -> bool:
        request = info.context

        # Check if user is authenticated
        if not hasattr(request, "user") or not request.user.is_authenticated:
            return False

        # Superusers have access to everything
        if request.user.is_superuser:
            return True

        # Get the dataset ID from the arguments
        dataset_id = kwargs.get("dataset_id")
        if not dataset_id:
            return False

        dataset = Dataset.objects.filter(id=dataset_id).first()
        if not dataset:
            return False

        # Neither creating it nor a DatasetPermission lets anyone else publish
        # an organisation's dataset. Only someone who may edit it hears why: for
        # anyone else the answer is the same as for a missing id.
        if dataset.organization_id:
            if not can_change_dataset(request.user, dataset):
                return False
            require_publisher(request.user, dataset)
            return True

        # Check if user owns the dataset
        if dataset.user and dataset.user == request.user:
            return True

        # Check dataset-specific permissions
        dataset_perm = DatasetPermission.objects.filter(user=request.user, dataset=dataset).first()
        return bool(dataset_perm and dataset_perm.role.can_change)


# ---------------------------------------------------------------------------
# Publication (UI "Resource") permissions
#
# Mirrors Dataset's dedicated permission classes rather than AIModel's inline
# per-resolver role checks. Publication has no per-object share model, so the
# share-model fallback is dropped; the individual-owner branch is kept so an
# org-less publication's owner isn't denied.
# ---------------------------------------------------------------------------


def _resolve_publication_id(kwargs: Any) -> Optional[Any]:
    """Pull the target publication's id out of a mutation's arguments.

    Publish/unpublish/delete pass ``publication_id`` directly; update passes an
    input object carrying the id on ``.id``.
    """
    publication_id = kwargs.get("publication_id")
    if publication_id:
        return publication_id
    for input_key in ("input", "update_input"):
        payload = kwargs.get(input_key)
        if payload is not None and getattr(payload, "id", None):
            return payload.id
    # Block-scoped mutations pass a block id — resolve to its parent publication.
    block_id = kwargs.get("block_id")
    if block_id:
        from api.models import PublicationBlock

        block = PublicationBlock.objects.filter(id=block_id).first()
        if block:
            return block.publication_id
    return None


def _user_manages_publication(user: Any, publication: Publication, operation: str) -> bool:
    """Whether a user may perform ``operation`` on a publication.

    Owner (individual publications) always may; for org-owned publications the
    caller must be a member whose role grants the operation (``publish`` and
    ``change``/``delete`` map to the role's name / boolean flags).
    """
    if user.is_superuser:
        return True
    if publication.user and publication.user == user:
        return True
    if not publication.organization:
        return False

    membership = OrganizationMembership.objects.filter(
        user=user, organization=publication.organization
    ).first()
    if not membership:
        return False

    role = membership.role
    if operation == "publish":
        return role.name in PUBLICATION_MANAGER_ROLE_NAMES
    if operation == "delete":
        return role.can_delete
    return role.can_change


class PublicationPermissionGraphQL(BasePermission):  # type: ignore[misc]
    """Base publication mutation permission — keys on the publication id in kwargs."""

    message = "You don't have permission to modify this resource"
    operation = "change"

    def has_permission(self, source: Any, info: Info, **kwargs: Any) -> bool:
        user = info.context.user
        if not getattr(user, "is_authenticated", False):
            return False

        publication_id = _resolve_publication_id(kwargs)
        if not publication_id:
            return False

        try:
            publication = Publication.objects.get(id=publication_id)
        except Publication.DoesNotExist:
            return False

        if not _user_manages_publication(user, publication, self.operation):
            return False
        if self.operation != "publish":
            require_unlocked(user, publication)
        elif publication.organization_id:
            require_publisher(user, publication)
        return True


class ChangePublicationPermission(PublicationPermissionGraphQL):
    operation = "change"


class DeletePublicationPermission(PublicationPermissionGraphQL):
    message = "You don't have permission to delete this resource"
    operation = "delete"


class PublishPublicationPermission(PublicationPermissionGraphQL):
    message = "You don't have permission to publish this resource"
    operation = "publish"


class CreatePublicationPermission(BasePermission):  # type: ignore[misc]
    """Permission for creating a publication — mirrors CreateDatasetPermission.

    Any authenticated user may create an individual publication; creating inside
    an organization context requires the ``add`` role in that organization.
    """

    message = "You don't have permission to create a resource"

    def has_permission(self, source: Any, info: Info, **kwargs: Any) -> bool:
        user = info.context.user
        if not getattr(user, "is_authenticated", False):
            return False

        organization = info.context.context.get("organization")
        if organization:
            membership = OrganizationMembership.objects.filter(
                user=user, organization=organization
            ).first()
            return bool(membership and membership.role.can_add)

        return True


def find_publication(publication_id: Any, public_id: Optional[str]) -> Optional[Publication]:
    """The publication for a UUID, or for a public link (``urlSlug`` or ``publicId``)."""
    if publication_id:
        return Publication.objects.filter(id=publication_id).first()
    parsed = parse_public_id(public_id)
    return Publication.objects.filter(public_id=parsed).first() if parsed else None


class AllowPublishedPublications(BasePermission):  # type: ignore[misc]
    """Read gate for a single publication — mirrors AllowPublishedDatasets.

    A PUBLISHED publication is world-readable; a DRAFT is visible only to the
    owner, org members with view access, or a superuser.
    """

    message = "You need to be authenticated to access non-published resources"

    def has_permission(self, source: Any, info: Info, **kwargs: Any) -> bool:
        request = info.context
        publication_id = kwargs.get("publication_id")
        public_id = kwargs.get("public_id")

        if publication_id or public_id:
            publication = find_publication(publication_id, public_id)
            if publication is None:
                return True  # Let the resolver return a clean not-found.

            if publication.status == PublicationStatus.PUBLISHED.value:
                return True

            user = request.user
            if not user.is_authenticated:
                return False
            if user.is_superuser:
                return True
            if publication.user and publication.user == user:
                return True
            if publication.organization:
                membership = OrganizationMembership.objects.filter(
                    user=user, organization=publication.organization
                ).first()
                return bool(membership and membership.role.can_view)
            return False

        # No id in kwargs (e.g. object source) — published is public, else auth.
        if hasattr(source, "status"):
            if source.status == PublicationStatus.PUBLISHED.value:
                return True
        return bool(getattr(request, "user", None) and request.user.is_authenticated)


# ---------------------------------------------------------------------------
# Event permissions — same ownership rules as publications.
# ---------------------------------------------------------------------------


def _resolve_event_id(kwargs: Any) -> Optional[Any]:
    """Pull the target event id out of a mutation's arguments."""
    event_id = kwargs.get("event_id")
    if event_id:
        return event_id
    payload = kwargs.get("input")
    if payload is not None and getattr(payload, "id", None):
        return payload.id
    return None


def _user_manages_event(user: Any, event: Event, operation: str) -> bool:
    """Whether a user may perform ``operation`` on an event."""
    if user.is_superuser:
        return True
    if event.user and event.user == user:
        return True
    if not event.organization:
        return False

    membership = OrganizationMembership.objects.filter(
        user=user, organization=event.organization
    ).first()
    if not membership:
        return False

    role = membership.role
    if operation == "publish":
        return role.name in PUBLICATION_MANAGER_ROLE_NAMES
    if operation == "delete":
        return role.can_delete
    return role.can_change


class EventPermissionGraphQL(BasePermission):  # type: ignore[misc]
    """Base event mutation permission — keys on the event id in kwargs."""

    message = "You don't have permission to modify this event"
    operation = "change"

    def has_permission(self, source: Any, info: Info, **kwargs: Any) -> bool:
        user = info.context.user
        if not getattr(user, "is_authenticated", False):
            return False

        event_id = _resolve_event_id(kwargs)
        if not event_id:
            return False

        try:
            event = Event.objects.get(id=event_id)
        except Event.DoesNotExist:
            return False

        if not _user_manages_event(user, event, self.operation):
            return False
        if self.operation != "publish":
            require_unlocked(user, event)
        elif event.organization_id:
            require_publisher(user, event)
        return True


class ChangeEventPermission(EventPermissionGraphQL):
    operation = "change"


class DeleteEventPermission(EventPermissionGraphQL):
    message = "You don't have permission to delete this event"
    operation = "delete"


class PublishEventPermission(EventPermissionGraphQL):
    message = "You don't have permission to publish this event"
    operation = "publish"


class CreateEventPermission(BasePermission):  # type: ignore[misc]
    """Any authenticated user may create an individual event.

    Creating inside an organization requires the ``add`` role.
    """

    message = "You don't have permission to create an event"

    def has_permission(self, source: Any, info: Info, **kwargs: Any) -> bool:
        user = info.context.user
        if not getattr(user, "is_authenticated", False):
            return False

        organization = info.context.context.get("organization")
        if organization:
            membership = OrganizationMembership.objects.filter(
                user=user, organization=organization
            ).first()
            return bool(membership and membership.role.can_add)

        return True


class CreateInOrganizationPermission(BasePermission):  # type: ignore[misc]
    """Creating an individual item needs a signed-in user; creating one owned by
    the organisation in the request header needs the ``add`` role there."""

    message = "You don't have permission to create this"

    def has_permission(self, source: Any, info: Info, **kwargs: Any) -> bool:
        user = info.context.user
        if not getattr(user, "is_authenticated", False):
            return False
        organization = info.context.context.get("organization")
        if organization:
            return can_add_to_organization(user, organization)
        return True


class CreateUseCasePermission(CreateInOrganizationPermission):
    message = "You don't have permission to create a use case"


class CreateCollaborativePermission(CreateInOrganizationPermission):
    message = "You don't have permission to create a collaborative"


class CreateAIModelPermission(CreateInOrganizationPermission):
    message = "You don't have permission to create an AI model"


# ---------------------------------------------------------------------------
# Use case and collaborative changes: the item named in the arguments decides,
# not the organisation header (rules in api/utils/owned_item_access.py).
# ---------------------------------------------------------------------------


def _input_id(kwargs: Any, *keys: str) -> Optional[Any]:
    """The ``id`` of the first input object present in the arguments."""
    for key in keys:
        payload = kwargs.get(key)
        if payload is not None and getattr(payload, "id", None):
            return payload.id
    return None


class OwnedItemPermission(BasePermission):  # type: ignore[misc]
    """Base for mutations on one use case or collaborative.

    Subclasses say which item the call touches; the caller needs ``operation``
    rights on it. A missing item is refused like a forbidden one, so a refusal
    does not tell whether an id exists. Publishing an organisation's item needs
    its publisher role, and everyone else is locked out of one that is published
    or in review (api/utils/publish_access.py).
    """

    message = "You don't have permission to change this"
    operation = "change"

    def item(self, kwargs: Any) -> Optional[Any]:
        raise NotImplementedError

    def has_permission(self, source: Any, info: Info, **kwargs: Any) -> bool:
        user = info.context.user
        if not getattr(user, "is_authenticated", False):
            return False
        if user.is_superuser:
            return True
        item = self.item(kwargs)
        if item is None:
            return False
        # Rights first, so that only someone who may edit the item hears why it
        # is refused: for anyone else the answer is the same as for a missing id.
        right = "change" if self.operation == "publish" else self.operation
        if not can_manage_item(user, item, right):
            return False
        if self.operation != "publish":
            require_unlocked(user, item)
        elif item.organization_id:
            require_publisher(user, item)
        return True


class ChangeUseCasePermission(OwnedItemPermission):
    message = "You don't have permission to change this use case"

    def item(self, kwargs: Any) -> Optional[Any]:
        use_case_id = kwargs.get("use_case_id") or _input_id(
            kwargs, "data", "update_metadata_input"
        )
        return find_by_id(UseCase, use_case_id)


class PublishUseCasePermission(ChangeUseCasePermission):
    """Publishing and unpublishing."""

    operation = "publish"


class DeleteUseCasePermission(ChangeUseCasePermission):
    message = "You don't have permission to delete this use case"
    operation = "delete"


class ChangeCollaborativePermission(OwnedItemPermission):
    message = "You don't have permission to change this collaborative"

    def item(self, kwargs: Any) -> Optional[Any]:
        collaborative_id = kwargs.get("collaborative_id") or _input_id(
            kwargs, "data", "update_metadata_input"
        )
        return find_by_id(Collaborative, collaborative_id)


class PublishCollaborativePermission(ChangeCollaborativePermission):
    """Publishing and unpublishing."""

    operation = "publish"


class DeleteCollaborativePermission(ChangeCollaborativePermission):
    message = "You don't have permission to delete this collaborative"
    operation = "delete"


class ChangeUseCaseDashboardPermission(OwnedItemPermission):
    """Dashboards belong to a use case: changing them needs change rights on it."""

    message = "You don't have permission to change this use case's dashboards"

    def item(self, kwargs: Any) -> Optional[Any]:
        use_case_id = kwargs.get("usecase_id") or getattr(kwargs.get("input"), "usecase_id", None)
        if use_case_id:
            return find_by_id(UseCase, use_case_id)
        dashboard = find_by_id(UseCaseDashboard, kwargs.get("id"))
        return dashboard.usecase if dashboard else None


class AllowPublishedEvents(BasePermission):  # type: ignore[misc]
    """A published event is world-readable. A draft is visible to its owner."""

    message = "You need to be authenticated to access non-published events"

    def has_permission(self, source: Any, info: Info, **kwargs: Any) -> bool:
        request = info.context
        event_id = kwargs.get("event_id")

        if event_id:
            try:
                event = Event.objects.get(id=event_id)
            except Event.DoesNotExist:
                return True

            if event.status == EventStatus.PUBLISHED.value:
                return True

            user = request.user
            if not user.is_authenticated:
                return False
            if user.is_superuser:
                return True
            if event.user and event.user == user:
                return True
            if event.organization:
                membership = OrganizationMembership.objects.filter(
                    user=user, organization=event.organization
                ).first()
                return bool(membership and membership.role.can_view)
            return False

        return bool(getattr(request, "user", None) and request.user.is_authenticated)
