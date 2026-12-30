"""Default-only, allowlisted OTLP observations. Never install a root log handler."""

import os
import time

GATEWAY = "https://clickstack-gateway.autosre-default.svc.cluster.local:4318"
CA = "/clickstack-otlp-ca/ca.crt"


def start(spec):
    if (
        spec.tenant != "default"
        or os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT") != GATEWAY
        or os.environ.get("OTEL_EXPORTER_OTLP_CERTIFICATE") != CA
        or not os.environ.get("CLICKSTACK_OTLP_TOKEN")
    ):
        return None
    from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
    from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
    from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
    from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader

    options = dict(
        certificate_file=CA,
        headers={"authorization": "Bearer " + os.environ["CLICKSTACK_OTLP_TOKEN"]},
        timeout=4,
    )
    return Signals(
        spec.name,
        BatchLogRecordProcessor(
            OTLPLogExporter(endpoint=GATEWAY + "/v1/logs", **options),
            schedule_delay_millis=1000,
            max_queue_size=512,
            max_export_batch_size=64,
        ),
        PeriodicExportingMetricReader(
            OTLPMetricExporter(endpoint=GATEWAY + "/v1/metrics", **options),
            export_interval_millis=15000,
            export_timeout_millis=5000,
        ),
    )


class Signals:
    def __init__(self, service, processor, reader):
        from opentelemetry.sdk._logs import LoggerProvider
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.resources import Resource

        resource = Resource({"service.name": service})
        self.logs = LoggerProvider(resource=resource)
        self.logs.add_log_record_processor(processor)
        self.logger = self.logs.get_logger("bearbank.work")
        self.metrics = MeterProvider(resource=resource, metric_readers=[reader])
        meter = self.metrics.get_meter("bearbank.work")
        self.duration = meter.create_histogram("bearbank.work.duration", unit="s")
        self.errors = meter.create_counter("bearbank.work.errors", unit="1")

    def record(self, elapsed, failed, slow):
        from opentelemetry._logs import SeverityNumber
        from opentelemetry.context import get_current

        # Keep the active server context for log correlation and exemplars.
        # Payloads, exception text, URLs, headers and identifiers are never inputs.
        context = get_current()
        self.duration.record(elapsed, context=context)
        if failed:
            self.errors.add(1, context=context)
        if failed or slow:
            self.logger.emit(
                timestamp=time.time_ns(),
                context=context,
                severity_number=SeverityNumber.ERROR if failed else SeverityNumber.WARN,
                severity_text="ERROR" if failed else "WARN",
                body="Work request failed" if failed else "Work request exceeded latency threshold",
                attributes={"operation": "work", "slow": bool(slow)},
            )

    def close(self):
        try:
            self.logs.shutdown()
        finally:
            self.metrics.shutdown()
