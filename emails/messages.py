"""Every email this backend can send, one class each.

Read docs/email_guidelines.md before adding or rewording one.
"""

from dataclasses import dataclass

from emails.base import BaseEmail, Category


@dataclass(frozen=True, kw_only=True)
class CheckEmail(BaseEmail):
    """The test email behind ``manage.py send_test_email``."""

    category = Category.ACCOUNT
    template = "test"
    subject = "Test email from CivicDataSpace"
