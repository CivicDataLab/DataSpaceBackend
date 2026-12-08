"""Refill only the search indexes whose content definition changed.

Every create, update, delete, publish and unpublish already updates search as
it happens (signals). An index only needs refilling from the database when a
change alters what its entries hold: a new field, a new analyser, a different
``prepare_*`` value, or a different rule for which records are indexed.

Each search document carries ``search_version`` in code, and each index stores
in its mapping ``_meta`` the version it was last filled with. This command
refills an index (the same way ``search_index --populate`` does) when:

- the stored version differs from the code's (a rollback counts too: the index
  is refilled again on the next deploy),
- the index has no stored version (the first run, or an index a migration
  dropped and the deploy recreated), or
- the document sets ``refill_every_deploy`` (events: Luma cover images change
  without an event save).

A refill also reads a record first and writes it later, so an edit saved in
between would be overwritten with the older values. After each refill, records
changed since it started are written again from the database (repeated while
new changes keep arriving, up to ``CATCH_UP_ROUNDS``), so the last write is the
current one. Creates need nothing: the save writes the new entry itself and the
refill only adds. Documents whose model has no ``auto_now`` timestamp (users)
cannot tell what changed and skip this step.

Right after the refills, ``prune_search_index`` runs for every index that was
refilled: a refill reads records first and writes them later, so a record
deleted or unpublished meanwhile is written back (DataSpaceBackend#371). An
index that was not refilled has no such race and is left alone.

The version is stored only after a refill succeeds. A missing index is created
with its full mapping first, so Elasticsearch never guesses field types. Any
failure makes the command exit non-zero after trying every index, so the deploy
fails as it did when it refilled everything.

Before this, the deploy refilled every index on every deploy. That cost time on
every deploy and wrote back records deleted or unpublished while it ran
(DataSpaceBackend#371).

    python manage.py refill_search_indexes            # apply
    python manage.py refill_search_indexes --dry-run  # report only

Runs in scripts/ci-deploy.sh after migrations.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, List, Optional

import structlog
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import models
from django.utils import timezone
from django_elasticsearch_dsl.registries import registry

logger = structlog.get_logger("dataspace.search_refill")

VERSION_KEY = "search_version"
CATCH_UP_ROUNDS = 5
# Saves are timestamped by the web server, the refill by the release container:
# start a little early so a clock difference cannot skip an edit.
CLOCK_MARGIN = timedelta(minutes=1)


def changed_field(model: Any) -> Optional[str]:
    """The model's last-modified field (``auto_now``), or None."""
    for field in model._meta.concrete_fields:
        if isinstance(field, models.DateTimeField) and field.auto_now:
            return str(field.name)
    return None


def catch_up(document: Any, since: Any) -> int:
    """Rewrite entries for records saved since ``since``; returns how many rounds ran.

    Each round rewrites what changed since the previous round started, until a
    round finds nothing new, so an edit saved while the refill ran ends up with
    its current values in search.
    """
    field = changed_field(document.django.model)
    if field is None:
        return 0
    doc = document()
    since = since - CLOCK_MARGIN
    for round_number in range(1, CATCH_UP_ROUNDS + 1):
        started = timezone.now()
        changed = doc.get_queryset().filter(**{f"{field}__gte": since})
        if not changed.exists():
            return round_number - 1
        doc.update(changed.iterator())
        since = started
    return CATCH_UP_ROUNDS


def stored_version(es: Any, index_name: str) -> Optional[int]:
    """The version the index was last filled with, or None if never stamped."""
    mapping = es.indices.get_mapping(index=index_name)[index_name]["mappings"]
    return (mapping.get("_meta") or {}).get(VERSION_KEY)


def refill_reason(document: Any, stored: Optional[int]) -> Optional[str]:
    """Why the index needs refilling, or None when it is up to date."""
    wanted = document.search_version
    if stored is None:
        return f"no stored version, filling at version {wanted}"
    if stored != wanted:
        return f"version {stored} -> {wanted}"
    if getattr(document, "refill_every_deploy", False):
        return f"set to refill on every deploy, version {wanted}"
    return None


class Command(BaseCommand):
    help = "Refill search indexes whose search_version changed."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--dry-run", action="store_true", help="Report only.")

    def handle(self, *args: Any, **options: Any) -> None:
        dry_run = options["dry_run"]
        failed: List[str] = []
        refilled: List[str] = []
        documents = sorted(registry.get_documents(), key=lambda doc: doc._index._name)
        for document in documents:
            index_name = document._index._name
            try:
                es = document._get_connection()
                exists = es.indices.exists(index=index_name)
                stored = stored_version(es, index_name) if exists else None
                reason = refill_reason(document, stored)
                if reason is None:
                    self.stdout.write(f"{index_name}: up to date (version {stored})")
                    continue
                if dry_run:
                    self.stdout.write(f"{index_name}: would refill ({reason})")
                    continue

                if not exists:
                    document._index.create(using=es)
                refilled.append(index_name)  # also on failure: it may have written part
                doc = document()
                started = timezone.now()
                doc.update(doc.get_indexing_queryset())
                catch_up(document, started)
                es.indices.put_mapping(
                    index=index_name, meta={VERSION_KEY: document.search_version}
                )
                self.stdout.write(self.style.SUCCESS(f"{index_name}: refilled ({reason})"))
                logger.info("search_index_refilled", index=index_name, reason=reason)
            except Exception as exc:
                failed.append(index_name)
                self.stderr.write(f"{index_name}: refill failed, see log")
                logger.error("search_index_refill_failed", index=index_name, error=str(exc))

        if refilled:
            self.clean_up(refilled)
        if failed:
            raise CommandError(f"Search refill failed for: {', '.join(failed)}")

    def clean_up(self, indexes: List[str]) -> None:
        """Remove entries the refills wrote back for deleted or unpublished records."""
        try:
            call_command(
                "prune_search_index",
                *[f"--index={name}" for name in indexes],
                stdout=self.stdout,
                stderr=self.stderr,
            )
        except Exception as exc:  # the cleanup never fails a deploy
            self.stderr.write("search cleanup failed, see log")
            logger.error("search_prune_after_refill_failed", indexes=indexes, error=str(exc))
