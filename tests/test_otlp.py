"""Tests for SigNoz OTLP trace telemetry exporter and CLI commands."""
import io
import json
import os
import tempfile
import unittest
from unittest import mock
import urllib.error

from factory import cli, config, otlp, secrets, store
from factory.store import FactoryError


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
        code = cli.main(["--json", *argv])
    return code, (json.loads(out.getvalue()) if code == 0 and out.getvalue().strip() else None), err.getvalue()


class TestOtlp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_home = os.environ.get("FACTORY_HOME")
        os.environ["FACTORY_HOME"] = self.tmp.name

    def tearDown(self):
        if self.orig_home is not None:
            os.environ["FACTORY_HOME"] = self.orig_home
        else:
            os.environ.pop("FACTORY_HOME", None)
        self.tmp.cleanup()

    def test_endpoint_and_key_resolution(self):
        # Unset initially
        self.assertIsNone(otlp.get_endpoint())
        self.assertFalse(otlp.is_enabled())
        self.assertIsNone(otlp.get_key())

        # Check status does not leak secret
        st = otlp.status()
        self.assertEqual(st, {"enabled": False, "endpoint": None, "has_key": False})

        # Set config signoz.otlp_endpoint
        config.set_value("signoz.otlp_endpoint", "http://signoz.internal:4318")
        self.assertEqual(otlp.get_endpoint(), "http://signoz.internal:4318/v1/traces")
        self.assertTrue(otlp.is_enabled())

        # When endpoint already ends in /v1/traces
        config.set_value("signoz.otlp_endpoint", "https://ingest.signoz.cloud/v1/traces")
        self.assertEqual(otlp.get_endpoint(), "https://ingest.signoz.cloud/v1/traces")

        # Fallback to telemetry.signoz_endpoint
        store.write("config.json", {})
        config.set_value("telemetry.signoz_endpoint", "http://collector:4318")
        self.assertEqual(otlp.get_endpoint(), "http://collector:4318/v1/traces")

        # Set secret signoz-key
        with mock.patch("sys.stdin", io.StringIO("secret-sz-key-123\n")):
            secrets.set_secret("signoz-key")
        self.assertEqual(otlp.get_key(), "secret-sz-key-123")

        st = otlp.status()
        self.assertTrue(st["enabled"])
        self.assertEqual(st["endpoint"], "http://collector:4318/v1/traces")
        self.assertTrue(st["has_key"])
        # Secret value itself is never in status dict
        self.assertNotIn("secret-sz-key-123", str(st))

    def test_build_span(self):
        span = otlp.build_span(
            name="tool:run_command",
            start_time_ns=1000,
            end_time_ns=2000,
            attributes={"tool": "run_command", "exit_code": 0, "active": True, "score": 9.5},
            kind=1,
            status_code=1,
        )
        self.assertEqual(span["name"], "tool:run_command")
        self.assertEqual(span["startTimeUnixNano"], "1000")
        self.assertEqual(span["endTimeUnixNano"], "2000")
        self.assertEqual(len(span["spanId"]), 16)
        self.assertEqual(len(span["traceId"]), 32)
        self.assertEqual(span["status"], {"code": 1})

        # Check attribute serialization types
        attr_dict = {a["key"]: a["value"] for a in span["attributes"]}
        self.assertEqual(attr_dict["tool"], {"stringValue": "run_command"})
        self.assertEqual(attr_dict["exit_code"], {"intValue": "0"})
        self.assertEqual(attr_dict["active"], {"boolValue": True})
        self.assertEqual(attr_dict["score"], {"doubleValue": 9.5})

    def test_build_turn_trace(self):
        child = otlp.build_span("tool:edit_file", attributes={"path": "main.py"})
        spans = otlp.build_turn_trace(
            agent_handle="1D509",
            model="claude-sonnet-5",
            turn=14,
            project="fac-metrics",
            unit="OTLP Traces",
            thread_id="mcp:launch:abc",
            cost="$0.0241",
            status="ok",
            spans=[child],
        )

        self.assertEqual(len(spans), 2)
        root = spans[0]
        self.assertEqual(root["name"], "agent.turn")
        self.assertEqual(root["kind"], 1)

        root_attrs = {a["key"]: a["value"] for a in root["attributes"]}
        self.assertEqual(root_attrs["agent.handle"]["stringValue"], "1D509")
        self.assertEqual(root_attrs["agent.model"]["stringValue"], "claude-sonnet-5")
        self.assertEqual(root_attrs["factory.project"]["stringValue"], "fac-metrics")
        self.assertEqual(root_attrs["factory.unit"]["stringValue"], "OTLP Traces")
        self.assertEqual(root_attrs["t3.thread_id"]["stringValue"], "mcp:launch:abc")
        self.assertEqual(root_attrs["turn"]["intValue"], "14")
        self.assertEqual(root_attrs["cost"]["stringValue"], "$0.0241")
        self.assertEqual(root_attrs["status"]["stringValue"], "ok")

        # Child span has root's traceId and parentSpanId = root's spanId
        linked_child = spans[1]
        self.assertEqual(linked_child["traceId"], root["traceId"])
        self.assertEqual(linked_child["parentSpanId"], root["spanId"])

    def test_build_otlp_payload(self):
        spans = otlp.sample_turn_trace(project="fac-metrics")
        payload = otlp.build_otlp_payload(spans, service_name="custom-agent")

        self.assertIn("resourceSpans", payload)
        rs = payload["resourceSpans"][0]
        res_attrs = {a["key"]: a["value"]["stringValue"] for a in rs["resource"]["attributes"]}
        self.assertEqual(res_attrs["service.name"], "custom-agent")

        scope_spans = rs["scopeSpans"][0]
        self.assertEqual(scope_spans["scope"]["name"], "factory.tracer")
        self.assertEqual(len(scope_spans["spans"]), 6)

    def test_export_trace_disabled_noop(self):
        # When unset, no network request is executed
        with mock.patch("urllib.request.urlopen") as mock_open:
            res = otlp.export_trace([{"name": "test"}])
            self.assertEqual(res["status"], "disabled")
            self.assertEqual(res["sent"], 0)
            mock_open.assert_not_called()

    def test_export_trace_success(self):
        config.set_value("signoz.otlp_endpoint", "http://signoz.internal:4318")
        with mock.patch("sys.stdin", io.StringIO("sz-key-999\n")):
            secrets.set_secret("signoz-key")

        spans = otlp.sample_turn_trace()

        mock_resp = mock.MagicMock()
        mock_resp.status = 200
        mock_resp.getcode.return_value = 200
        mock_resp.__enter__.return_value = mock_resp

        with mock.patch("urllib.request.urlopen", return_value=mock_resp) as mock_open:
            mock_open.return_value.__enter__.return_value = mock_resp
            res = otlp.export_trace(spans)

            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["sent"], 6)
            self.assertEqual(res["code"], 200)

            # Verify request
            self.assertEqual(mock_open.call_count, 1)
            req = mock_open.call_args[0][0]
            self.assertEqual(req.full_url, "http://signoz.internal:4318/v1/traces")
            self.assertEqual(req.get_method(), "POST")
            self.assertEqual(req.headers["Content-type"], "application/json")
            self.assertEqual(req.headers["Signoz-api-key"], "sz-key-999")

            # Verify body is valid JSON
            body = json.loads(req.data.decode("utf-8"))
            self.assertIn("resourceSpans", body)

    def test_export_trace_errors(self):
        config.set_value("signoz.otlp_endpoint", "http://signoz.internal:4318")

        # HTTP error
        http_err = urllib.error.HTTPError("http://signoz.internal:4318/v1/traces", 500, "Internal Server Error", {}, None)
        with mock.patch("urllib.request.urlopen", side_effect=http_err):
            res = otlp.export_trace([{"name": "test"}])
            self.assertEqual(res["status"], "error")
            self.assertEqual(res["code"], 500)
            self.assertIn("HTTP 500", res["error"])

        # URL error (network down)
        url_err = urllib.error.URLError("Connection refused")
        with mock.patch("urllib.request.urlopen", side_effect=url_err):
            res = otlp.export_trace([{"name": "test"}])
            self.assertEqual(res["status"], "error")
            self.assertIn("Connection error", res["error"])


class TestTelemetryCli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_home = os.environ.get("FACTORY_HOME")
        os.environ["FACTORY_HOME"] = self.tmp.name

    def tearDown(self):
        if self.orig_home is not None:
            os.environ["FACTORY_HOME"] = self.orig_home
        else:
            os.environ.pop("FACTORY_HOME", None)
        self.tmp.cleanup()

    def test_cli_telemetry_status(self):
        code, obj, err = run_cli("telemetry", "status")
        self.assertEqual(code, 0)
        self.assertFalse(obj["enabled"])
        self.assertIsNone(obj["endpoint"])
        self.assertFalse(obj["has_key"])

        # Configure endpoint and key
        config.set_value("signoz.otlp_endpoint", "https://signoz.example.com:4318")
        with mock.patch("sys.stdin", io.StringIO("test-key\n")):
            secrets.set_secret("signoz-key")

        code, obj, err = run_cli("telemetry", "status")
        self.assertEqual(code, 0)
        self.assertTrue(obj["enabled"])
        self.assertEqual(obj["endpoint"], "https://signoz.example.com:4318/v1/traces")
        self.assertTrue(obj["has_key"])

    def test_cli_telemetry_test_dry_run(self):
        code, obj, err = run_cli("telemetry", "test", "--dry-run", "--project", "fac-metrics")
        self.assertEqual(code, 0)
        self.assertEqual(obj["status"], "dry-run")
        self.assertEqual(obj["spans_count"], 6)
        self.assertIn("resourceSpans", obj["payload"])

    def test_cli_metrics_aliases(self):
        code, obj, err = run_cli("metrics", "telemetry")
        self.assertEqual(code, 0)
        self.assertFalse(obj["enabled"])

        code, obj, err = run_cli("metrics", "trace", "--dry-run")
        self.assertEqual(code, 0)
        self.assertEqual(obj["status"], "dry-run")
        self.assertEqual(obj["spans_count"], 6)

    def test_cli_telemetry_export(self):
        sample_file = os.path.join(self.tmp.name, "sample_trace.json")
        spans = otlp.sample_turn_trace()
        payload = otlp.build_otlp_payload(spans)
        with open(sample_file, "w") as f:
            json.dump(payload, f)

        # Unset -> disabled
        code, obj, err = run_cli("telemetry", "export", sample_file)
        self.assertEqual(code, 0)
        self.assertEqual(obj["status"], "disabled")

        # Mocked success
        mock_resp = mock.MagicMock()
        mock_resp.status = 200
        mock_resp.getcode.return_value = 200
        mock_resp.__enter__.return_value = mock_resp

        with mock.patch("urllib.request.urlopen", return_value=mock_resp):
            code, obj, err = run_cli("telemetry", "export", sample_file, "--endpoint", "http://test:4318/v1/traces")
            self.assertEqual(code, 0)
            self.assertEqual(obj["status"], "ok")
            self.assertEqual(obj["sent"], 6)

        # Nonexistent file -> fails
        code, _, err = run_cli("telemetry", "export", "/no/such/file.json")
        self.assertEqual(code, 1)
        self.assertIn("file not found", err)


if __name__ == "__main__":
    unittest.main()
