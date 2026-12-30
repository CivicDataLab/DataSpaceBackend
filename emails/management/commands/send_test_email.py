"""Send the branded test email, to check the useSend settings and the template.

python manage.py send_test_email                  # to USESEND_TO
python manage.py send_test_email you@example.org

Unlike Django's own ``sendtestemail`` it uses our template, and it obeys
EMAIL_ALLOWED_RECIPIENTS. Errors are shown instead of logged.
"""

from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser

from emails.backends import UseSendError
from emails.messages import CheckEmail
from emails.service import EmailSender


class Command(BaseCommand):
    help = "Send the branded test email to one address."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("to", nargs="?", help="Address to send to (default: USESEND_TO)")

    def handle(self, *args: Any, **options: Any) -> None:
        to = options["to"] or settings.USESEND_TO
        if not to:
            raise CommandError("Give an address, or set USESEND_TO.")
        if not EmailSender().is_allowed(to):
            raise CommandError("This address is not in EMAIL_ALLOWED_RECIPIENTS.")
        try:
            CheckEmail(to=to).build().send()
        except (UseSendError, OSError) as error:  # requests' and smtplib's errors are OSErrors
            raise CommandError(f"Could not send: {type(error).__name__}: {error}")
        self.stdout.write(
            self.style.SUCCESS("Handed over. useSend's dashboard shows whether it was delivered.")
        )
