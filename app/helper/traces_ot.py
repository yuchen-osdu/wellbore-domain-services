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

import os

from opentelemetry import trace

from opentelemetry.sdk.resources import Resource, SERVICE_NAME
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

OTLP_TRACES_ENDPOINT_ENV = "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"
OTEL_EXPORTER_OTLP_ENDPOINT = "OTEL_EXPORTER_OTLP_ENDPOINT"
OTEL_EXPORTER_OTLP_PROTOCOL = "OTEL_EXPORTER_OTLP_PROTOCOL"


def get_tracer():
    return trace.get_tracer(__name__)


def get_otlp_endpoint() -> str | None:
    endpoint = os.environ.get(OTEL_EXPORTER_OTLP_ENDPOINT)
    if endpoint is None:
        return None
    endpoint = endpoint.strip()
    return endpoint or None


def get_otlp_protocol() -> str:
    protocol = os.environ.get(OTEL_EXPORTER_OTLP_PROTOCOL, "grpc")
    return (protocol or "grpc").strip().lower()


def normalize_otlp_endpoint(endpoint: str, protocol: str) -> str:
    """Normalize collector URL for the chosen OTLP protocol.

    CIMPL CI injects endpoints like ``http://otel-collector...:4317`` while the
    gRPC Python exporter expects ``host:port`` without a URL scheme.
    """
    if protocol == "grpc":
        if endpoint.startswith("https://"):
            endpoint = endpoint[len("https://"):]
        elif endpoint.startswith("http://"):
            endpoint = endpoint[len("http://"):]
    return endpoint.rstrip("/")


def _create_azure_exporter(connection_str):
    from azure.monitor.opentelemetry.exporter import AzureMonitorTraceExporter

    return AzureMonitorTraceExporter(connection_string=connection_str)


def _create_gc_exporter():
    from opentelemetry.exporter.cloud_trace import CloudTraceSpanExporter

    return CloudTraceSpanExporter()


def _create_aws_exporter(endpoint):
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

    return OTLPSpanExporter(endpoint=endpoint)


def _create_otlp_span_exporter(endpoint: str, protocol: str):
    normalized = normalize_otlp_endpoint(endpoint, protocol)
    if protocol in ("http/protobuf", "http/json", "http"):
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
            OTLPSpanExporter,
        )
        return OTLPSpanExporter(endpoint=normalized)
    from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import (
        OTLPSpanExporter,
    )
    return OTLPSpanExporter(endpoint=normalized, insecure=True)


def initialize_tracer(*, service_name: str, config):
    """
    Create exporters to sent tracing to different tracing platforms e.g. Stackdriver (Google), Azure, etc
    c.f. documentation https://opentelemetry.io/docs/languages/python/exporters/
    """
    if config.cloud_provider.value == 'aws':
        # Let the OTEL env detector populate service.name from OTEL_SERVICE_NAME /
        # OTEL_RESOURCE_ATTRIBUTES; an explicit service.name would override them.
        resource = Resource.create()
    else:
        resource = Resource.create({SERVICE_NAME: service_name})
    provider = TracerProvider(resource=resource)
    exporter = None

    if config.cloud_provider.value == 'gc':
        print("Registering OpenTelemetry CloudTraceSpanExporter")
        exporter = _create_gc_exporter()
    elif config.cloud_provider.value == 'az':
        print("Registering OpenTelemetry AzureMonitorTraceExporter")

        connection_str = config.get('az_ai_connection_str')
        try:
            if type(connection_str) is not None:
                exporter = _create_azure_exporter(connection_str)
        except ValueError as e:
            print('Unable to create AzureExporter:', str(e))
    elif config.cloud_provider.value == 'aws':
        otlp_endpoint = os.environ.get(OTLP_TRACES_ENDPOINT_ENV)
        if otlp_endpoint:
            print("Registering OpenTelemetry OTLPSpanExporter, endpoint:", otlp_endpoint)
            exporter = _create_aws_exporter(otlp_endpoint)
        else:
            print(f"{OTLP_TRACES_ENDPOINT_ENV} not set, no trace will be exported")
    else:
        otlp_endpoint = get_otlp_endpoint()
        if otlp_endpoint:
            protocol = get_otlp_protocol()
            print(f"Registering OpenTelemetry OTLPSpanExporter ({protocol})")
            exporter = _create_otlp_span_exporter(otlp_endpoint, protocol)
        else:
            print("No trace will be exported")

    if exporter is not None:
        processor = BatchSpanProcessor(exporter)
        provider.add_span_processor(processor)

    # Sets the global default tracer provider
    trace.set_tracer_provider(provider)
    return provider
