"""Hand emails to useSend.

useSend owns the queue, delivery and history, so this only passes messages on
through Django's mail backend (EMAIL_BACKEND, see emails/backends.py). There is no queue or retry here: if useSend cannot be reached, the
email is lost and the failure is logged.
"""

from typing import Sequence

import structlog
from django.conf import settings
from django.core.mail import get_connection
from django.db import transaction

from emails.base import BaseEmail

logger = structlog.getLogger(__name__)


class EmailSender:
    """Sends emails, limited to EMAIL_ALLOWED_RECIPIENTS where that is set.

    EmailSender().send_after_commit(OrganizationAddedEmail(to=user.email, ...))
    """

    def __init__(self) -> None:
        self.allowed = {
            address.strip().lower()
            for address in settings.EMAIL_ALLOWED_RECIPIENTS
            if address.strip()
        }

    def is_allowed(self, address: str) -> bool:
        """Whether this environment may email the address; an empty list allows everyone."""
        return not self.allowed or address.strip().lower() in self.allowed

    def send_after_commit(self, *emails: BaseEmail) -> None:
        """Send once the current transaction commits; never raises.

        A rolled-back change sends nothing, and an email problem cannot fail
        the change that caused it.
        """
        transaction.on_commit(lambda: self._send_all(emails))

    def _send_all(self, emails: Sequence[BaseEmail]) -> None:
        sendable = [email for email in emails if self._should_send(email)]
        if not sendable:
            return
        try:
            with get_connection() as connection:
                for email in sendable:
                    # One bad address or template must not stop the others.
                    try:
                        message = email.build()
                        message.connection = connection
                        message.send()
                    except Exception as error:
                        self._log_failure(error, [email])
                    else:
                        logger.info(
                            "email_handed_over",
                            template=email.template,
                            category=email.category.value,
                        )
        except Exception as error:
            self._log_failure(error, sendable)

    def _should_send(self, email: BaseEmail) -> bool:
        if not email.to:
            return False
        if not self.is_allowed(email.to):
            logger.info("email_recipient_not_allowed", template=email.template)
            return False
        return True

    @staticmethod
    def _log_failure(error: Exception, emails: Sequence[BaseEmail]) -> None:
        # Not str(error): it can repeat the recipient's address.
        logger.error(
            "email_failed",
            templates=sorted({email.template for email in emails}),
            count=len(emails),
            error=type(error).__name__,
            code=getattr(error, "status_code", None) or getattr(error, "smtp_code", None),
        )
