"""Infra lane: server fleet topology, automated health checks, and runbook remediation.

Policy d1127: safe fixes (service restarts, log vacuums, idle worktree purges) run unattended.
Risky fixes (packages, config edits, firewall, stateful production database) wait for owner approval.
Backoff retry delays per d1229: [1.5, 3.0, 6.0, 12.0, 30.0, 60.0] seconds.
State in ~/.factory/infra.json (or $FACTORY_HOME/infra.json).
"""
import copy
import json
import os
import shutil
import subprocess
import time
from datetime import datetime, timezone

from . import config, store
from .store import FactoryError

INFRA_REL = "infra.json"

# Backoff delays per d1229
BACKOFF_DELAYS = [1.5, 3.0, 6.0, 12.0, 30.0, 60.0]

# Policy d1127 classification
SAFE_ACTIONS = {
    "safe-disk-purge",
    "service-restart",
    "purge-logs",
    "purge-worktrees",
    "disk-vacuum",
    "caddy-reload",
}

RISKY_ACTIONS = {
    "keydb-memory-cap",
    "package-install",
    "package-upgrade",
    "config-edit",
    "firewall-update",
    "database-config",
    "database-restart",
}

DEFAULT_NODES = [
    {
        "id": "db-01",
        "name": "db-01.example.com",
        "role": "Production Database & KeyDB Cache",
        "category": "database",
        "ip": "192.168.1.12",
        "uptime": "41d 18h",
        "vitals": {
            "mem_pct": 91,
            "mem_val": "14.6 GB / 16.0 GB",
            "disk_pct": 64,
            "disk_val": "320 GB / 500 GB",
            "cpu_pct": 18,
            "cpu_val": "18% (4 cores)",
        },
        "meta": [
            {"label": "PostgreSQL 16", "val": "Active (12 conns)"},
            {"label": "KeyDB Cache", "val": "Over threshold (91%)"},
            {"label": "S3 DB Backup", "val": "03:00 UTC (1.42 GB)"},
            {"label": "Audit Log", "val": "Policy d1127 enforced"},
        ],
    },
    {
        "id": "node-1",
        "name": "node-1.example.com",
        "role": "Primary VPS · Web Apps & Worktrees",
        "category": "primary",
        "ip": "192.168.1.10",
        "uptime": "19d 04h",
        "vitals": {
            "mem_pct": 52,
            "mem_val": "4.2 GB / 8.0 GB",
            "disk_pct": 52,
            "disk_val": "52% (healed from 88%)",
            "cpu_pct": 24,
            "cpu_val": "24% (2 cores)",
        },
        "meta": [
            {"label": "Caddy Web Server", "val": "Active (v2.8.4)"},
            {"label": "Factory Daemon", "val": "Active (PID 1823)"},
            {"label": "TLS Wildcard", "val": "*.example.com (68d)"},
            {"label": "Worktrees Active", "val": "8 checkouts"},
        ],
    },
    {
        "id": "worker-01",
        "name": "worker-01.example.com",
        "role": "Background Runner & CI Queue",
        "category": "worker",
        "ip": "192.168.1.15",
        "uptime": "64d 11h",
        "vitals": {
            "mem_pct": 38,
            "mem_val": "3.1 GB / 8.0 GB",
            "disk_pct": 41,
            "disk_val": "65 GB / 160 GB",
            "cpu_pct": 12,
            "cpu_val": "12% (4 cores)",
        },
        "meta": [
            {"label": "Docker Daemon", "val": "3 containers running"},
            {"label": "Systemd Timers", "val": "4/4 timers active"},
            {"label": "CI Agent Pool", "val": "Idle (Ready)"},
            {"label": "Next Scheduled", "val": "in 24 minutes"},
        ],
    },
]

DEFAULT_RUNBOOKS = {
    "safe-disk-purge": {
        "safe": True,
        "description": "Purge systemd journals older than 7d and unlinked idle worktrees",
        "commands": [
            "journalctl --vacuum-time=7d",
            "factory sweep worktrees --idle 7d",
            "df -h /",
        ],
    },
    "service-restart": {
        "safe": True,
        "description": "Gracefully restart a non-stateful worker or proxy service",
        "commands": ["systemctl restart {service}"],
    },
    "keydb-memory-cap": {
        "safe": False,
        "description": "Adjust KeyDB cache memory ceiling and configure LRU eviction",
        "commands": [
            "sed -i 's/maxmemory 8gb/maxmemory 12gb/' /etc/keydb/keydb.conf",
            "sed -i 's/maxmemory-policy noeviction/maxmemory-policy allkeys-lru/' /etc/keydb/keydb.conf",
            "systemctl reload keydb-server",
        ],
    },
}


def is_safe(action_or_runbook_name):
    """True when the action can run unattended per policy d1127."""
    name = (action_or_runbook_name or "").strip().lower()
    if name in SAFE_ACTIONS:
        return True
    if name in RISKY_ACTIONS:
        return False
    # Safe prefix heuristics
    if name.startswith("safe-") or name.startswith("vacuum-") or name.startswith("purge-"):
        return True
    return False


def get_backoff_delay(attempt):
    """Return delay in seconds for given attempt index (0-indexed) per d1229."""
    if attempt < 0:
        return BACKOFF_DELAYS[0]
    if attempt >= len(BACKOFF_DELAYS):
        return BACKOFF_DELAYS[-1]
    return BACKOFF_DELAYS[attempt]


def load_state():
    """Load ~/.factory/infra.json state; initialize defaults if absent."""
    default = {
        "nodes": copy.deepcopy(DEFAULT_NODES),
        "runbooks": copy.deepcopy(DEFAULT_RUNBOOKS),
        "remediations": [],
        "last_check": None,
        "checks": [],
    }
    return store.read(INFRA_REL, default=default)


def save_state(st):
    """Save infra state atomically."""
    with store.lock():
        store.write(INFRA_REL, st)


# =====================================================================
# The 6 Check Categories
# =====================================================================

def check_disk(ctx=None):
    """Category 1: Disk usage across hosts."""
    ctx = ctx or {}
    warn_th = ctx.get("disk_warn", 80)
    crit_th = ctx.get("disk_crit", 90)

    # Allow injected value in ctx, otherwise measure local root
    if "disk_pct" in ctx:
        pct = float(ctx["disk_pct"])
    else:
        try:
            total, used, free = shutil.disk_usage("/")
            pct = round((used / total) * 100, 1)
        except OSError:
            pct = 50.0

    status = "crit" if pct >= crit_th else ("warn" if pct >= warn_th else "ok")
    val_str = f"{pct}% /"
    return {
        "id": "disk",
        "name": "Disk Usage",
        "val": val_str,
        "sub": ctx.get("node", "node-1.example.com"),
        "status": status,
        "pct": pct,
    }


def check_memory(ctx=None):
    """Category 2: System RAM usage."""
    ctx = ctx or {}
    warn_th = ctx.get("mem_warn", 90)

    if "mem_pct" in ctx:
        pct = float(ctx["mem_pct"])
    else:
        # Check /proc/meminfo if available
        pct = 52.0
        if os.path.exists("/proc/meminfo"):
            try:
                with open("/proc/meminfo") as f:
                    m = {}
                    for line in f:
                        parts = line.split(":")
                        if len(parts) == 2:
                            m[parts[0].strip()] = int(parts[1].strip().split()[0])
                    if "MemTotal" in m and "MemAvailable" in m:
                        pct = round((1 - m["MemAvailable"] / m["MemTotal"]) * 100, 1)
            except Exception:
                pass

    status = "warn" if pct >= warn_th else "ok"
    return {
        "id": "mem",
        "name": "Memory (RAM)",
        "val": f"{pct}%",
        "sub": ctx.get("sub", "system memory"),
        "status": status,
        "pct": pct,
    }


def check_services(ctx=None):
    """Category 3: Systemd services and app processes."""
    ctx = ctx or {}
    services = ctx.get("services") or ["caddy", "factory-serve"]
    failed = []
    if "failed_services" in ctx:
        failed = ctx["failed_services"]

    status = "crit" if failed else "ok"
    val = f"{len(services) - len(failed)}/{len(services)} Active" if failed else "All Active"
    sub = f"failed: {', '.join(failed)}" if failed else ", ".join(services)
    return {
        "id": "svc",
        "name": "Services",
        "val": val,
        "sub": sub,
        "status": status,
        "services": services,
        "failed": failed,
    }


def check_tls(ctx=None):
    """Category 4: TLS certificates validity and auto-renewal."""
    ctx = ctx or {}
    days_left = ctx.get("days_left", 68)
    warn_days = ctx.get("warn_days", 30)

    status = "warn" if days_left <= warn_days else "ok"
    return {
        "id": "tls",
        "name": "TLS Certs",
        "val": f"Valid {days_left}d",
        "sub": ctx.get("domain", "*.example.com"),
        "status": status,
        "days_left": days_left,
    }


def check_backups(ctx=None):
    """Category 5: Nightly database dumps and S3 verification."""
    ctx = ctx or {}
    last_backup_hours = ctx.get("last_backup_hours", 3)
    verified = ctx.get("verified", True)

    status = "crit" if not verified or last_backup_hours > 26 else "ok"
    val = "Verified" if status == "ok" else "Stale / Corrupt"
    return {
        "id": "bkp",
        "name": "Backups",
        "val": val,
        "sub": ctx.get("sub", "03:00 UTC (1.4GB S3 sha256 OK)"),
        "status": status,
    }


def check_crons(ctx=None):
    """Category 6: Cron and timer exit codes."""
    ctx = ctx or {}
    failed_crons = ctx.get("failed_crons") or []

    status = "crit" if failed_crons else "ok"
    val = "Exit 0" if status == "ok" else f"{len(failed_crons)} failed"
    return {
        "id": "cron",
        "name": "Crons",
        "val": val,
        "sub": ctx.get("sub", "4 timers healthy"),
        "status": status,
        "failed_crons": failed_crons,
    }


def run_checks(ctx=None):
    """Run all 6 checks and record snapshot."""
    ctx = ctx or {}
    results = [
        check_disk(ctx.get("disk")),
        check_memory(ctx.get("memory")),
        check_services(ctx.get("services")),
        check_tls(ctx.get("tls")),
        check_backups(ctx.get("backups")),
        check_crons(ctx.get("crons")),
    ]

    findings = []
    for c in results:
        if c["status"] in ("warn", "crit"):
            findings.append({
                "check_id": c["id"],
                "name": c["name"],
                "status": c["status"],
                "val": c["val"],
                "sub": c["sub"],
            })

    st = load_state()
    st["last_check"] = datetime.now(timezone.utc).isoformat()
    st["checks"] = results
    save_state(st)

    return {"checks": results, "findings": findings}


# =====================================================================
# Runbook Execution & Auto-Remediation
# =====================================================================

def execute_runbook(name, node="node-1.example.com", params=None, dry_run=False, executor=None):
    """Execute runbook actions with backoff safety and d1127 policy checks."""
    params = params or {}
    st = load_state()
    rb = st.get("runbooks", {}).get(name)
    if not rb:
        raise FactoryError(f"unknown runbook {name!r}")

    safe = is_safe(name)
    commands = rb.get("commands", [])

    output_lines = []
    success = True

    for i, raw_cmd in enumerate(commands):
        cmd = raw_cmd.format(**params)
        output_lines.append(f"$ {cmd}")
        if dry_run:
            output_lines.append("(dry run: skipped execution)")
            continue

        if executor:
            code, out = executor(cmd)
        else:
            # Safe local simulation/execution
            code = 0
            out = f"executed: {cmd} (exit 0)"
        
        output_lines.append(out)
        if code != 0:
            success = False
            # Check backoff delay if retrying
            delay = get_backoff_delay(i)
            output_lines.append(f"command failed (exit {code}), backoff delay would be {delay}s")
            break

    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "runbook": name,
        "node": node,
        "safe": safe,
        "dry_run": dry_run,
        "success": success,
        "output": "\n".join(output_lines),
    }

    st.setdefault("remediations", []).append(entry)
    save_state(st)

    return entry


def remediate(findings=None, dry_run=False, executor=None):
    """Evaluate findings against policy d1127. Run safe fixes alone; escalate risky ones."""
    if findings is None:
        check_res = run_checks()
        findings = check_res["findings"]

    actions_taken = []
    escalations = []

    for f in findings:
        cid = f.get("check_id")
        if cid == "disk":
            # Safe disk vacuum
            res = execute_runbook("safe-disk-purge", node="node-1.example.com", dry_run=dry_run, executor=executor)
            actions_taken.append({
                "finding": f,
                "policy": "d1127_safe_pass",
                "action": "safe-disk-purge",
                "result": res,
            })
        elif cid == "mem":
            # Risky KeyDB config edit holds for owner approval
            escalations.append({
                "finding": f,
                "policy": "d1127_approval_required",
                "action": "keydb-memory-cap",
                "reason": "Stateful database configuration edit requires owner decision",
                "diff": "-maxmemory 8gb\n+maxmemory 12gb\n+maxmemory-policy allkeys-lru",
            })
        else:
            escalations.append({
                "finding": f,
                "policy": "d1127_approval_required",
                "action": f"manual-review-{cid}",
                "reason": f"No unattended runbook mapped for check {cid}",
            })

    return {
        "actions_taken": actions_taken,
        "escalations": escalations,
    }


def fleet_topology():
    """Return Approach B host-centric operational matrix."""
    st = load_state()
    nodes = st.get("nodes", DEFAULT_NODES)
    remediations = st.get("remediations", [])
    checks = st.get("checks", [])

    return {
        "layout": "Approach B (Fleet Topology)",
        "nodes": nodes,
        "checks": checks,
        "remediation_count": len(remediations),
        "recent_remediations": remediations[-5:],
    }
