"""Chart SQL keeps filters after the SELECT list is rebuilt."""

from unittest.mock import MagicMock

from api.types.charts.base_chart import BaseChart
from api.utils.enums import AggregateType


def _field(name: str) -> MagicMock:
    field = MagicMock()
    field.field_name = name
    return field


def _chart(aggregate_type: str) -> BaseChart:
    period = _field("timeperiod")
    score = _field("risk-score")
    object_id = _field("object-id")
    details = MagicMock()
    details.chart_type = "BAR"
    details.options = {
        "x_axis_column": period,
        "y_axis_column": [{"field": score, "label": "Risk Score"}],
        "aggregate_type": aggregate_type,
    }
    details.filters = [
        {"column": period, "operator": "in", "value": "2026_01,2026_02"},
        {"column": object_id, "operator": "==", "value": "18-303"},
    ]
    return BaseChart(details)


def test_rebuilt_select_keeps_filters() -> None:
    query, params = _chart("NONE")._build_sql_query()

    where = 'WHERE "timeperiod" IN (%s,%s) AND "object-id" = %s'
    assert where in query
    assert params == ["2026_01", "2026_02", "18-303"]
    assert "GROUP BY" not in query
    assert query.index("WHERE") < query.index("ORDER BY")


def test_lowercase_none_does_not_sum() -> None:
    """The chart endpoint's default aggregate is the string "none"."""
    query, params = _chart("none")._build_sql_query()

    assert "sum(" not in query
    assert "GROUP BY" not in query
    assert params == ["2026_01", "2026_02", "18-303"]


def test_aggregated_query_filters_before_group_by() -> None:
    query, params = _chart(AggregateType.SUM)._build_sql_query()

    assert 'WHERE "timeperiod" IN (%s,%s) AND "object-id" = %s' in query
    assert params == ["2026_01", "2026_02", "18-303"]
    assert query.index("WHERE") < query.index("GROUP BY")
    assert 'sum("risk-score")' in query
