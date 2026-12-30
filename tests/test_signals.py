import asyncio
import json
import os
from unittest.mock import patch

from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter, SimpleLogRecordProcessor
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider

from bearbank import service, signals
from bearbank.topology import get_service


def test_only_default_cloud_gateway():
    with patch.dict(os.environ, {
        "OTEL_EXPORTER_OTLP_ENDPOINT": signals.GATEWAY,
        "OTEL_EXPORTER_OTLP_CERTIFICATE": signals.CA,
        "CLICKSTACK_OTLP_TOKEN": "synthetic",
    }):
        assert signals.start(get_service("order-service")) is None
        os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"] = "http://jaeger:4317"
        assert signals.start(get_service("payment-service")) is None


def test_redacted_signals_preserve_failed_request_and_context():
    logs = InMemoryLogRecordExporter()
    metrics = InMemoryMetricReader()
    sink = signals.Signals("payment-service", SimpleLogRecordProcessor(logs), metrics)
    tracer = TracerProvider().get_tracer("test")

    async def fail(request):
        raise ValueError("secret-raw-error")

    try:
        with patch.object(service.app.state, "signals", sink, create=True), patch.object(service, "_work", fail):
            with tracer.start_as_current_span("test") as span:
                try:
                    asyncio.run(service.work({"token": "secret-body"}))
                except ValueError as exc:
                    assert str(exc) == "secret-raw-error"
                else:
                    raise AssertionError("Expected original error")
        sink.record(0.1, False, False)
        sink.record(2.0, False, True)
        error, slow = logs.get_finished_logs()
        assert error.log_record.body == "Work request failed"
        assert error.log_record.trace_id == span.get_span_context().trace_id
        assert slow.log_record.severity_text == "WARN"
        data = metrics.get_metrics_data()
        points = {m.name: m.data.data_points[0] for m in data.resource_metrics[0].scope_metrics[0].metrics}
        assert points["bearbank.work.errors"].value == 1
        assert points["bearbank.work.duration"].count == 3
        assert points["bearbank.work.errors"].exemplars[0].trace_id == span.get_span_context().trace_id
        assert "secret-" not in json.dumps([error.to_json(), slow.to_json(), data.to_json()])
    finally:
        sink.close()
