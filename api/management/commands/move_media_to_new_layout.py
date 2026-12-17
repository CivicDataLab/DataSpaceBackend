"""Copy existing files to the current storage layout and point their rows at the copies.

    python manage.py move_media_to_new_layout                          # dry run
    python manage.py move_media_to_new_layout --only organization --limit 5 --execute
    python manage.py move_media_to_new_layout --execute                # everything

Uploads use the layout in api/utils/file_paths.py; files saved before it keep
working where they are, so running this is optional. Each file is copied to a
new name, then its row is switched to that name. Nothing is deleted: the old
object stays, so links already shared or held in the search index still open.
Every move is printed as ``model pk field: old -> new``; keep the output, it is
the only record of the old names.

Safe to re-run: rows already on the new layout are skipped, and a row whose file
is replaced while it is being copied keeps the replacement. Run it when nobody
is uploading datasets, since a data-table build that is reading a file treats a
changed name as a newer upload. Chart images keep their layout and are skipped.

Rows still carrying a ``files/`` prefix from the disk era whose file is not in
S3 are reported as missing; run ``migrate_media_to_s3`` for those first.
"""

import os
from collections import Counter
from typing import Any, Type

import structlog
from django.core.files import File
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import models

from api.management.commands.migrate_media_to_s3 import iter_file_fields
from api.models import Asset, ResourceChartImage, ResourceFileDetails
from api.utils.file_paths import ASSETS_FOLDER

logger = structlog.get_logger("dataspace.commands.move_media_to_new_layout")

# Assets were created with this layout; chart images were left as they are.
SKIPPED_MODELS = (Asset, ResourceChartImage)


def on_new_layout(instance: models.Model, name: str) -> bool:
    """Whether a stored name already follows api/utils/file_paths.py."""
    if isinstance(instance, ResourceFileDetails):
        resource = instance.resource
        return name.startswith(f"resources/{resource.dataset_id}/{resource.id}/")
    return name.startswith(f"{ASSETS_FOLDER}/")


class Command(BaseCommand):
    help = "Copy existing files to the current storage layout and update their rows."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--execute", action="store_true", help="Copy and update; without it, only report."
        )
        parser.add_argument("--only", help="One model, e.g. organization or resourcefiledetails")
        parser.add_argument("--limit", type=int, help="Stop after this many files")

    def handle(self, *args: Any, **options: Any) -> None:
        execute: bool = options["execute"]
        limit = options["limit"]
        if limit is not None and limit < 1:
            raise CommandError("--limit must be at least 1")

        fields = [(m, f) for m, f in iter_file_fields() if m not in SKIPPED_MODELS]
        if options["only"]:
            fields = [(m, f) for m, f in fields if m._meta.model_name == options["only"].lower()]
            if not fields:
                raise CommandError(f"No model with files to move is called {options['only']}")

        counts: Counter = Counter()
        for model, field in fields:
            pks = list(
                model._default_manager.exclude(**{field.name: ""})
                .exclude(**{f"{field.name}__isnull": True})
                .order_by("pk")
                .values_list("pk", flat=True)
            )
            for pk in pks:
                if limit is not None and counts["moved"] + counts["failed"] >= limit:
                    break
                try:
                    counts[self._move(model, field, pk, execute)] += 1
                except Exception as error:
                    counts["failed"] += 1
                    logger.error(
                        "media_move_failed",
                        model=model._meta.label,
                        pk=str(pk),
                        field=field.name,
                        error=str(error),
                    )

        summary = ", ".join(f"{key}={counts[key]}" for key in sorted(counts)) or "nothing to move"
        self.stdout.write(f"{'Done' if execute else 'Dry run'}: {summary}")
        if counts["failed"]:
            raise CommandError(f"{counts['failed']} file(s) failed")

    def _move(
        self, model: Type[models.Model], field: models.FileField, pk: Any, execute: bool
    ) -> str:
        """Move one row's file; return what happened, as a key for the summary."""
        instance = model._default_manager.filter(pk=pk).first()
        old_name = getattr(instance, field.name).name if instance else None
        if instance is None or not old_name:
            return "changed_meanwhile"
        if on_new_layout(instance, old_name):
            return "already_moved"

        storage = field.storage
        label = f"{model._meta.model_name} {pk} {field.name}"
        if not storage.exists(old_name):
            self.stdout.write(f"{label}: MISSING {old_name}")
            return "missing"

        new_name = field.generate_filename(instance, os.path.basename(old_name))
        if execute:
            with storage.open(old_name, "rb") as source:
                new_name = storage.save(new_name, File(source), max_length=field.max_length)
            try:
                # Matching the old name too keeps a file uploaded during the copy. update(), not
                # save(): the content is the same, so nothing needs re-hashing or re-indexing.
                updated = model._default_manager.filter(pk=pk, **{field.name: old_name}).update(
                    **{field.name: new_name}
                )
            except Exception:
                storage.delete(new_name)
                raise
            if not updated:
                storage.delete(new_name)
                return "changed_meanwhile"
        self.stdout.write(f"{label}: {old_name} -> {new_name}")
        return "moved"
