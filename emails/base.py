"""What every email is: a category, a subject, a pair of templates and one recipient."""

from dataclasses import dataclass, fields
from enum import Enum
from typing import Any, ClassVar, Dict

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string


class Category(str, Enum):
    """Why someone gets an email; docs/email_guidelines.md has the rules for each."""

    ACCOUNT = "account"  # their own access or membership; can't be turned off
    ACTIVITY = "activity"  # someone involved them in a piece of work
    UPDATE = "update"  # news they can opt out of; needs an ``unsubscribe_url`` field


@dataclass(frozen=True, kw_only=True)
class BaseEmail:
    """One email to one person.

    A subclass sets the three class values and declares, as fields, what its
    templates and subject need.
    """

    category: ClassVar[Category]
    # File name in templates/emails/, without .html or .txt. Also names the email in logs.
    template: ClassVar[str]
    # Also shown as the heading. ``{field_name}`` is replaced with that field's value.
    subject: ClassVar[str]

    to: str

    def context(self) -> Dict[str, Any]:
        """Values for the templates: every field except the address, plus subject and site_url."""
        values = {field.name: getattr(self, field.name) for field in fields(self)}
        del values["to"]
        # Titles and names end up in subjects; a line break there is an invalid header.
        subject = " ".join(self.subject.format(**values).split())
        return {**values, "subject": subject, "site_url": settings.PUBLIC_SITE_URL.rstrip("/")}

    def build(self) -> EmailMultiAlternatives:
        """Render the HTML and text versions into a message ready to send."""
        context = self.context()
        message = EmailMultiAlternatives(
            subject=context["subject"],
            body=render_to_string(f"emails/{self.template}.txt", context).strip() + "\n",
            to=[self.to],
        )
        html = render_to_string(f"emails/{self.template}.html", context)
        message.attach_alternative(html, "text/html")
        return message
