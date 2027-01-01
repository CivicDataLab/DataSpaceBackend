"""Every mutation is recorded or listed as exempt, and every recorded one lands on
the right organisation and item."""

import types
from typing import Any

import pytest

from api.models import ResourceChartDetails
from api.schema.schema import schema
from api.services import activity_mutations
from tests import activity_kit
from tests import review_kit as kit

PLACED = set(activity_mutations.RULES) | set(activity_mutations.REVIEWS)
PLACED |= activity_mutations.MEMBERSHIPS


@pytest.fixture(autouse=True)
def log_on(settings: Any) -> None:
    settings.ORG_ACTIVITY_LOG_ENABLED = True


@pytest.fixture
def cast(people: Any) -> types.SimpleNamespace:
    return kit.add_publishers(people)


def test_every_mutation_is_recorded_or_exempt() -> None:
    mutations = set(schema._schema.mutation_type.fields)

    assert mutations - PLACED - activity_mutations.EXEMPT == set(), "add a rule or exempt it"
    assert (PLACED | activity_mutations.EXEMPT) - mutations == set()
    assert not PLACED & activity_mutations.EXEMPT


@pytest.mark.parametrize("mutation", list(kit.GUARDED))
def test_item_mutation_is_placed(cast: Any, mutation: str) -> None:
    kind = kit.GUARDED[mutation][0]
    live = mutation.startswith(("unpublish", "unPublish"))
    item = kit.make(kind, cast.admin, cast.org, live=live)
    children = kit.children(kind, item, cast.admin)
    item = activity_kit.prepare(mutation, item, children, cast.admin)
    item_id = str(item.pk)

    result = activity_kit.run_guarded(mutation, item, children, cast.admin, cast.org)

    assert kit.went_through(result), (result.errors, result.data)
    if mutation == "createResourceChart":  # a new chart, whatever id was sent
        item_id = str(ResourceChartDetails.objects.exclude(pk=item.pk).get().pk)
    found = activity_kit.rows(organization=cast.org, item_id=item_id)
    assert [(row.item_type, row.actor) for row in found] == [
        (activity_kit.item_type_of(kind), cast.admin)
    ], [(row.action, row.item_type, row.item_id) for row in activity_kit.rows()]
