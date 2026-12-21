"""Shared setup for the bar/line chart tests (#189).

Charts read their rows with SQL from the data database
(`BaseChart._build_sql_query` + `query_resource_data`), which aggregates and
sorts. These tests replace only `query_resource_data`: the SQL is still built
for real and recorded, and the rows it returns are what the database would
answer for that SQL.

Columns are plain objects with a `field_name`, the shape the chart code reads
from `ResourceSchema` rows in the saved options.
"""

import json
import types
from typing import Any, Callable, Dict, List, Optional
from unittest.mock import patch

import pandas as pd
import pytest

from api.types.charts.unified_chart import UnifiedChart


def column(name: str) -> types.SimpleNamespace:
    return types.SimpleNamespace(field_name=name)


def chart_details(
    chart_type: str, options: Dict[str, Any], filters: Optional[List[Dict[str, Any]]] = None
) -> types.SimpleNamespace:
    return types.SimpleNamespace(
        id="chart-1",
        chart_type=chart_type,
        title="Test chart",
        resource=object(),
        options=options,
        filters=filters or [],
    )


class Drawn:
    """A created chart as the browser receives it, plus the SQL that was run."""

    def __init__(self, chart: Any, queries: List[Any]) -> None:
        self.chart = chart
        self.queries = queries
        self.options: Dict[str, Any] = json.loads(chart.dump_options()) if chart else {}

    @property
    def series(self) -> List[Dict[str, Any]]:
        return list(self.options.get("series", []))

    def values(self, index: int = 0) -> List[float]:
        """Plotted numbers of one series (line points are objects, bars plain numbers)."""
        data = self.series[index]["data"]
        return [point["value"] if isinstance(point, dict) else point for point in data]


@pytest.fixture
def draw() -> Callable[..., Drawn]:
    def run(
        chart_type: str,
        options: Dict[str, Any],
        rows: Optional[pd.DataFrame],
        filters: Optional[List[Dict[str, Any]]] = None,
    ) -> Drawn:
        details = chart_details(chart_type, options, filters)
        with patch("api.types.charts.base_chart.query_resource_data", return_value=rows) as query:
            chart = UnifiedChart(details).create_chart()  # type: ignore[arg-type]
        return Drawn(chart, [call.args[1:] for call in query.call_args_list])

    return run
