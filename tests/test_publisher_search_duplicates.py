"""Publisher search listed some publishers twice (DataSpaceBackend#352).

Root cause: both publisher documents shared one ``get_instances_from_related``
that returned a dataset's (or use case's) organization *and* user. The library
writes that list into the calling document's index, so every save put the user
into ``organization_publisher`` and the organization into ``user_publisher``.
Publisher search reads both indexes and showed (and counted) those publishers
twice; where ids clashed, the misplaced entry replaced the real one.

Fix: each document returns only publishers of its own model, and migration 0069
deletes entries already stored in the wrong index.
"""

import importlib
from unittest import mock

from django.test import override_settings
from django_elasticsearch_dsl import Document
from django_elasticsearch_dsl.registries import registry

from api.models import Dataset, Organization, Sector, UseCase
from authorization.models import User
from search.documents import OrganizationPublisherDocument, UserPublisherDocument

migration = importlib.import_module("api.migrations.0069_remove_misplaced_publisher_search_entries")


def _owned(model):
    org = Organization(id=7, name="Org")
    user = User(id=7, username="someone")
    return model(organization=org, user=user), org, user


def test_organization_document_gets_only_the_organization():
    for model in (Dataset, UseCase):
        item, org, _ = _owned(model)
        assert OrganizationPublisherDocument().get_instances_from_related(item) == [org]


def test_user_document_gets_only_the_user():
    for model in (Dataset, UseCase):
        item, _, user = _owned(model)
        assert UserPublisherDocument().get_instances_from_related(item) == [user]


def test_nothing_of_its_own_kind_returns_none():
    user_only = Dataset(user=User(id=3, username="solo"))
    assert OrganizationPublisherDocument().get_instances_from_related(user_only) is None
    assert UserPublisherDocument().get_instances_from_related(Dataset()) is None
    assert UserPublisherDocument().get_instances_from_related(Sector(name="Health")) is None


def test_saving_a_dataset_writes_each_publisher_only_to_its_own_index():
    dataset, org, user = _owned(Dataset)
    written = {}

    def record(self, thing, **kwargs):
        written[type(self)] = thing

    with mock.patch.object(Document, "update", autospec=True, side_effect=record):
        registry.update_related(dataset)

    assert written[OrganizationPublisherDocument] == [org]
    assert written[UserPublisherDocument] == [user]


NAMES = {
    "search.documents.publisher_document.OrganizationPublisherDocument": "organization_publisher",
    "search.documents.publisher_document.UserPublisherDocument": "user_publisher",
}


def _run_migration(existing):
    es = mock.MagicMock()
    es.options.return_value = es
    es.indices.exists.side_effect = lambda index: index in existing
    es.delete_by_query.return_value = {"deleted": 2}
    with (
        override_settings(ELASTICSEARCH_INDEX_NAMES=NAMES),
        mock.patch("elasticsearch_dsl.connections.connections.get_connection", return_value=es),
    ):
        migration.remove_misplaced_entries(None, None)
    return es


def test_migration_deletes_only_the_wrong_kind_from_each_index():
    es = _run_migration({"organization_publisher", "user_publisher"})

    calls = {c.kwargs["index"]: c.kwargs["query"] for c in es.delete_by_query.call_args_list}
    assert calls == {
        "organization_publisher": {"term": {"publisher_type": "user"}},
        "user_publisher": {"term": {"publisher_type": "organization"}},
    }


def test_migration_skips_missing_indexes():
    es = _run_migration({"user_publisher"})

    assert [c.kwargs["index"] for c in es.delete_by_query.call_args_list] == ["user_publisher"]


def test_search_errors_never_fail_the_migration():
    with mock.patch(
        "elasticsearch_dsl.connections.connections.get_connection",
        side_effect=ConnectionError("down"),
    ):
        migration.remove_misplaced_entries(None, None)
