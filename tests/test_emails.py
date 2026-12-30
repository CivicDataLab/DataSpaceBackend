"""Email module: what is composed, who gets it, and that failures stay contained.

Django's test runner swaps in an in-memory mail backend, so nothing is sent.
"""

import json
from pathlib import Path
from smtplib import SMTPRecipientsRefused
from typing import Any, List
from unittest.mock import patch

import pytest
import requests
from django.conf import settings as django_settings
from django.core import mail
from django.core.management import CommandError, call_command
from django.db import transaction

from emails.backends import UseSendBackend, UseSendError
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


def test_command_sends_and_reports_problems(settings: Any) -> None:
    call_command("send_test_email", "a@example.org")
    assert len(mail.outbox) == 1
    assert mail.outbox[0].subject == "Test email from CivicDataSpace"
    assert "This is a test email" in mail.outbox[0].body
    assert "This is a test email" in html_of(mail.outbox[0])

    with patch(SEND, side_effect=ConnectionRefusedError("refused")):
        with pytest.raises(CommandError, match="Could not send"):
            call_command("send_test_email", "a@example.org")

    settings.USESEND_TO = "default@example.org"
    call_command("send_test_email")
    assert mail.outbox[-1].to == ["default@example.org"]

    settings.USESEND_TO = ""
    with pytest.raises(CommandError, match="USESEND_TO"):
        call_command("send_test_email")

    settings.EMAIL_ALLOWED_RECIPIENTS = ["team@example.org"]
    with pytest.raises(CommandError, match="EMAIL_ALLOWED_RECIPIENTS"):
        call_command("send_test_email", "a@example.org")


class FakeUseSend:
    """Stands in for useSend's API: records requests, answers with ``status``."""

    def __init__(self, status: int = 200, body: Any = None) -> None:
        self.status, self.body = status, body
        self.calls: List[Any] = []

    def __call__(self, session: requests.Session, url: str, **kwargs: Any) -> requests.Response:
        self.calls.append((url, session.headers.get("Authorization"), kwargs))
        response = requests.Response()
        response.status_code, response.reason = self.status, "Reason"
        response._content = json.dumps(self.body or {}).encode()
        return response


@pytest.fixture
def usesend(settings: Any, monkeypatch: Any) -> FakeUseSend:
    settings.USESEND_API_KEY = "us_test"
    settings.USESEND_BASE_URL = "https://send.example/"
    fake = FakeUseSend()
    monkeypatch.setattr(requests.Session, "post", lambda self, url, **kw: fake(self, url, **kw))
    return fake


def test_backend_posts_the_whole_message(usesend: FakeUseSend, settings: Any) -> None:
    message = check().build()
    message.reply_to = ["help@example.org"]
    message.extra_headers = {"List-Unsubscribe": "<https://site.example/u>"}

    assert UseSendBackend().send_messages([message, message]) == 2

    url, authorization, kwargs = usesend.calls[0]
    assert len(usesend.calls) == 2
    assert url == "https://send.example/api/v1/emails"
    assert authorization == "Bearer us_test"
    assert kwargs["timeout"] == settings.EMAIL_TIMEOUT
    assert kwargs["allow_redirects"] is False
    assert kwargs["json"] == {
        "from": settings.DEFAULT_FROM_EMAIL,
        "to": ["a@example.org"],
        "subject": "Test email from CivicDataSpace",
        "text": message.body,
        "html": html_of(message),
        "replyTo": ["help@example.org"],
        "headers": {"List-Unsubscribe": "<https://site.example/u>"},
    }


@pytest.mark.parametrize("status", [302, 401, 500])
def test_backend_reports_a_refusal(usesend: FakeUseSend, status: int) -> None:
    usesend.status, usesend.body = status, {"error": {"code": "X", "message": "Not verified"}}

    with pytest.raises(UseSendError, match=f"{status}: Not verified"):
        UseSendBackend().send_messages([check().build()])
    assert UseSendBackend(fail_silently=True).send_messages([check().build()]) == 0


def test_backend_refuses_attachments_instead_of_dropping_them(usesend: FakeUseSend) -> None:
    message = check().build()
    message.attach("a.txt", "text")

    with pytest.raises(ValueError, match="Attachments"):
        UseSendBackend().send_messages([message])
    assert usesend.calls == []


def test_refusals_are_logged_without_their_details(
    usesend: FakeUseSend, settings: Any, django_capture_on_commit_callbacks: Any, db: Any
) -> None:
    settings.EMAIL_BACKEND = "emails.backends.UseSendBackend"
    usesend.status, usesend.body = 403, {"error": {"message": "a@example.org is blocked"}}

    with patch("emails.service.logger") as logger:
        with django_capture_on_commit_callbacks(execute=True):
            EmailSender().send_after_commit(check())

    assert logger.error.call_args.kwargs["code"] == 403
    assert "a@example.org" not in str(logger.mock_calls)
