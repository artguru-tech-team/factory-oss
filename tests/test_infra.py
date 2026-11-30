"""Unit tests for factory.infra (Infra lane core engine, checks, runbooks, and CLI)."""
import contextlib
import io
import json
import os
import tempfile
import unittest

from factory import cli, infra, store
from factory.store import FactoryError


def run_cli(*argv):
    """Run CLI with --json and return (code, parsed_json, err)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["--json", *argv])
    val = None
    if code == 0 and out.getvalue().strip():
        try:
            val = json.loads(out.getvalue())
        except json.JSONDecodeError:
            val = out.getvalue()
    return code, val, err.getvalue()


def run_cli_text(*argv):
    """Run CLI without --json and return (code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class TestInfra(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)

    def test_policy_d1127_is_safe(self):
        # Safe actions
        self.assertTrue(infra.is_safe("safe-disk-purge"))
        self.assertTrue(infra.is_safe("service-restart"))
        self.assertTrue(infra.is_safe("purge-logs"))
        self.assertTrue(infra.is_safe("purge-worktrees"))
        self.assertTrue(infra.is_safe("disk-vacuum"))
        self.assertTrue(infra.is_safe("caddy-reload"))
        self.assertTrue(infra.is_safe("safe-custom-action"))
        self.assertTrue(infra.is_safe("vacuum-temp"))

        # Risky actions requiring owner approval
        self.assertFalse(infra.is_safe("keydb-memory-cap"))
        self.assertFalse(infra.is_safe("package-install"))
        self.assertFalse(infra.is_safe("package-upgrade"))
        self.assertFalse(infra.is_safe("config-edit"))
        self.assertFalse(infra.is_safe("firewall-update"))
        self.assertFalse(infra.is_safe("database-config"))
        self.assertFalse(infra.is_safe("database-restart"))

        # Unknown action defaults to False
        self.assertFalse(infra.is_safe("arbitrary-cmd"))
        self.assertFalse(infra.is_safe(""))
        self.assertFalse(infra.is_safe(None))

    def test_d1229_backoff_delays(self):
        delays = [1.5, 3.0, 6.0, 12.0, 30.0, 60.0]
        for i, expected in enumerate(delays):
            self.assertEqual(infra.get_backoff_delay(i), expected)
        # Clamps
        self.assertEqual(infra.get_backoff_delay(-1), 1.5)
        self.assertEqual(infra.get_backoff_delay(10), 60.0)

    def test_state_persistence(self):
        st = infra.load_state()
        self.assertIn("nodes", st)
        self.assertIn("runbooks", st)
        self.assertEqual(len(st["nodes"]), 3)

        st["nodes"][0]["name"] = "custom-node.example.com"
        infra.save_state(st)

        st2 = infra.load_state()
        self.assertEqual(st2["nodes"][0]["name"], "custom-node.example.com")

    def test_6_check_categories(self):
        # Category 1: Disk
        disk_ok = infra.check_disk({"disk_pct": 50})
        self.assertEqual(disk_ok["status"], "ok")
        disk_warn = infra.check_disk({"disk_pct": 85})
        self.assertEqual(disk_warn["status"], "warn")
        disk_crit = infra.check_disk({"disk_pct": 95})
        self.assertEqual(disk_crit["status"], "crit")

        # Category 2: Memory
        mem_ok = infra.check_memory({"mem_pct": 60})
        self.assertEqual(mem_ok["status"], "ok")
        mem_warn = infra.check_memory({"mem_pct": 92})
        self.assertEqual(mem_warn["status"], "warn")

        # Category 3: Services
        svc_ok = infra.check_services({"services": ["caddy", "worker"]})
        self.assertEqual(svc_ok["status"], "ok")
        svc_fail = infra.check_services({"services": ["caddy", "worker"], "failed_services": ["worker"]})
        self.assertEqual(svc_fail["status"], "crit")

        # Category 4: TLS
        tls_ok = infra.check_tls({"days_left": 65})
        self.assertEqual(tls_ok["status"], "ok")
        tls_warn = infra.check_tls({"days_left": 20})
        self.assertEqual(tls_warn["status"], "warn")

        # Category 5: Backups
        bkp_ok = infra.check_backups({"verified": True, "last_backup_hours": 3})
        self.assertEqual(bkp_ok["status"], "ok")
        bkp_fail = infra.check_backups({"verified": False})
        self.assertEqual(bkp_fail["status"], "crit")
        bkp_stale = infra.check_backups({"verified": True, "last_backup_hours": 30})
        self.assertEqual(bkp_stale["status"], "crit")

        # Category 6: Crons
        cron_ok = infra.check_crons({"failed_crons": []})
        self.assertEqual(cron_ok["status"], "ok")
        cron_fail = infra.check_crons({"failed_crons": ["backup.timer"]})
        self.assertEqual(cron_fail["status"], "crit")

    def test_run_checks_and_findings(self):
        ctx = {
            "disk": {"disk_pct": 92},
            "memory": {"mem_pct": 94},
            "services": {"failed_services": ["worker"]},
        }
        res = infra.run_checks(ctx)
        self.assertEqual(len(res["checks"]), 6)
        self.assertEqual(len(res["findings"]), 3)

        st = infra.load_state()
        self.assertIsNotNone(st["last_check"])
        self.assertEqual(len(st["checks"]), 6)

    def test_execute_runbook_safe_and_dry_run(self):
        # Unknown runbook raises FactoryError
        with self.assertRaises(FactoryError):
            infra.execute_runbook("non-existent-rb")

        # Dry run safe-disk-purge
        res = infra.execute_runbook("safe-disk-purge", dry_run=True)
        self.assertTrue(res["safe"])
        self.assertTrue(res["dry_run"])
        self.assertTrue(res["success"])
        self.assertIn("(dry run: skipped execution)", res["output"])

        # Simulated run with custom executor
        commands_run = []

        def mock_exec(cmd):
            commands_run.append(cmd)
            return 0, f"ok: {cmd}"

        res2 = infra.execute_runbook("safe-disk-purge", executor=mock_exec)
        self.assertTrue(res2["success"])
        self.assertEqual(len(commands_run), 3)

        # Log entry was appended to state
        st = infra.load_state()
        self.assertEqual(len(st["remediations"]), 2)

    def test_execute_runbook_failure_backoff(self):
        def failing_exec(cmd):
            return 1, "error executing command"

        res = infra.execute_runbook("safe-disk-purge", executor=failing_exec)
        self.assertFalse(res["success"])
        self.assertIn("backoff delay would be 1.5s", res["output"])

    def test_remediate_policy_d1127(self):
        findings = [
            {"check_id": "disk", "name": "Disk Usage", "status": "crit", "val": "92%"},
            {"check_id": "mem", "name": "Memory (RAM)", "status": "warn", "val": "94%"},
        ]
        res = infra.remediate(findings=findings, dry_run=True)

        # Safe disk action auto-resolved
        self.assertEqual(len(res["actions_taken"]), 1)
        self.assertEqual(res["actions_taken"][0]["action"], "safe-disk-purge")
        self.assertEqual(res["actions_taken"][0]["policy"], "d1127_safe_pass")

        # Risky memory cap held for owner approval
        self.assertEqual(len(res["escalations"]), 1)
        self.assertEqual(res["escalations"][0]["action"], "keydb-memory-cap")
        self.assertEqual(res["escalations"][0]["policy"], "d1127_approval_required")
        self.assertIn("diff", res["escalations"][0])

    def test_fleet_topology_approach_b(self):
        topo = infra.fleet_topology()
        self.assertEqual(topo["layout"], "Approach B (Fleet Topology)")
        self.assertEqual(len(topo["nodes"]), 3)
        node_names = [n["name"] for n in topo["nodes"]]
        self.assertIn("db-01.example.com", node_names)
        self.assertIn("node-1.example.com", node_names)
        self.assertIn("worker-01.example.com", node_names)

    def test_cli_infra_status(self):
        code, data, err = run_cli("infra", "status")
        self.assertEqual(code, 0)
        self.assertEqual(data["layout"], "Approach B (Fleet Topology)")

        code, text, _ = run_cli_text("infra", "status")
        self.assertEqual(code, 0)
        self.assertIn("Layout: Approach B (Fleet Topology)", text)
        self.assertIn("node-1.example.com", text)

    def test_cli_infra_check(self):
        code, data, err = run_cli("infra", "check")
        self.assertEqual(code, 0)
        self.assertIn("checks", data)
        self.assertEqual(len(data["checks"]), 6)

        code, text, _ = run_cli_text("infra", "check")
        self.assertEqual(code, 0)
        self.assertIn("Infra 6 Checks:", text)

    def test_cli_infra_remediate(self):
        code, data, err = run_cli("infra", "remediate", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("actions_taken", data)
        self.assertIn("escalations", data)

        code, text, _ = run_cli_text("infra", "remediate", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("Infra Auto-Remediation (Policy d1127):", text)

    def test_cli_infra_runbook(self):
        code, data, err = run_cli("infra", "runbook", "safe-disk-purge", "--dry-run")
        self.assertEqual(code, 0)
        self.assertEqual(data["runbook"], "safe-disk-purge")
        self.assertTrue(data["safe"])

        code, text, _ = run_cli_text("infra", "runbook", "safe-disk-purge", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("Runbook: safe-disk-purge", text)
        self.assertIn("Safe (d1127): True", text)

    def test_cli_infra_log(self):
        # Empty log first
        code, data, _ = run_cli("infra", "log")
        self.assertEqual(code, 0)
        self.assertEqual(data, [])

        # Run one runbook to produce a log
        infra.execute_runbook("safe-disk-purge", dry_run=True)

        code, data, _ = run_cli("infra", "log")
        self.assertEqual(code, 0)
        self.assertEqual(len(data), 1)

        code, text, _ = run_cli_text("infra", "log")
        self.assertEqual(code, 0)
        self.assertIn("safe-disk-purge", text)


if __name__ == "__main__":
    unittest.main()
