#!/usr/bin/env python3
"""
Stage 1 — Pre-flight Checks.

Runs a series of checks on the GitLab server via SSH before any upgrade begins.
Every check result is saved as evidence. Exits non-zero if any CRITICAL check fails.

Jenkins usage:
    python scripts/01_preflight.py --evidence-dir evidence/RUN_ID
"""
from __future__ import annotations

import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import typer
from dotenv import load_dotenv

load_dotenv()
sys.path.insert(0, str(Path(__file__).parent.parent))

from scripts.ssh_runner import SSHRunner

app = typer.Typer(add_completion=False)
logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────
# Check definitions
# ─────────────────────────────────────────────────────────────

CHECKS = [
    {
        "id": "disk_space",
        "name": "Disk Space — /var/opt/gitlab",
        "command": "df -BG /var/opt/gitlab | awk 'NR==2{print $4}' | tr -d 'G'",
        "critical": True,
        "description": "Must have at least 10 GB free before upgrade",
    },
    {
        "id": "disk_space_tmp",
        "name": "Disk Space — /tmp",
        "command": "df -BG /tmp | awk 'NR==2{print $4}' | tr -d 'G'",
        "critical": False,
        "description": "Recommended at least 2 GB free in /tmp",
    },
    {
        "id": "gitlab_service",
        "name": "GitLab Services Running",
        "command": "gitlab-ctl status 2>&1 | grep -c 'run:' || echo 0",
        "critical": True,
        "description": "All core GitLab services should be running",
    },
    {
        "id": "db_migrations",
        "name": "Pending DB Migrations",
        "command": "gitlab-rake db:migrate:status 2>&1 | grep -c ' down ' || echo 0",
        "critical": True,
        "description": "No pending database migrations before upgrade",
    },
    {
        "id": "bg_migrations",
        "name": "Background Migrations",
        "command": "gitlab-rails runner \"puts Gitlab::BackgroundMigration.remaining\" 2>&1 || echo 'check failed'",
        "critical": True,
        "description": "All background migrations must be complete before major version upgrade",
    },
    {
        "id": "backup_age",
        "name": "Last Backup Age",
        "command": "find /var/opt/gitlab/backups -name '*.tar' -mtime -1 | wc -l",
        "critical": True,
        "description": "A backup taken within the last 24 hours must exist",
    },
    {
        "id": "active_pipelines",
        "name": "Active CI/CD Pipelines",
        "command": "gitlab-rails runner \"puts Ci::Build.running.count\" 2>&1 || echo 'unknown'",
        "critical": False,
        "description": "High pipeline count may indicate a bad time to upgrade",
    },
    {
        "id": "memory",
        "name": "Available Memory",
        "command": "free -m | awk 'NR==2{printf \"%d\", $7}'",
        "critical": False,
        "description": "Recommended at least 2 GB free RAM",
    },
    {
        "id": "gitlab_check",
        "name": "GitLab System Check",
        "command": "gitlab-rake gitlab:check SANITIZE=true 2>&1 | tail -20",
        "critical": False,
        "description": "GitLab built-in health check",
    },
]


@app.command()
def main(
    evidence_dir: str = typer.Option(..., "--evidence-dir", "-e", help="Evidence directory for this run"),
    log_level: str = typer.Option("INFO", "--log-level"),
) -> None:
    logging.basicConfig(level=getattr(logging, log_level.upper(), logging.INFO),
                        format="%(asctime)s [%(levelname)s] %(message)s")

    ev_dir = Path(evidence_dir)
    ev_dir.mkdir(parents=True, exist_ok=True)

    results = []
    failed_critical = []
    warnings = []

    print(f"\n{'='*60}")
    print("Stage 1 — Pre-flight Checks")
    print(f"{'='*60}")

    with SSHRunner.from_env() as ssh:
        for check in CHECKS:
            print(f"\n  [{check['id']}] {check['name']}")
            result = ssh.run(check["command"])

            value = result.stdout.strip()
            passed, status_msg = _evaluate_check(check["id"], value, result.exit_code)

            status = "success" if passed else ("failed" if check["critical"] else "warning")
            icon = "PASS" if passed else ("FAIL" if check["critical"] else "WARN")

            print(f"  {icon}: {status_msg}")

            entry = {
                **check,
                "raw_output": value,
                "exit_code": result.exit_code,
                "stderr": result.stderr.strip(),
                "passed": passed,
                "status": status,
                "status_message": status_msg,
                "duration_seconds": round(result.duration_seconds, 2),
                "checked_at": result.timestamp,
            }
            results.append(entry)

            if not passed and check["critical"]:
                failed_critical.append(check["name"])
            elif not passed:
                warnings.append(check["name"])

    # ── Save evidence ─────────────────────────────────────────
    overall = "success" if not failed_critical else "failed"
    summary = {
        "overall_status": overall,
        "total_checks": len(CHECKS),
        "passed": sum(1 for r in results if r["passed"]),
        "failed_critical": failed_critical,
        "warnings": warnings,
        "host": os.getenv("GITLAB_HOST", ""),
        "executed_at": datetime.now(timezone.utc).isoformat(),
        "checks": results,
    }

    out_path = ev_dir / "03_preflight_checks.json"
    out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    # Human-readable log
    log_lines = [f"Pre-flight Check Report — {summary['executed_at']}",
                 f"Host: {summary['host']}", ""]
    for r in results:
        icon = "PASS" if r["passed"] else ("FAIL" if r["critical"] else "WARN")
        log_lines.append(f"[{icon}] {r['name']}: {r['status_message']}")

    if failed_critical:
        log_lines += ["", "CRITICAL FAILURES — upgrade BLOCKED:", *[f"  - {f}" for f in failed_critical]]
    if warnings:
        log_lines += ["", "Warnings (non-blocking):", *[f"  - {w}" for w in warnings]]

    log_path = ev_dir / "03_preflight_checks.log"
    log_path.write_text("\n".join(log_lines), encoding="utf-8")

    print(f"\n{'='*60}")
    print(f"Pre-flight: {summary['passed']}/{len(CHECKS)} passed")
    if failed_critical:
        print(f"BLOCKED: {len(failed_critical)} critical check(s) failed")
        for f in failed_critical:
            print(f"  - {f}")
        print(f"\nEvidence saved to: {out_path.resolve()}")
        raise typer.Exit(code=1)

    print("All critical checks passed — upgrade may proceed.")
    print(f"Evidence saved to: {out_path.resolve()}")


def _evaluate_check(check_id: str, value: str, exit_code: int) -> tuple[bool, str]:
    """Return (passed, human-readable status message) for each check."""
    try:
        if check_id == "disk_space":
            gb = int(value)
            return gb >= 10, f"{gb} GB free (need ≥10 GB)"
        elif check_id == "disk_space_tmp":
            gb = int(value)
            return gb >= 2, f"{gb} GB free in /tmp (need ≥2 GB)"
        elif check_id == "gitlab_service":
            count = int(value)
            return count >= 5, f"{count} services running (expect ≥5)"
        elif check_id == "db_migrations":
            count = int(value)
            return count == 0, f"{count} pending migration(s) (need 0)"
        elif check_id == "bg_migrations":
            if "check failed" in value.lower():
                return False, "Could not check background migrations"
            count = int(value) if value.isdigit() else -1
            return count == 0, f"{count} background migration(s) remaining (need 0)"
        elif check_id == "backup_age":
            count = int(value)
            return count >= 1, f"{count} backup(s) in last 24h (need ≥1)"
        elif check_id == "active_pipelines":
            count = int(value) if value.isdigit() else 0
            return count < 50, f"{count} active pipelines"
        elif check_id == "memory":
            mb = int(value)
            return mb >= 2048, f"{mb} MB available RAM (recommend ≥2048 MB)"
        elif check_id == "gitlab_check":
            return exit_code == 0, "System check passed" if exit_code == 0 else "System check has warnings"
    except (ValueError, TypeError):
        pass

    return exit_code == 0, f"Exit code: {exit_code} | {value[:80]}"


if __name__ == "__main__":
    app()
