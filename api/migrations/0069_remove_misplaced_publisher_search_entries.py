"""Remove publisher search entries stored in the wrong index. Touches
Elasticsearch only.

Saving a dataset or use case wrote its user into the ``organization_publisher``
index and its organization into ``user_publisher`` (DataSpaceBackend#352), so
publisher search listed them twice. The code no longer does that; this deletes
the entries already written. Where a misplaced entry replaced a real one with
the same id, the deploy's release step (which refills every index right after
``migrate``) writes the real one back.

Does nothing for a missing index, and never fails the migration: problems are
only logged.
"""

import structlog
from django.conf import settings
from django.db import migrations

logger = structlog.get_logger(__name__)

# index document -> publisher_type that does not belong in its index
MISPLACED = {
    "search.documents.publisher_document.OrganizationPublisherDocument": "user",
    "search.documents.publisher_document.UserPublisherDocument": "organization",
}


def remove_misplaced_entries(apps, schema_editor):
    from elasticsearch_dsl.connections import connections

    for document, wrong_type in MISPLACED.items():
        try:
            index_name = settings.ELASTICSEARCH_INDEX_NAMES[document]
            es = connections.get_connection().options(request_timeout=30)
            if es.indices.exists(index=index_name):
                result = es.delete_by_query(
                    index=index_name,
                    query={"term": {"publisher_type": wrong_type}},
                    conflicts="proceed",
                    refresh=True,
                )
                logger.info(
                    "misplaced_publisher_entries_removed",
                    index=index_name,
                    deleted=result.get("deleted"),
                )
        except Exception as exc:  # never block a deploy on search problems
            logger.error("misplaced_publisher_cleanup_failed", document=document, error=str(exc))


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0068_link_publication_contributors"),
    ]

    operations = [
        migrations.RunPython(remove_misplaced_entries, migrations.RunPython.noop),
    ]
