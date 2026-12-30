"""A per-column SUM from the dynamic chart endpoint is a real total (#388).

The same request as the failing smoke test: `y_axis_column` carries
`aggregate_type: "SUM"`, the top level has none. Since #387 this drew one
bar per raw row (Goa drawn 9, 9 instead of 16). Runs the chart's SQL on the
Postgres data database.
"""

import json
from typing import Any

from asgiref.sync import async_to_sync

from api.types.charts.unified_chart import UnifiedChart
from api.utils.data_indexing import index_resource_data
from api.views.dynamic_chart_view import create_chart_details
from tests.data_index.support import uses_data_db

CSV = b"state,cases\nGoa,9\nGoa,7\nAssam,5\nAssam,1\nKerala,4\n"


def draw(resource: Any, **body: Any) -> dict:
    request = {"chart_type": "BAR", "x_axis_column": "state", **body}
    details = async_to_sync(create_chart_details)(request, resource)
    chart = UnifiedChart(details).create_chart()  # type: ignore[arg-type]
    assert chart is not None
    options = json.loads(chart.dump_options())
    return dict(zip(options["xAxis"][0]["data"], options["series"][0]["data"]))


@uses_data_db
def test_column_sum_totals_each_category(add_resource: Any) -> None:
    resource = add_resource("cases.csv", CSV)
    assert index_resource_data(resource) is not None

    drawn = draw(resource, y_axis_column=[{"field_name": "cases", "aggregate_type": "SUM"}])

    assert drawn == {"Assam": 6.0, "Goa": 16.0, "Kerala": 4.0}


@uses_data_db
def test_top_level_sum_still_totals(add_resource: Any) -> None:
    resource = add_resource("cases.csv", CSV)
    assert index_resource_data(resource) is not None

    drawn = draw(resource, y_axis_column=[{"field_name": "cases"}], aggregate_type="SUM")

    assert drawn == {"Assam": 6.0, "Goa": 16.0, "Kerala": 4.0}
