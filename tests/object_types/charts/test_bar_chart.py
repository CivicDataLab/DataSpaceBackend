"""Bar charts, single and multi-series (#189).

GROUPED_BAR_VERTICAL / GROUPED_BAR_HORIZONTAL became chart type "BAR" with
several y columns and an `orientation` option in July 2025; the old tests
here and in test_grouped_bar_chart.py still passed data to the constructor
and used a `group_column` / `colors` / `value_map` the code never had.
"""

from typing import Any, Dict

import pandas as pd

from tests.object_types.charts.conftest import column

ROWS = pd.DataFrame({"district": ["B", "A", "C"], "male": [20, 10, 30], "female": [25, 15, 35]})


def options(**extra: Any) -> Dict[str, Any]:
    return {
        "x_axis_column": column("district"),
        "y_axis_column": [
            {"field": column("male"), "label": "Male", "color": "#FF0000"},
            {"field": column("female"), "label": "Female", "color": "#00FF00"},
        ],
        **extra,
    }


def single(**extra: Any) -> Dict[str, Any]:
    return {
        "x_axis_column": column("district"),
        "y_axis_column": [{"field": column("male"), "label": "Male"}],
        **extra,
    }


def test_vertical_bar(draw: Any) -> None:
    drawn = draw("BAR", single(), ROWS)

    assert drawn.options["xAxis"][0]["type"] == "category"
    assert drawn.options["xAxis"][0]["data"] == ["A", "B", "C"]
    assert drawn.options["yAxis"][0]["type"] == "value"
    assert [s["type"] for s in drawn.series] == ["bar"]
    assert drawn.values() == [10.0, 20.0, 30.0]


def test_horizontal_bar_swaps_axes(draw: Any) -> None:
    drawn = draw("BAR", single(orientation="horizontal"), ROWS)

    assert drawn.options["xAxis"][0]["type"] == "value"
    assert drawn.options["yAxis"][0]["type"] == "category"
    assert drawn.options["yAxis"][0]["data"] == ["A", "B", "C"]


def test_one_series_per_y_column_with_its_label_and_colour(draw: Any) -> None:
    drawn = draw("BAR", options(), ROWS)

    assert [s["name"] for s in drawn.series] == ["Male", "Female"]
    assert [s["itemStyle"]["color"] for s in drawn.series] == ["#FF0000", "#00FF00"]
    assert drawn.values(1) == [15.0, 25.0, 35.0]


def test_series_without_label_is_named_after_its_column(draw: Any) -> None:
    drawn = draw("BAR", {**single(), "y_axis_column": [{"field": column("male")}]}, ROWS)

    assert drawn.series[0]["name"] == "male"


def test_stacked_only_with_several_series(draw: Any) -> None:
    assert [s.get("stack") for s in draw("BAR", options(stacked=True), ROWS).series] == [
        "total",
        "total",
    ]
    assert draw("BAR", single(stacked=True), ROWS).series[0].get("stack") is None
    assert [s.get("stack") for s in draw("BAR", options(), ROWS).series] == [None, None]


def test_multi_series_switched_off_keeps_first_column(draw: Any) -> None:
    drawn = draw("BAR", options(allow_multi_series=False), ROWS)

    assert [s["name"] for s in drawn.series] == ["Male"]


def test_descending_sort_reverses_categories(draw: Any) -> None:
    drawn = draw("BAR", single(sort_order="desc"), ROWS)

    assert drawn.options["xAxis"][0]["data"] == ["C", "B", "A"]
    assert drawn.values() == [30.0, 20.0, 10.0]


def test_legend_can_be_hidden(draw: Any) -> None:
    assert draw("BAR", options(), ROWS).options["legend"][0]["show"] is True
    assert draw("BAR", options(show_legend=False), ROWS).options["legend"][0]["show"] is False


def test_aggregated_rows_are_drawn_as_returned(draw: Any) -> None:
    """The database does the sum; the chart must neither repeat nor undo it."""
    summed = pd.DataFrame({"district": ["A", "B"], "male": [25, 45]})

    drawn = draw("BAR", single(aggregate_type="SUM"), summed)

    assert 'sum("male")' in drawn.queries[0][0]
    assert drawn.values() == [25.0, 45.0]
