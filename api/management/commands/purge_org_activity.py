from typing import Any

from django.core.management.base import BaseCommand

from api.services.activity_log import purge


class Command(BaseCommand):
    help = "Delete organisation activity older than the retention period (365 days)."

    def handle(self, *args: Any, **options: Any) -> None:
        self.stdout.write(f"Deleted {purge()} rows.")
