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

from types import SimpleNamespace
from unittest import mock

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from app.helper import metric
from app.helper import traces_ot


def _baremetal_config():
    return SimpleNamespace(cloud_provider=SimpleNamespace(value="baremetal"), get=lambda *_: None)


def _patched_exporter(module_name: str, class_name: str):
    exporter_cls = mock.Mock()
    module = mock.Mock(**{class_name: exporter_cls})
    return mock.patch.dict("sys.modules", {module_name: module}), exporter_cls


def test_otlp_span_exporter_grpc_reads_env():
    patcher, exporter_cls = _patched_exporter(
        "opentelemetry.exporter.otlp.proto.grpc.trace_exporter",
        "OTLPSpanExporter",
    )
    with patcher:
        created = traces_ot._create_otlp_span_exporter("grpc")
    exporter_cls.assert_called_once_with()
    assert created is exporter_cls.return_value


def test_otlp_span_exporter_http_reads_env():
    patcher, exporter_cls = _patched_exporter(
        "opentelemetry.exporter.otlp.proto.http.trace_exporter",
        "OTLPSpanExporter",
    )
    with patcher:
        created = traces_ot._create_otlp_span_exporter("http/protobuf")
    exporter_cls.assert_called_once_with()
    assert created is exporter_cls.return_value


def test_otlp_metric_exporter_reads_env():
    patcher, exporter_cls = _patched_exporter(
        "opentelemetry.exporter.otlp.proto.grpc.metric_exporter",
        "OTLPMetricExporter",
    )
    with patcher:
        created = metric._create_otlp_metric_exporter("grpc")
    exporter_cls.assert_called_once_with()
    assert created is exporter_cls.return_value


def test_initialize_tracer_baremetal_without_otlp_has_no_exporter(monkeypatch):
    monkeypatch.delenv(traces_ot.OTEL_EXPORTER_OTLP_ENDPOINT, raising=False)
    provider = traces_ot.initialize_tracer(
        service_name="test-service",
        config=_baremetal_config(),
    )
    assert isinstance(provider, TracerProvider)
    assert provider._active_span_processor._span_processors == ()


def test_initialize_tracer_baremetal_with_otlp_registers_exporter(monkeypatch):
    monkeypatch.setenv(
        traces_ot.OTEL_EXPORTER_OTLP_ENDPOINT,
        "http://otel-collector.observability.svc.cluster.local:4317",
    )
    monkeypatch.setenv(traces_ot.OTEL_EXPORTER_OTLP_PROTOCOL, "grpc")

    mock_exporter = mock.Mock()
    with mock.patch(
        "app.helper.traces_ot._create_otlp_span_exporter",
        return_value=mock_exporter,
    ) as create_exporter:
        provider = traces_ot.initialize_tracer(
            service_name="test-service",
            config=_baremetal_config(),
        )

    create_exporter.assert_called_once_with("grpc")
    assert isinstance(provider, TracerProvider)
    processors = provider._active_span_processor._span_processors
    assert len(processors) == 1
    assert isinstance(processors[0], BatchSpanProcessor)


def test_init_otlp_metrics_disabled_without_endpoint(monkeypatch):
    monkeypatch.delenv(traces_ot.OTEL_EXPORTER_OTLP_ENDPOINT, raising=False)
    metric._otlp_metrics_enabled = False
    metric._http_request_counter = None
    metric._http_request_duration = None

    enabled = metric._init_otlp_metrics(service_name="test-service", logger=mock.Mock())
    assert enabled is False
    assert metric._otlp_metrics_enabled is False

    # no-op when disabled
    metric.record_http_request(
        method="GET",
        route="/healthz",
        status_code=200,
        duration_s=0.01,
    )


def test_init_otlp_metrics_enabled_with_endpoint(monkeypatch):
    monkeypatch.setenv(
        traces_ot.OTEL_EXPORTER_OTLP_ENDPOINT,
        "http://otel-collector.observability.svc.cluster.local:4317",
    )
    monkeypatch.setenv(traces_ot.OTEL_EXPORTER_OTLP_PROTOCOL, "grpc")

    mock_exporter = mock.Mock()
    mock_exporter._preferred_temporality = {}
    mock_exporter._preferred_aggregation = {}
    with mock.patch(
        "app.helper.metric._create_otlp_metric_exporter",
        return_value=mock_exporter,
    ):
        enabled = metric._init_otlp_metrics(service_name="test-service", logger=mock.Mock())

    assert enabled is True
    assert metric._otlp_metrics_enabled is True
    assert metric._http_request_counter is not None
    assert metric._http_request_duration is not None

    metric.record_http_request(
        method="GET",
        route="/api/os-wellbore-ddms/healthz",
        status_code=200,
        duration_s=0.02,
    )
