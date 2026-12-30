"""Django email backend for useSend's web API.

Chosen by the EMAIL_BACKEND setting, so nothing else knows how email leaves:
SMTP, the console and tests' in-memory mailbox are the same one-line swap.
"""

from typing import Any, Dict, List, Optional, Sequence

import requests
from django.conf import settings
from django.core.mail import EmailMessage, EmailMultiAlternatives
from django.core.mail.backends.base import BaseEmailBackend


class UseSendError(Exception):
    """useSend answered, but did not accept the email."""

    def __init__(self, status_code: int, detail: str) -> None:
        self.status_code = status_code
        # May repeat an address: show it to an operator, don't log it.
        self.detail = detail
        super().__init__(f"useSend answered {status_code}: {detail}")


class UseSendBackend(BaseEmailBackend):
    """Hands each message to useSend, which queues, sends and tracks it."""

    def __init__(self, fail_silently: bool = False, **kwargs: Any) -> None:
        super().__init__(fail_silently=fail_silently, **kwargs)
        self.session: Optional[requests.Session] = None

    def open(self) -> bool:
        """Start a session, so several emails share one connection."""
        if self.session is not None:
            return False
        self.session = requests.Session()
        self.session.headers["Authorization"] = f"Bearer {settings.USESEND_API_KEY}"
        return True

    def close(self) -> None:
        if self.session is not None:
            self.session.close()
            self.session = None

    def send_messages(self, email_messages: Sequence[EmailMessage]) -> int:
        """Send the messages and return how many useSend accepted."""
        opened_here = self.open()
        sent = 0
        try:
            for message in email_messages:
                if not message.recipients():
                    continue
                try:
                    self._post(self._payload(message))
                    sent += 1
                except (requests.RequestException, UseSendError):
                    if not self.fail_silently:
                        raise
        finally:
            if opened_here:
                self.close()
        return sent

    def _post(self, payload: Dict[str, Any]) -> None:
        assert self.session is not None  # send_messages opened it
        response = self.session.post(
            f"{settings.USESEND_BASE_URL.rstrip('/')}/api/v1/emails",
            json=payload,
            timeout=settings.EMAIL_TIMEOUT,
            # A redirect would turn the POST into a GET that looks successful.
            allow_redirects=False,
        )
        if response.status_code != 200:
            raise UseSendError(response.status_code, self._detail(response))

    @staticmethod
    def _detail(response: requests.Response) -> str:
        try:
            return str(response.json()["error"]["message"])
        except (ValueError, KeyError, TypeError):
            return response.reason or "no details given"

    @staticmethod
    def _payload(message: EmailMessage) -> Dict[str, Any]:
        if message.attachments:
            raise ValueError("Attachments are not supported by UseSendBackend yet.")
        payload: Dict[str, Any] = {
            "from": message.from_email,
            "to": list(message.to),
            "subject": message.subject,
            "text": message.body,
        }
        optional: Dict[str, List[str]] = {
            "cc": list(message.cc),
            "bcc": list(message.bcc),
            "replyTo": list(message.reply_to),
        }
        payload.update({name: value for name, value in optional.items() if value})
        if message.extra_headers:
            payload["headers"] = dict(message.extra_headers)
        if isinstance(message, EmailMultiAlternatives):
            for content, mimetype in message.alternatives:
                if mimetype == "text/html":
                    payload["html"] = content
        return payload
