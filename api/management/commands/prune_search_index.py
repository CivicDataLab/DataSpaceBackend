"""Remove search entries whose record no longer belongs in search.

The deploy's release step refills indexes (``refill_search_indexes``) while
the old server is still answering requests. The refill reads published
records first and writes them seconds later, so a record unpublished or deleted
in between is written back as it was, and nothing ever removes it: the refill
only adds and overwrites. Dev search kept deleted collaboratives this way
(DataSpaceBackend#371), and also held deleted AI models and a deleted dataset
written at other times; the check below removes an entry whatever left it.

For every registered search document this command lists the ids in its index,
loads those records and keeps an entry only when the record exists and passes
the same rule the refill uses (``get_queryset`` plus ``should_index_object``).
The rest are deleted. Ids are checked against the database a second time right
before deleting, and each delete only applies to the entry as it was listed
(``if_seq_no``), so a record published meanwhile keeps its entry.

It never fails the process: problems are logged per index. When more than half
of an index with more than ``SAFETY_MIN`` entries looks stale, it removes nothing
there and warns, since that points at a configuration problem rather than a few
left-over entries.

    python manage.py prune_search_index            # apply
    python manage.py prune_search_index --dry-run  # report only
    python manage.py prune_search_index --index collaborative  # one index

Run by refill_search_indexes for every index it refilled, right after the
refills: the race exists only while an index is being refilled.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Set, Tuple, cast

import structlog
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand
from django_elasticsearch_dsl.registries import registry
from elasticsearch.helpers import bulk, scan

logger = structlog.get_logger("dataspace.search_prune")

CHUNK = 1000
SAFETY_MIN = 10


Versions = Dict[str, Tuple[int, int]]


def indexed_ids(es: Any, index_name: str) -> Versions:
    """Every entry id in the index with its write version, without the entries."""
    hits = scan(
        es,
        index=index_name,
        query={"query": {"match_all": {}}},
        _source=False,
        seq_no_primary_term=True,
    )
    return {hit["_id"]: (hit["_seq_no"], hit["_primary_term"]) for hit in hits}


def stale_ids(document: Any, ids: Iterable[str]) -> List[str]:
    """The ids whose record is missing or must not be in search."""
    doc = document()
    pk_field = document.django.model._meta.pk
    stale: List[str] = []
    ids = list(ids)
    for start in range(0, len(ids), CHUNK):
        chunk = ids[start : start + CHUNK]
        valid = {}
        for entry_id in chunk:
            try:
                valid[str(pk_field.to_python(entry_id))] = entry_id
            except (ValidationError, ValueError, TypeError):
                stale.append(entry_id)  # not an id this model can have
        kept: Set[str] = {
            str(obj.pk)
            for obj in doc.get_queryset().filter(pk__in=list(valid))
            if doc.should_index_object(obj)
        }
        stale.extend(entry_id for pk, entry_id in valid.items() if pk not in kept)
    return stale


def delete_entries(es: Any, index_name: str, versions: Versions) -> List[str]:
    """Delete each entry only if it was not rewritten since it was listed.

    Returns the ids removed. An entry already gone counts as removed; one written
    again since (409, e.g. its record was just published) is kept.
    """
    actions = (
        {
            "_op_type": "delete",
            "_index": index_name,
            "_id": entry_id,
            "if_seq_no": seq_no,
            "if_primary_term": term,
        }
        for entry_id, (seq_no, term) in versions.items()
    )
    _, errors = bulk(es, actions, raise_on_error=False, refresh=True)
    kept = set()
    for error in cast(List[Dict[str, Any]], errors):
        item = error["delete"]
        if item.get("status") != 404:
            kept.add(item["_id"])
            if item.get("status") != 409:
                logger.warning("search_prune_delete_failed", index=index_name, id=item["_id"])
    return sorted(set(versions) - kept)


class Command(BaseCommand):
    help = "Remove search entries whose record is deleted or no longer published."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--dry-run", action="store_true", help="Report only; change nothing.")
        parser.add_argument(
            "--index",
            action="append",
            dest="indexes",
            help="Only this index (repeatable). Default: every registered index.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        dry_run = options["dry_run"]
        only = set(options.get("indexes") or [])
        for document in sorted(registry.get_documents(), key=lambda d: d._index._name):
            index_name = document._index._name
            if only and index_name not in only:
                continue
            try:
                es = document._get_connection()
                if not es.indices.exists(index=index_name):
                    self.stdout.write(f"{index_name}: no index, skipped")
                    continue
                versions = indexed_ids(es, index_name)
                ids = list(versions)
                stale = stale_ids(document, ids)
                if not stale:
                    self.stdout.write(f"{index_name}: {len(ids)} entries, none stale")
                    continue
                if len(stale) > SAFETY_MIN and len(stale) * 2 > len(ids):
                    self.stdout.write(
                        self.style.WARNING(
                            f"{index_name}: {len(stale)} of {len(ids)} entries look stale; "
                            "removed nothing, check the index by hand"
                        )
                    )
                    logger.warning(
                        "search_prune_too_many", index=index_name, stale=len(stale), total=len(ids)
                    )
                    continue
                if dry_run:
                    self.stdout.write(f"{index_name}: would remove {sorted(stale)}")
                    continue
                # A record published since the first check keeps its entry.
                stale = stale_ids(document, stale)
                if not stale:
                    continue
                removed = delete_entries(es, index_name, {i: versions[i] for i in stale})
                self.stdout.write(self.style.SUCCESS(f"{index_name}: removed {removed}"))
                logger.info("search_prune_removed", index=index_name, ids=removed)
            except Exception as exc:  # never block a deploy on search problems
                self.stdout.write(self.style.ERROR(f"{index_name}: failed, see log"))
                logger.error("search_prune_failed", index=index_name, error=str(exc))
