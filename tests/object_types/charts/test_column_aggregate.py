"""A y column's own `aggregate_type` is used by the chart SQL (#388).

`POST /api/generate-dynamic-chart/<id>` takes `aggregate_type` both at the
top level (default "none") and per entry of `y_axis_column`. The chart SQL
only read the top-level value. Until #387, "none" was not recognised as "no
aggregate" and every chart was summed, which hid this; since #387 a per-column
SUM drew raw rows instead of totals.

Fix: each y column uses its own aggregate when it names one, otherwise the
top-level one. GROUP BY is added when any column is aggregated. A mix of
aggregated and plain columns cannot be expressed in one grouped query, so it
is refused (no chart; the endpoint answers 400) instead of being guessed.
"""

from typing import Any, Dict, List

import pandas as pd
import pytest
from asgiref.sync import async_to_sync

from api.models import Dataset, Organization, Resource, ResourceSchema
from api.types.charts.unified_chart import UnifiedChart
from api.views.dynamic_chart_view import create_chart_details
from tests.object_types.charts.conftest import chart_details, column

pytestmark = pytest.mark.django_db


def sql(options: Dict[str, Any]) -> str:
    details = chart_details("BAR", options)
    return UnifiedChart(details)._build_sql_query()[0]  # type: ignore[arg-type]


def y(name: str, aggregate: Any = None) -> Dict[str, Any]:
    entry: Dict[str, Any] = {"field": column(name)}
    if aggregate is not None:
        entry["aggregate_type"] = aggregate
    return entry


def options(*y_columns: Dict[str, Any], **extra: Any) -> Dict[str, Any]:
    return {"x_axis_column": column("state"), "y_axis_column": list(y_columns), **extra}


def test_column_sum_is_used_when_top_level_is_none() -> None:
    query = sql(options(y("amount", "SUM"), aggregate_type="none"))

    assert query == (
        'SELECT "state", sum("amount") as "amount" FROM {{table}}'
        ' GROUP BY "state" ORDER BY "state" ASC'
    )


def test_column_aggregate_wins_over_top_level() -> None:
    query = sql(options(y("amount", "avg"), aggregate_type="SUM"))

    assert 'avg("amount") as "amount"' in query
    assert "sum(" not in query


def test_columns_can_use_different_aggregates() -> None:
    query = sql(options(y("amount", "SUM"), y("price", "AVERAGE"), y("rows", "COUNT")))

    assert 'sum("amount") as "amount", avg("price") as "price", count("rows") as "rows"' in query
    assert 'GROUP BY "state"' in query


@pytest.mark.parametrize("own", [None, "none", "NONE", ""])
def test_column_without_its_own_aggregate_uses_top_level(own: Any) -> None:
    query = sql(options(y("amount", own), aggregate_type="SUM"))

    assert 'sum("amount") as "amount"' in query


def test_no_aggregate_anywhere_draws_rows() -> None:
    query = sql(options(y("amount", "none"), aggregate_type="none"))

    assert query == 'SELECT "state", "amount" FROM {{table}} ORDER BY "state" ASC'


def test_mix_of_aggregated_and_plain_columns_is_refused() -> None:
    with pytest.raises(ValueError, match="aggregate"):
        sql(options(y("amount", "SUM"), y("price", "none")))


def test_mixed_columns_draw_no_chart(draw: Any) -> None:
    rows = pd.DataFrame({"state": ["A"], "amount": [1], "price": [2]})

    drawn = draw("BAR", options(y("amount", "SUM"), y("price")), rows)

    assert drawn.chart is None
    assert drawn.queries == []


@pytest.fixture
def resource() -> Resource:
    organization = Organization.objects.create(name="Org 388")
    dataset = Dataset.objects.create(title="Dataset 388", organization=organization)
    resource = Resource.objects.create(dataset=dataset, name="Resource 388")
    for name in ("state", "amount"):
        ResourceSchema.objects.create(resource=resource, field_name=name, format="STRING")
    return resource


def endpoint_sql(resource: Resource, y_axis_column: List[Dict[str, Any]], **body: Any) -> str:
    request = {"chart_type": "BAR", "x_axis_column": "state", "y_axis_column": y_axis_column}
    details = async_to_sync(create_chart_details)({**request, **body}, resource)
    return UnifiedChart(details)._build_sql_query()[0]  # type: ignore[arg-type]


def test_endpoint_request_with_column_sum_is_summed(resource: Resource) -> None:
    """The request from the issue: per-column SUM, no top-level aggregate."""
    query = endpoint_sql(resource, [{"field_name": "amount", "aggregate_type": "SUM"}])

    assert 'sum("amount") as "amount"' in query
    assert 'GROUP BY "state"' in query


def test_endpoint_request_with_top_level_sum_is_summed(resource: Resource) -> None:
    query = endpoint_sql(resource, [{"field_name": "amount"}], aggregate_type="SUM")

    assert 'sum("amount") as "amount"' in query


def test_endpoint_request_without_aggregate_draws_rows(resource: Resource) -> None:
    query = endpoint_sql(resource, [{"field_name": "amount"}])

    assert "GROUP BY" not in query
