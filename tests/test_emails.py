"""Email module: what is composed, who gets it, and that failures stay contained.

Django's test runner swaps in an in-memory mail backend, so nothing is sent.
"""

from pathlib import Path
from smtplib import SMTPRecipientsRefused
from typing import Any
from unittest.mock import patch

import pytest
from django.conf import settings as django_settings
from django.core import mail
from django.db import transaction

from emails.messages import CheckEmail
from emails.service import EmailSender

TEMPLATES = Path(django_settings.BASE_DIR) / "emails/templates/emails"
SEND = "django.core.mail.backends.locmem.EmailBackend.send_messages"


@pytest.fixture(autouse=True)
def everyone_allowed(settings: Any) -> None:
    """A developer's .env may limit recipients; these tests must not depend on it."""
    settings.EMAIL_ALLOWED_RECIPIENTS = []


def check(to: str = "a@example.org") -> CheckEmail:
    return CheckEmail(to=to)


def html_of(email: Any) -> str:
    return str(email.alternatives[0][0])


def test_message_has_text_html_and_sender(settings: Any) -> None:
    settings.PUBLIC_SITE_URL = "https://site.example/"
    email = check().build()

    assert email.to == ["a@example.org"]
    assert email.from_email == settings.DEFAULT_FROM_EMAIL
    assert "Open CivicDataSpace: https://site.example\n" in email.body
    assert 'href="https://site.example"' in html_of(email)


@pytest.mark.parametrize("html_file", sorted(TEMPLATES.glob("*.html")), ids=lambda path: path.stem)
def test_every_template_is_a_complete_file_with_a_text_version(html_file: Path) -> None:
    html = html_file.read_text()
    text = html_file.with_suffix(".txt").read_text()

    assert "<!DOCTYPE html>" in html and "</html>" in html
    # A fixed address: the site URL can be localhost, which no inbox can load.
    assert 'src="https://civicdataspace.in/' in html and 'src="{{' not in html
    for source in (html, text):
        assert "{% extends" not in source and "{% include" not in source
    # Otherwise names and titles arrive as "R&amp;D" in the text version.
    assert text.startswith("{% autoescape off %}")


def test_sends_only_after_commit(django_capture_on_commit_callbacks: Any, db: Any) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        EmailSender().send_after_commit(check())
        assert mail.outbox == []
    assert len(mail.outbox) == 1


@pytest.mark.django_db(transaction=True)
def test_rolled_back_change_sends_nothing() -> None:
    with pytest.raises(RuntimeError), transaction.atomic():
        EmailSender().send_after_commit(check())
        raise RuntimeError
    assert mail.outbox == []


def test_blank_and_not_allowed_addresses_are_skipped(
    django_capture_on_commit_callbacks: Any, db: Any, settings: Any
) -> None:
    settings.EMAIL_ALLOWED_RECIPIENTS = ["Team@example.org"]
    with django_capture_on_commit_callbacks(execute=True):
        EmailSender().send_after_commit(
            check(""), check("user@example.org"), check("team@example.org")
        )
    assert [email.to for email in mail.outbox] == [["team@example.org"]]


def test_one_refused_address_does_not_stop_the_rest(
    django_capture_on_commit_callbacks: Any, db: Any
) -> None:
    refused = SMTPRecipientsRefused({"bad@example.org": (550, b"no")})
    with patch(SEND, side_effect=[refused, 1]) as send, patch("emails.service.logger") as logger:
        with django_capture_on_commit_callbacks(execute=True):
            EmailSender().send_after_commit(check("bad@example.org"), check())

    assert send.call_count == 2
    logger.error.assert_called_once()
    assert "bad@example.org" not in str(logger.mock_calls)


@pytest.mark.parametrize(
    "broken", ["emails.service.get_connection", "emails.base.render_to_string"]
)
def test_failures_never_raise(
    django_capture_on_commit_callbacks: Any, db: Any, broken: str
) -> None:
    with patch(broken, side_effect=ValueError), patch("emails.service.logger") as logger:
        with django_capture_on_commit_callbacks(execute=True):
            EmailSender().send_after_commit(check())
    logger.error.assert_called_once()
    assert mail.outbox == []
