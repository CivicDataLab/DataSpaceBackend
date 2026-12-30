"""The SQL a chart runs, and what happens when there is nothing to draw (#189).

Aggregation, filtering and sorting moved from pandas into this SQL in 2025;
the old tests here still called the removed pandas helpers
(`filter_data`, `_apply_aggregation`, `_handle_time_based_data`,
`get_common_options`) and were skipped in CI.
"""

from typing import Any, Dict, List, Optional

import pandas as pd
import pytest

from api.types.charts.unified_chart import UnifiedChart
from tests.object_types.charts.conftest import chart_details, column


def sql(
    options: Dict[str, Any], filters: Optional[List[Dict[str, Any]]] = None
) -> tuple[str, List[Any]]:
    details = chart_details("BAR", options, filters)
    return UnifiedChart(details)._build_sql_query()  # type: ignore[arg-type]


def bar_options(**extra: Any) -> Dict[str, Any]:
    return {
        "x_axis_column": column("district"),
        "y_axis_column": [{"field": column("population")}],
        **extra,
    }


def test_without_aggregate_selects_rows_as_they_are() -> None:
    query, params = sql(bar_options())

    assert query == 'SELECT "district", "population" FROM {{table}} ORDER BY "district" ASC'
    assert params == []


@pytest.mark.parametrize(
    "aggregate, function",
    [("SUM", "sum"), ("AVERAGE", "avg"), ("avg", "avg"), ("COUNT", "count")],
)
def test_aggregate_groups_by_x_axis(aggregate: str, function: str) -> None:
    query, _ = sql(bar_options(aggregate_type=aggregate))

    assert query == (
        f'SELECT "district", {function}("population") as "population" FROM {{{{table}}}}'
        ' GROUP BY "district" ORDER BY "district" ASC'
    )


@pytest.mark.parametrize("aggregate", [None, "", "none", "NONE"])
def test_no_aggregate_spellings_do_not_group(aggregate: Optional[str]) -> None:
    """The dynamic chart endpoint stores "none"; it must not be summed."""
    query, _ = sql(bar_options(aggregate_type=aggregate))

    assert "GROUP BY" not in query
    assert "sum(" not in query


def test_every_y_column_is_aggregated() -> None:
    options = bar_options(
        y_axis_column=[{"field": column("male")}, {"field": column("female")}],
        aggregate_type="SUM",
    )

    query, _ = sql(options)

    assert 'sum("male") as "male", sum("female") as "female"' in query


def test_time_column_is_grouped_and_sorted_first() -> None:
    query, _ = sql(bar_options(time_column=column("year"), aggregate_type="SUM"))

    assert 'GROUP BY "district", "year"' in query
    assert query.endswith('ORDER BY "year", "district" ASC')


def test_descending_sort() -> None:
    query, _ = sql(bar_options(sort_order="desc"))

    assert query.endswith('ORDER BY "district" DESC')


def test_filters_become_parameters_not_sql_text() -> None:
    filters = [
        {"column": column("state"), "operator": "==", "value": "Assam'; drop"},
        {"column": column("population"), "operator": ">", "value": "10"},
        {"column": column("district"), "operator": "in", "value": "A,B"},
        {"column": column("name"), "operator": "contains", "value": "pur"},
    ]

    query, params = sql(bar_options(aggregate_type="SUM"), filters)

    assert query == (
        'SELECT "district", sum("population") as "population" FROM {{table}}'
        ' WHERE "state" = %s AND "population" > %s AND "district" IN (%s,%s)'
        ' AND "name" LIKE %s GROUP BY "district" ORDER BY "district" ASC'
    )
    assert params == ["Assam'; drop", "10", "A", "B", "%pur%"]


def test_unknown_filter_operator_is_ignored() -> None:
    filters = [{"column": column("state"), "operator": "regex", "value": ".*"}]

    query, params = sql(bar_options(), filters)

    assert "WHERE" not in query
    assert params == []


def test_no_rows_draws_nothing(draw: Any) -> None:
    empty = pd.DataFrame({"district": [], "population": []})

    assert draw("BAR", bar_options(), empty).chart is None


def test_failed_query_draws_nothing(draw: Any) -> None:
    assert draw("BAR", bar_options(), None).chart is None


def test_missing_axis_option_draws_nothing(draw: Any) -> None:
    rows = pd.DataFrame({"district": ["A"], "population": [1]})

    drawn = draw("BAR", {"x_axis_column": column("district")}, rows)

    assert drawn.chart is None
    assert drawn.queries == []


def test_y_values_follow_x_order_and_missing_values_are_zero(draw: Any) -> None:
    rows = pd.DataFrame({"district": ["C", "A", "B"], "population": [3, 1, None]})

    drawn = draw("BAR", bar_options(), rows)

    assert drawn.options["xAxis"][0]["data"] == ["A", "B", "C"]
    assert drawn.values() == [1.0, 0.0, 3.0]


def test_y_axis_range_leaves_ten_percent_room(draw: Any) -> None:
    rows = pd.DataFrame({"district": ["A", "B"], "population": [100, 200]})

    y_axis = draw("BAR", bar_options(), rows).options["yAxis"][0]

    assert (y_axis["min"], y_axis["max"]) == (90, 210)
