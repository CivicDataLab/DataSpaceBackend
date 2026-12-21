"""Line charts (#189).

Chart type MULTILINE became "LINE" in July 2025; the old
test_multiline_chart.py still used the old type and constructor.
"""

from typing import Any, Dict

import pandas as pd

from tests.object_types.charts.conftest import column

ROWS = pd.DataFrame(
    {"month": ["2023-02", "2023-01", "2023-03"], "sales": [20, 10, 15], "returns": [2, 1, 3]}
)


def options(**extra: Any) -> Dict[str, Any]:
    return {
        "x_axis_column": column("month"),
        "y_axis_column": [
            {"field": column("sales"), "label": "Sales", "color": "#FF0000"},
            {"field": column("returns"), "label": "Returns", "color": "#00FF00"},
        ],
        **extra,
    }


def test_one_smooth_line_per_y_column(draw: Any) -> None:
    drawn = draw("LINE", options(), ROWS)

    assert [s["type"] for s in drawn.series] == ["line", "line"]
    assert [s["name"] for s in drawn.series] == ["Sales", "Returns"]
    assert all(s["smooth"] for s in drawn.series)
    assert drawn.options["xAxis"][0]["data"] == ["2023-01", "2023-02", "2023-03"]
    assert drawn.values(0) == [10.0, 20.0, 15.0]
    assert drawn.values(1) == [1.0, 2.0, 3.0]


def test_points_are_marked(draw: Any) -> None:
    point = draw("LINE", options(), ROWS).series[0]["data"][0]

    assert (point["symbol"], point["symbolSize"]) == ("emptyCircle", 8)


def test_series_colours_in_order(draw: Any) -> None:
    """Line colours go in the chart's colour list; echarts gives series i colour i."""
    drawn = draw("LINE", options(), ROWS)

    assert drawn.options["color"][:2] == ["#FF0000", "#00FF00"]


def test_value_mapping_names_the_points(draw: Any) -> None:
    mapped = options()
    mapped["y_axis_column"] = [
        {"field": column("sales"), "value_mapping": {"10.0": "Low", "20.0": "High"}}
    ]

    data = draw("LINE", mapped, ROWS).series[0]["data"]

    assert [(p["name"], p["value"]) for p in data] == [
        ("Low", 10.0),
        ("High", 20.0),
        ("15.0", 15.0),
    ]


def test_zoom_slider_and_scroll(draw: Any) -> None:
    zoom = draw("LINE", options(), ROWS).options["dataZoom"]

    assert [z["type"] for z in zoom] == ["slider", "inside"]
    assert (zoom[0]["start"], zoom[0]["end"]) == (0, 100)
