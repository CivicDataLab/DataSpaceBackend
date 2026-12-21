"""The console span exporter runs only when OTEL_CONSOLE_EXPORTER is on.

The switch was read with os.getenv, so any value, "0" and "false" included,
turned it on. It is now settings.OTEL_CONSOLE_EXPORTER, read with env.bool like
DEBUG. Exporters, providers and instrumentors are mocked: setup_telemetry needs
no collector here and leaves no global state behind.
"""

from unittest import mock

import pytest

from api import telemetry

MOCKED = [
    "OTLPSpanExporter",
    "OTLPMetricExporter",
    "TracerProvider",
    "BatchSpanProcessor",
    "ConsoleSpanExporter",
    "PeriodicExportingMetricReader",
    "MeterProvider",
    "DjangoInstrumentor",
    "_initialize_instrumentors",
]


@pytest.fixture
def mocks():
    with mock.patch.multiple(telemetry, **{name: mock.DEFAULT for name in MOCKED}) as patched:
        with mock.patch.object(telemetry.trace, "set_tracer_provider"):
            with mock.patch.object(telemetry.metrics, "set_meter_provider"):
                yield patched


@pytest.mark.parametrize("enabled", [True, False])
def test_console_exporter_follows_setting(settings, mocks, enabled):
    settings.OTEL_CONSOLE_EXPORTER = enabled
    telemetry.setup_telemetry()
    assert mocks["ConsoleSpanExporter"].called is enabled
