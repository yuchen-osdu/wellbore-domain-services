# Copyright 2024 Schlumberger
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

from prometheus_fastapi_instrumentator import Instrumentator
from opentelemetry import metrics
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource, SERVICE_NAME

from app.conf import Config
from app.helper.traces_ot import (
    get_otlp_endpoint,
    get_otlp_protocol,
)

_http_request_counter = None
_http_request_duration = None
_otlp_metrics_enabled = False


def _create_otlp_metric_exporter(protocol: str):
    # No endpoint argument: the SDK reads OTEL_EXPORTER_OTLP_ENDPOINT, appends
    # /v1/metrics for HTTP, and chooses TLS from the URL scheme.
    if protocol in ("http/protobuf", "http/json", "http"):
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import (
            OTLPMetricExporter,
        )
        return OTLPMetricExporter()
    from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import (  # pylint: disable=import-error,no-name-in-module
        OTLPMetricExporter,
    )
    return OTLPMetricExporter()


def _init_otlp_metrics(service_name: str, logger):
    """Register OTLP MeterProvider when CIMPL/collector endpoint is configured."""
    global _http_request_counter, _http_request_duration, _otlp_metrics_enabled

    otlp_endpoint = get_otlp_endpoint()
    if not otlp_endpoint:
        return False

    protocol = get_otlp_protocol()
    logger.info(
        "Initializing OpenTelemetry OTLP metrics exporter (%s) for endpoint %s",
        protocol,
        otlp_endpoint,
    )

    exporter = _create_otlp_metric_exporter(protocol)
    reader = PeriodicExportingMetricReader(exporter)
    resource = Resource(attributes={SERVICE_NAME: service_name})
    provider = MeterProvider(resource=resource, metric_readers=[reader])
    metrics.set_meter_provider(provider)

    meter = metrics.get_meter(__name__)
    _http_request_counter = meter.create_counter(
        name="http.server.request.count",
        description="Number of HTTP server requests",
        unit="1",
    )
    _http_request_duration = meter.create_histogram(
        name="http.server.request.duration",
        description="HTTP server request duration",
        unit="s",
    )
    _otlp_metrics_enabled = True
    return True


def record_http_request(*, method: str, route: str, status_code: int, duration_s: float):
    """Record HTTP request metrics when OTLP metrics are enabled."""
    if not _otlp_metrics_enabled:
        return

    attributes = {
        "http.method": method,
        "http.route": route,
        "http.status_code": status_code,
    }
    if _http_request_counter is not None:
        _http_request_counter.add(1, attributes)
    if _http_request_duration is not None:
        _http_request_duration.record(duration_s, attributes)


def init_metric(wdms_app, logger):
    """
    Initialize metrics instrumentation for the FastAPI app.

    - Azure: Prometheus FastAPI instrumentator (existing behaviour).
    - CIMPL/baremetal (and any env with OTEL_EXPORTER_OTLP_ENDPOINT): OTLP metrics.
    """
    if Config.cloud_provider.value == 'az':
        logger.info("Initializing Prometheus metrics instrumentation for Azure cloud provider.")
        Instrumentator().instrument(wdms_app).expose(wdms_app)

    service_name = Config.service_name.value or "os-wellbore-ddms"
    _init_otlp_metrics(service_name=service_name, logger=logger)
