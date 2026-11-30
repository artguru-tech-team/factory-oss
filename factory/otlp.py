"""OTLP trace telemetry export for SigNoz.

Streams agent turn traces over OTLP/HTTP JSON (POST /v1/traces).
Operates safely behind config: when signoz.otlp_endpoint (or telemetry.signoz_endpoint)
is unset or empty, the exporter is a safe no-op that performs no network calls.
Ingestion API key is loaded from secrets/signoz-key (via `factory secret set signoz-key`).
"""

import json
import os
import secrets as stdlib_secrets
import time
import urllib.error
import urllib.parse
import urllib.request

from . import config, secrets
from .store import FactoryError

USER_AGENT = "factory-agent/1.0 (OTLP trace telemetry)"
DEFAULT_SERVICE_NAME = "factory-agent"


def get_endpoint():
    """Return normalized SigNoz OTLP HTTP traces endpoint, or None if unset."""
    ep = config.get("signoz.otlp_endpoint") or config.get("telemetry.signoz_endpoint")
    if not ep or not isinstance(ep, str) or not ep.strip():
        return None
    ep = ep.strip()
    if not (ep.startswith("http://") or ep.startswith("https://")):
        ep = f"http://{ep}"
    ep = ep.rstrip("/")
    if not ep.endswith("/v1/traces"):
        ep = f"{ep}/v1/traces"
    return ep


def get_key():
    """Return SigNoz API key from secrets, or None if unset."""
    try:
        return secrets.get_secret("signoz-key")
    except Exception:
        return None


def is_enabled():
    """True if SigNoz OTLP traces exporter is configured with an endpoint."""
    return get_endpoint() is not None


def status():
    """Safe status dictionary without leaking secret values."""
    ep = get_endpoint()
    has_key = bool(get_key())
    return {
        "enabled": ep is not None,
        "endpoint": ep,
        "has_key": has_key,
    }


def _random_hex(bytes_len):
    """Return random lowercase hex string of given byte length."""
    return stdlib_secrets.token_hex(bytes_len)


def _otlp_value(val):
    """Convert a Python value into OTLP AnyValue format."""
    if isinstance(val, bool):
        return {"boolValue": val}
    if isinstance(val, int):
        return {"intValue": str(val)}
    if isinstance(val, float):
        return {"doubleValue": float(val)}
    if isinstance(val, list):
        return {"arrayValue": {"values": [_otlp_value(x) for x in val]}}
    if isinstance(val, dict):
        return {"kvlistValue": {"values": [{"key": str(k), "value": _otlp_value(v)} for k, v in val.items()]}}
    return {"stringValue": str(val)}


def _otlp_attributes(attrs):
    """Convert dict into list of OTLP KeyValue objects."""
    if not attrs or not isinstance(attrs, dict):
        return []
    return [{"key": str(k), "value": _otlp_value(v)} for k, v in attrs.items() if v is not None]


def build_span(
    name,
    start_time_ns=None,
    end_time_ns=None,
    attributes=None,
    span_id=None,
    parent_span_id=None,
    trace_id=None,
    kind=1,
    status_code=1,
    status_message=None,
):
    """Build a single OTLP span dictionary.

    kind: 1=INTERNAL, 2=SERVER, 3=CLIENT, 4=PRODUCER, 5=CONSUMER.
    status_code: 0=UNSET, 1=OK, 2=ERROR.
    """
    now_ns = int(time.time() * 1_000_000_000)
    start_ns = int(start_time_ns) if start_time_ns is not None else now_ns
    end_ns = int(end_time_ns) if end_time_ns is not None else (start_ns + 10_000_000)  # default 10ms

    span = {
        "traceId": trace_id or _random_hex(16),
        "spanId": span_id or _random_hex(8),
        "name": str(name),
        "kind": kind,
        "startTimeUnixNano": str(start_ns),
        "endTimeUnixNano": str(end_ns),
        "attributes": _otlp_attributes(attributes or {}),
        "status": {"code": status_code},
    }
    if parent_span_id:
        span["parentSpanId"] = str(parent_span_id)
    if status_message and status_code != 1:
        span["status"]["message"] = str(status_message)
    return span


def build_turn_trace(
    agent_handle,
    model,
    turn=1,
    project=None,
    unit=None,
    thread_id=None,
    cost=None,
    status="ok",
    spans=None,
    start_time_ns=None,
    end_time_ns=None,
    trace_id=None,
):
    """Build root 'agent.turn' span and link child spans for an agent turn.

    Returns a list of all spans belonging to the turn trace.
    """
    trace_id = trace_id or _random_hex(16)
    root_span_id = _random_hex(8)

    now_ns = int(time.time() * 1_000_000_000)
    root_start = int(start_time_ns) if start_time_ns is not None else now_ns
    root_end = int(end_time_ns) if end_time_ns is not None else (root_start + 100_000_000)

    root_attrs = {
        "service.name": DEFAULT_SERVICE_NAME,
        "agent.handle": agent_handle,
        "agent.model": model,
        "turn": turn,
        "status": status,
    }
    if project:
        root_attrs["factory.project"] = project
    if unit:
        root_attrs["factory.unit"] = unit
    if thread_id:
        root_attrs["t3.thread_id"] = thread_id
    if cost is not None:
        root_attrs["cost"] = str(cost)

    root_span = build_span(
        name="agent.turn",
        start_time_ns=root_start,
        end_time_ns=root_end,
        attributes=root_attrs,
        span_id=root_span_id,
        trace_id=trace_id,
        kind=1,  # INTERNAL
        status_code=1 if status == "ok" else 2,
    )

    out_spans = [root_span]

    if spans:
        for child in spans:
            c = dict(child)
            c["traceId"] = trace_id
            if "parentSpanId" not in c or not c["parentSpanId"]:
                c["parentSpanId"] = root_span_id
            out_spans.append(c)

    return out_spans


def build_otlp_payload(spans, service_name=DEFAULT_SERVICE_NAME, resource_attributes=None):
    """Wrap a list of spans in standard OTLP/HTTP JSON resourceSpans."""
    res_attrs = {"service.name": service_name}
    if resource_attributes and isinstance(resource_attributes, dict):
        res_attrs.update(resource_attributes)

    return {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": _otlp_attributes(res_attrs),
                },
                "scopeSpans": [
                    {
                        "scope": {
                            "name": "factory.tracer",
                            "version": "1.0.0",
                        },
                        "spans": spans,
                    }
                ],
            }
        ]
    }


def sample_turn_trace(project="fac-metrics", agent_handle="1D509", model="claude-sonnet-5", turn=1):
    """Generate a realistic sample agent turn trace matching prototype/metrics.html."""
    trace_id = _random_hex(16)
    root_span_id = _random_hex(8)
    now_ns = int(time.time() * 1_000_000_000)

    # 4.82s total turn duration
    dur_ns = 4_820_000_000
    t0 = now_ns - dur_ns

    root_span = build_span(
        name="agent.turn",
        start_time_ns=t0,
        end_time_ns=now_ns,
        attributes={
            "service.name": DEFAULT_SERVICE_NAME,
            "agent.handle": agent_handle,
            "agent.model": model,
            "t3.thread_id": f"mcp:launch:{_random_hex(12)}",
            "factory.project": project,
            "factory.unit": "OTLP telemetry exporter",
            "turn": turn,
            "cost": "$0.0241",
            "status": "ok",
        },
        span_id=root_span_id,
        trace_id=trace_id,
        kind=1,
    )

    # Child spans
    s_llm = build_span(
        name=f"llm.generate:{model.split('-')[-1] if '-' in model else model}",
        start_time_ns=t0 + int(0.02 * dur_ns),
        end_time_ns=t0 + int(0.46 * dur_ns),
        attributes={
            "model": model,
            "tokens.prompt": 4820,
            "tokens.completion": 380,
            "tokens.cache_read": 12400,
            "latency_ms": 2140,
            "cost": "$0.0162",
        },
        parent_span_id=root_span_id,
        trace_id=trace_id,
        kind=3,  # CLIENT
    )

    s_cmd = build_span(
        name="tool:run_command",
        start_time_ns=t0 + int(0.47 * dur_ns),
        end_time_ns=t0 + int(0.85 * dur_ns),
        attributes={
            "tool": "run_command",
            "cmd": "pytest tests/test_otlp.py",
            "exit_code": 0,
            "stdout_bytes": 1420,
        },
        parent_span_id=root_span_id,
        trace_id=trace_id,
        kind=1,
    )

    s_edit = build_span(
        name="tool:edit_file",
        start_time_ns=t0 + int(0.86 * dur_ns),
        end_time_ns=t0 + int(0.88 * dur_ns),
        attributes={
            "tool": "edit_file",
            "path": "factory/otlp.py",
            "lines_changed": 14,
        },
        parent_span_id=root_span_id,
        trace_id=trace_id,
        kind=1,
    )

    s_git = build_span(
        name="git.commit",
        start_time_ns=t0 + int(0.89 * dur_ns),
        end_time_ns=t0 + int(0.92 * dur_ns),
        attributes={
            "git.branch": "factory/feat/otlp-traces",
            "commit.sha": _random_hex(4),
            "message": "feat(telemetry): SigNoz OTLP traces exporter",
        },
        parent_span_id=root_span_id,
        trace_id=trace_id,
        kind=1,
    )

    s_export = build_span(
        name="otlp.export",
        start_time_ns=t0 + int(0.93 * dur_ns),
        end_time_ns=t0 + int(0.95 * dur_ns),
        attributes={
            "otlp.endpoint": get_endpoint() or "http://signoz.example.com:4318/v1/traces",
            "spans_exported": 6,
            "status": "200 OK",
        },
        parent_span_id=root_span_id,
        trace_id=trace_id,
        kind=3,
    )

    return [root_span, s_llm, s_cmd, s_edit, s_git, s_export]


def export_trace(payload_or_spans, endpoint=None, key=None, timeout=10):
    """Export spans or pre-built payload to SigNoz OTLP traces collector.

    Safe no-op when endpoint is not configured (returns disabled status).
    Handles network errors gracefully without crashing callers.
    """
    target_endpoint = endpoint or get_endpoint()
    if not target_endpoint:
        return {
            "status": "disabled",
            "sent": 0,
            "reason": "SigNoz OTLP endpoint is not configured (signoz.otlp_endpoint / telemetry.signoz_endpoint)",
        }

    if isinstance(payload_or_spans, list):
        payload = build_otlp_payload(payload_or_spans)
        span_count = len(payload_or_spans)
    elif isinstance(payload_or_spans, dict):
        payload = payload_or_spans
        # Count spans if standard structure
        span_count = 0
        for rs in payload.get("resourceSpans", []):
            for ss in rs.get("scopeSpans", []):
                span_count += len(ss.get("spans", []))
    else:
        raise FactoryError("payload must be a list of spans or an OTLP JSON dictionary")

    headers = {
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
    }
    api_key = key if key is not None else get_key()
    if api_key:
        headers["SIGNOZ-API-KEY"] = str(api_key).strip()

    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(target_endpoint, data=body, headers=headers, method="POST")

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw_code = resp.status if hasattr(resp, "status") else resp.getcode()
            try:
                code = int(raw_code)
            except Exception:
                code = 200
            return {
                "status": "ok",
                "sent": span_count,
                "code": code,
                "endpoint": target_endpoint,
            }
    except urllib.error.HTTPError as e:
        return {
            "status": "error",
            "sent": 0,
            "code": e.code,
            "error": f"HTTP {e.code}: {e.reason}",
            "endpoint": target_endpoint,
        }
    except urllib.error.URLError as e:
        return {
            "status": "error",
            "sent": 0,
            "error": f"Connection error: {e.reason}",
            "endpoint": target_endpoint,
        }
    except Exception as e:
        return {
            "status": "error",
            "sent": 0,
            "error": str(e),
            "endpoint": target_endpoint,
        }
