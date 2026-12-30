"""Every email this backend can send, one class each.

Read docs/email_guidelines.md before adding or rewording one.
"""

from dataclasses import dataclass
from datetime import date
from typing import Optional

from emails.base import BaseEmail, Category


@dataclass(frozen=True, kw_only=True)
class CheckEmail(BaseEmail):
    """The test email behind ``manage.py send_test_email``."""

    category = Category.ACCOUNT
    template = "test"
    subject = "Test email from CivicDataSpace"


@dataclass(frozen=True, kw_only=True)
class OrganizationEmail(BaseEmail):
    """Shared by emails about someone's place in an organization."""

    category = Category.ACCOUNT

    actor_name: str  # who made the change
    organization_name: str


@dataclass(frozen=True, kw_only=True)
class OrganizationAddedEmail(OrganizationEmail):
    template = "organization_added"
    subject = "{actor_name} added you to {organization_name}"

    role_name: str
    organization_url: str


@dataclass(frozen=True, kw_only=True)
class OrganizationRoleChangedEmail(OrganizationEmail):
    template = "organization_role_changed"
    subject = "Your role in {organization_name} is now {new_role_name}"

    old_role_name: str
    new_role_name: str
    organization_url: str


@dataclass(frozen=True, kw_only=True)
class OrganizationInviteEmail(OrganizationEmail):
    """An invite to join, for people with or without an account."""

    template = "organization_invite"
    subject = "{actor_name} invited you to join {organization_name}"

    role_name: str
    invite_url: str
    expires_on: date


@dataclass(frozen=True, kw_only=True)
class ItemEmail(BaseEmail):
    """Shared by emails about a use case, collaborative or publication."""

    item_type: str  # as read in a sentence: "use case", "collaborative", "publication"
    item_title: str


@dataclass(frozen=True, kw_only=True)
class ContributorAddedEmail(ItemEmail):
    category = Category.ACTIVITY
    template = "contributor_added"
    subject = "{actor_name} added you as a contributor to {item_title}"

    actor_name: str
    item_url: Optional[str] = None  # None for a draft: the person may not be able to open it


@dataclass(frozen=True, kw_only=True)
class ItemPublishedEmail(ItemEmail):
    """Don't send yet: unsubscribing is not built."""

    category = Category.UPDATE
    template = "item_published"
    subject = "{item_title} is now published"

    item_url: str
    unsubscribe_url: str
