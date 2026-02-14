# Copyright (c) Microsoft. All rights reserved.
# WanderLux Travel — Monitoring & Observability Module
# Tracks agent usage, performance, and operational health via OpenTelemetry + Application Insights.

import logging
import os
import time
import json
import threading
from contextlib import nullcontext
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from typing import Any, Callable, Optional

from dotenv import load_dotenv

load_dotenv(override=True)

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────────────────────────────
# OPENTELEMETRY + APPLICATION INSIGHTS SETUP
# ──────────────────────────────────────────────────────────────────────────────

_tracer = None
_meter = None
_metrics_initialized = False

# In-memory metrics counters (always available, even without App Insights)
_metrics_lock = threading.Lock()
_local_metrics: dict[str, Any] = {
    "total_requests": 0,
    "successful_requests": 0,
    "failed_requests": 0,
    "safety_blocked_inputs": 0,
    "safety_blocked_outputs": 0,
    "total_latency_ms": 0.0,
    "tool_calls": {},
    "platform_requests": {},
    "errors": [],
    "start_time": datetime.now(timezone.utc).isoformat(),
}


def _init_opentelemetry():
    """Initialize OpenTelemetry tracing and metrics with Application Insights exporter.

    Requires APPLICATIONINSIGHTS_CONNECTION_STRING in environment.
    Falls back to local-only metrics if not configured."""
    global _tracer, _meter, _metrics_initialized

    if _metrics_initialized:
        return

    connection_string = os.environ.get("APPLICATIONINSIGHTS_CONNECTION_STRING")
    if not connection_string:
        logger.info(
            "Monitoring: APPLICATIONINSIGHTS_CONNECTION_STRING not set. "
            "Using local-only metrics. Set the env var to export to Application Insights."
        )
        _metrics_initialized = True
        return

    try:
        from opentelemetry import trace, metrics
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
        from opentelemetry.sdk.resources import Resource
        from azure.monitor.opentelemetry.exporter import (
            AzureMonitorTraceExporter,
            AzureMonitorMetricExporter,
        )

        resource = Resource.create({
            "service.name": "wanderlux-social-agent",
            "service.version": "1.0.0",
            "service.instance.id": os.environ.get("HOSTNAME", "local"),
        })

        # Tracing
        trace_exporter = AzureMonitorTraceExporter(connection_string=connection_string)
        tracer_provider = TracerProvider(resource=resource)
        tracer_provider.add_span_processor(BatchSpanProcessor(trace_exporter))
        trace.set_tracer_provider(tracer_provider)
        _tracer = trace.get_tracer("wanderlux.social.agent", "1.0.0")

        # Metrics
        metric_exporter = AzureMonitorMetricExporter(connection_string=connection_string)
        metric_reader = PeriodicExportingMetricReader(metric_exporter, export_interval_millis=60000)
        meter_provider = MeterProvider(resource=resource, metric_readers=[metric_reader])
        metrics.set_meter_provider(meter_provider)
        _meter = metrics.get_meter("wanderlux.social.agent", "1.0.0")

        logger.info("Monitoring: OpenTelemetry + Application Insights initialized successfully.")
        _metrics_initialized = True

    except ImportError as e:
        logger.warning(
            "Monitoring: OpenTelemetry packages not installed (%s). "
            "Install with: pip install opentelemetry-sdk azure-monitor-opentelemetry-exporter. "
            "Falling back to local-only metrics.",
            e,
        )
        _metrics_initialized = True
    except Exception as e:
        logger.error("Monitoring: Failed to initialize OpenTelemetry: %s", e)
        _metrics_initialized = True


# ──────────────────────────────────────────────────────────────────────────────
# OTEL METRIC INSTRUMENTS (lazy-initialized)
# ──────────────────────────────────────────────────────────────────────────────

_otel_request_counter = None
_otel_error_counter = None
_otel_latency_histogram = None
_otel_safety_counter = None
_otel_tool_counter = None


def _ensure_otel_instruments():
    """Create OTEL metric instruments if meter is available."""
    global _otel_request_counter, _otel_error_counter, _otel_latency_histogram
    global _otel_safety_counter, _otel_tool_counter

    if _meter is None or _otel_request_counter is not None:
        return

    _otel_request_counter = _meter.create_counter(
        "wanderlux.agent.requests",
        description="Total agent requests",
        unit="1",
    )
    _otel_error_counter = _meter.create_counter(
        "wanderlux.agent.errors",
        description="Total agent errors",
        unit="1",
    )
    _otel_latency_histogram = _meter.create_histogram(
        "wanderlux.agent.latency",
        description="Agent request latency",
        unit="ms",
    )
    _otel_safety_counter = _meter.create_counter(
        "wanderlux.agent.safety_blocks",
        description="Requests blocked by safety layer",
        unit="1",
    )
    _otel_tool_counter = _meter.create_counter(
        "wanderlux.agent.tool_calls",
        description="Tool invocations by the agent",
        unit="1",
    )


# ──────────────────────────────────────────────────────────────────────────────
# TRACING HELPERS
# ──────────────────────────────────────────────────────────────────────────────


def start_trace(operation_name: str, attributes: Optional[dict] = None):
    """Start an OpenTelemetry span for a given operation.

    Returns a context-manager span (use with `with start_trace(...) as span:`).
    If OTEL is not configured, returns a no-op context manager."""
    _init_opentelemetry()

    if _tracer:
        span = _tracer.start_as_current_span(operation_name)
        # Note: attributes are applied after entering the span context
        # by the caller using span.set_attribute() if needed
        return span

    # No-op fallback
    return nullcontext()


# ──────────────────────────────────────────────────────────────────────────────
# METRIC RECORDING
# ──────────────────────────────────────────────────────────────────────────────


def record_request(success: bool, latency_ms: float, platform: str = "unknown"):
    """Record a completed agent request."""
    _init_opentelemetry()
    _ensure_otel_instruments()

    with _metrics_lock:
        _local_metrics["total_requests"] += 1
        if success:
            _local_metrics["successful_requests"] += 1
        else:
            _local_metrics["failed_requests"] += 1
        _local_metrics["total_latency_ms"] += latency_ms
        _local_metrics["platform_requests"][platform] = (
            _local_metrics["platform_requests"].get(platform, 0) + 1
        )

    # OTEL export
    if _otel_request_counter:
        _otel_request_counter.add(1, {"success": str(success), "platform": platform})
    if _otel_latency_histogram:
        _otel_latency_histogram.record(latency_ms, {"platform": platform})
    if not success and _otel_error_counter:
        _otel_error_counter.add(1, {"platform": platform})


def record_safety_block(direction: str, category: str):
    """Record a safety-blocked request (direction: 'input' or 'output')."""
    _init_opentelemetry()
    _ensure_otel_instruments()

    key = f"safety_blocked_{direction}s"
    with _metrics_lock:
        if key in _local_metrics:
            _local_metrics[key] += 1

    if _otel_safety_counter:
        _otel_safety_counter.add(1, {"direction": direction, "category": category})

    logger.info("Monitoring: Safety block recorded [%s] category=%s", direction, category)


def record_tool_call(tool_name: str, latency_ms: float = 0.0, success: bool = True):
    """Record a tool invocation by the agent."""
    _init_opentelemetry()
    _ensure_otel_instruments()

    with _metrics_lock:
        if tool_name not in _local_metrics["tool_calls"]:
            _local_metrics["tool_calls"][tool_name] = {"count": 0, "total_ms": 0.0, "errors": 0}
        _local_metrics["tool_calls"][tool_name]["count"] += 1
        _local_metrics["tool_calls"][tool_name]["total_ms"] += latency_ms
        if not success:
            _local_metrics["tool_calls"][tool_name]["errors"] += 1

    if _otel_tool_counter:
        _otel_tool_counter.add(1, {"tool": tool_name, "success": str(success)})


def record_error(error_type: str, detail: str):
    """Record an error event."""
    with _metrics_lock:
        _local_metrics["errors"].append({
            "type": error_type,
            "detail": detail[:500],
            "timestamp": datetime.now(timezone.utc).isoformat(),
        })
        # Keep only last 100 errors in memory
        if len(_local_metrics["errors"]) > 100:
            _local_metrics["errors"] = _local_metrics["errors"][-100:]


# ──────────────────────────────────────────────────────────────────────────────
# FUNCTION DECORATOR — Auto-instrument any function
# ──────────────────────────────────────────────────────────────────────────────


def traced(operation_name: Optional[str] = None):
    """Decorator that automatically traces and times a function.

    Usage:
        @traced("generate_post")
        def generate_post(...): ...

        @traced()
        async def my_async_fn(...): ...
    """
    def decorator(func: Callable):
        name = operation_name or func.__name__

        @wraps(func)
        async def async_wrapper(*args, **kwargs):
            _init_opentelemetry()
            start = time.perf_counter()
            try:
                with start_trace(name):
                    result = await func(*args, **kwargs)
                elapsed = (time.perf_counter() - start) * 1000
                record_tool_call(name, latency_ms=elapsed, success=True)
                return result
            except Exception as e:
                elapsed = (time.perf_counter() - start) * 1000
                record_tool_call(name, latency_ms=elapsed, success=False)
                record_error(type(e).__name__, str(e))
                raise

        @wraps(func)
        def sync_wrapper(*args, **kwargs):
            _init_opentelemetry()
            start = time.perf_counter()
            try:
                with start_trace(name):
                    result = func(*args, **kwargs)
                elapsed = (time.perf_counter() - start) * 1000
                record_tool_call(name, latency_ms=elapsed, success=True)
                return result
            except Exception as e:
                elapsed = (time.perf_counter() - start) * 1000
                record_tool_call(name, latency_ms=elapsed, success=False)
                record_error(type(e).__name__, str(e))
                raise

        import asyncio as _asyncio
        if _asyncio.iscoroutinefunction(func):
            return async_wrapper
        return sync_wrapper

    return decorator


# ──────────────────────────────────────────────────────────────────────────────
# HEALTH & METRICS DASHBOARD
# ──────────────────────────────────────────────────────────────────────────────


def get_metrics_summary() -> dict:
    """Return a summary of all collected metrics (for health endpoints and dashboards)."""
    with _metrics_lock:
        total = _local_metrics["total_requests"]
        avg_latency = (
            round(_local_metrics["total_latency_ms"] / total, 2) if total > 0 else 0.0
        )

        return {
            "agent": "WanderLux Social Media Content Agent",
            "uptime_since": _local_metrics["start_time"],
            "requests": {
                "total": total,
                "successful": _local_metrics["successful_requests"],
                "failed": _local_metrics["failed_requests"],
                "success_rate": (
                    f"{round(_local_metrics['successful_requests'] / total * 100, 1)}%"
                    if total > 0 else "N/A"
                ),
            },
            "latency": {
                "average_ms": avg_latency,
                "total_ms": round(_local_metrics["total_latency_ms"], 2),
            },
            "safety": {
                "blocked_inputs": _local_metrics["safety_blocked_inputs"],
                "blocked_outputs": _local_metrics["safety_blocked_outputs"],
            },
            "tool_usage": dict(_local_metrics["tool_calls"]),
            "platform_breakdown": dict(_local_metrics["platform_requests"]),
            "recent_errors": list(_local_metrics["errors"][-5:]),
            "telemetry_backend": (
                "Azure Application Insights" if _tracer else "Local only (set APPLICATIONINSIGHTS_CONNECTION_STRING)"
            ),
        }


# ──────────────────────────────────────────────────────────────────────────────
# LOCAL METRICS LOG — Persist metrics to file for offline analysis
# ──────────────────────────────────────────────────────────────────────────────

METRICS_LOG_DIR = Path(__file__).parent.parent / "data" / "metrics_logs"


def flush_metrics_to_file():
    """Write current metrics summary to a timestamped JSON file."""
    METRICS_LOG_DIR.mkdir(exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    filepath = METRICS_LOG_DIR / f"metrics_{timestamp}.json"
    summary = get_metrics_summary()
    summary["flushed_at"] = datetime.now(timezone.utc).isoformat()
    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2, default=str)
    logger.info("Monitoring: Metrics flushed to %s", filepath)
    return str(filepath)
