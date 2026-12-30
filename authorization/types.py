from datetime import datetime
from typing import Any, Callable, List, Optional, cast

import strawberry
import strawberry_django
from strawberry import auto, lazy
from strawberry.types import Info

from api.types.base_type import BaseType
from api.types.type_organization import TypeOrganization
from api.types.type_sector import TypeSector  # type: ignore
from api.utils.user_privacy import (
    can_see_private,
    public_display_name,
    public_login_name,
    visible_membership_org_ids,
)
from authorization.models import OrganizationMembership, Role, User


@strawberry_django.type(Role, fields="__all__")
class TypeRole(BaseType):
    """Type for user role."""

    id: auto
    name: auto
    description: auto


@strawberry_django.type(OrganizationMembership)
class TypeOrganizationMembership(BaseType):
    """Type for organization membership."""

    organization: TypeOrganization
    role: TypeRole
    created_at: auto
    updated_at: auto


@strawberry_django.filter(User)
class UserFilter:
    """Filter for user."""

    id: Optional[strawberry.ID]
    username: Optional[str]
    email: Optional[str]


@strawberry_django.order(User)
class UserOrder:
    """Order for user."""

    username: auto
    first_name: auto
    last_name: auto
    date_joined: auto


@strawberry_django.type(
    User,
    # username, email and last_login are resolvers below: private to the
    # user and the people they work with (api/utils/user_privacy.py).
    fields=[
        "id",
        "first_name",
        "last_name",
        "bio",
        "profile_picture",
        "date_joined",
        "github_profile",
        "linkedin_profile",
        "twitter_profile",
        "location",
    ],
    filters=UserFilter,
    pagination=True,
    order=UserOrder,  # type: ignore
)
class TypeUser(BaseType):
    """Type for user."""

    @strawberry_django.field(only=["username"])
    def username(self, info: Info) -> str:
        """Login name; empty for others when it is an email address."""
        user = cast(User, self)
        if public_login_name(user.username) == user.username:
            return user.username  # not an address: public, no lookup needed
        return user.username if can_see_private(info, user) else ""

    @strawberry_django.field(only=["email"])
    def email(self, info: Info) -> str:
        """Email address; empty unless the caller may see private fields."""
        user = cast(User, self)
        return user.email if can_see_private(info, user) else ""

    @strawberry_django.field(only=["last_login"])
    def last_login(self, info: Info) -> Optional[datetime]:
        """Last sign-in; null unless the caller may see private fields."""
        user = cast(User, self)
        return user.last_login if can_see_private(info, user) else None

    @strawberry.field
    def organization_memberships(self, info: Info) -> List[TypeOrganizationMembership]:
        """Get organization memberships for this user.

        If current_org_memberships is prefetched (from user_by_organization query),
        returns only those memberships. Otherwise, returns the memberships the
        caller may see: all for the user and superusers, else only those in
        organisations whose members the caller may list.
        """
        try:
            # Check if we have prefetched current_org_memberships
            if hasattr(self, "current_org_memberships"):
                return TypeOrganizationMembership.from_django_list(self.current_org_memberships)

            # Otherwise, fall back to fetching the memberships the caller may see
            user_id = str(getattr(self, "id", None))
            queryset = OrganizationMembership.objects.filter(user_id=user_id)
            allowed = visible_membership_org_ids(info, self)
            if allowed is not None:
                queryset = queryset.filter(organization_id__in=allowed)
            return TypeOrganizationMembership.from_django_list(queryset)
        except Exception:
            return []

    @strawberry_django.field(only=["first_name", "last_name", "username"])
    def full_name(self, info: Info) -> str:
        """Get full name of the user."""
        first_name = getattr(self, "first_name", "")
        last_name = getattr(self, "last_name", "")
        if first_name and last_name:
            return f"{first_name} {last_name}"
        elif first_name:
            return first_name
        elif last_name:
            return last_name
        username = getattr(self, "username", "")
        if can_see_private(info, self):
            return username
        return public_display_name(username)

    @strawberry.field(description="Count of published datasets by this user")
    def published_datasets_count(self, info: Info) -> int:
        """Get count of published datasets for this user."""
        from api.models import Dataset
        from api.utils.enums import DatasetStatus

        try:
            user_id = getattr(self, "id", None)
            if not user_id:
                return 0

            # Count published datasets where this user is the creator
            return Dataset.objects.filter(
                user_id=user_id, status=DatasetStatus.PUBLISHED.value
            ).count()
        except Exception:
            return 0

    @strawberry.field(description="Count of published use cases by this user")
    def published_use_cases_count(self, info: Info) -> int:
        """Get count of published use cases for this user."""
        from api.models import UseCase
        from api.utils.enums import UseCaseStatus

        try:
            user_id = getattr(self, "id", None)
            if not user_id:
                return 0

            # Count published use cases where this user is the creator
            return UseCase.objects.filter(
                user_id=user_id, status=UseCaseStatus.PUBLISHED.value
            ).count()
        except Exception:
            return 0

    @strawberry.field(description="Count of sectors this user has contributed to")
    def contributed_sectors_count(self, info: Info) -> int:
        """Get count of sectors that this user has contributed to."""
        from api.models import Dataset, Sector, UseCase
        from api.utils.enums import DatasetStatus, UseCaseStatus

        try:
            user_id = getattr(self, "id", None)
            if not user_id:
                return 0

            # Get sectors from published datasets
            dataset_sectors = (
                Sector.objects.filter(
                    datasets__user_id=user_id,
                    datasets__status=DatasetStatus.PUBLISHED.value,
                )
                .values_list("id", flat=True)
                .distinct()
            )

            # Get sectors from published use cases
            usecase_sectors = (
                Sector.objects.filter(
                    usecases__user_id=user_id,
                    usecases__status=UseCaseStatus.PUBLISHED.value,
                )
                .values_list("id", flat=True)
                .distinct()
            )

            # Combine and deduplicate sectors
            sector_ids = set(dataset_sectors)
            sector_ids.update(usecase_sectors)

            return len(sector_ids)
        except Exception:
            return 0
