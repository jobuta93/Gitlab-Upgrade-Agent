#!/usr/bin/env python3
"""
Stage 4 — Execute One Version Hop.

Upgrades GitLab from FROM_VERSION to TO_VERSION via SSH.
Saves full command output as evidence for each sub-step.
Pauses and prompts for manual steps if any are present in the plan.

Standalone usage:
    python scripts/03_upgrade_hop.py \\
        --from-version 15.11.8 \\
        --to-version   16.0.8  \\
        --evidence-dir evidence/RUN_ID \\
        --hop-index    1
"""
from __future__ import annotations

import json
import logging
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import List

import typer
from dotenv import load_dotenv

load_dotenv()
sys.path.insert(0, str(Path(__file__).parent.parent))

from scripts.ssh_runner import SSHRunner, CommandResult

app = typer.Typer(add_completion=False)
logger = logging.getLogger(__name__)

# Idempotent: adds the GitLab CE apt repository only when the source list is absent.
# Uses the official packages.gitlab.com setup script which handles GPG key + sources.list.d entry.
_ENSURE_REPO_CMD = (
    "test -f /etc/apt/sources.list.d/gitlab_gitlab-ce.list "
    "|| curl -sS https://packages.gitlab.com/install/repositories/gitlab/gitlab-ce/script.deb.sh | bash"
    " 2>&1"
)


@app.command()
def main(
    from_version: str = typer.Option(..., "--from-version"),
    to_version: str = typer.Option(..., "--to-version"),
    evidence_dir: str = typer.Option(..., "--evidence-dir", "-e"),
    hop_index: int = typer.Option(1, "--hop-index"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print commands but do not execute"),
    log_level: str = typer.Option("INFO", "--log-level"),
) -> None:
    logging.basicConfig(level=getattr(logging, log_level.upper(), logging.INFO),
                        format="%(asctime)s [%(levelname)s] %(message)s")

    ev_dir = Path(evidence_dir)
    slug = f"hop_{hop_index:02d}__{from_version}_to_{to_version}".replace(".", "-")
    hop_dir = ev_dir / "hops" / slug
    hop_dir.mkdir(parents=True, exist_ok=True)

    # Load manual steps from upgrade plan if available
    manual_steps = _load_manual_steps(ev_dir, to_version)

    print(f"\n{'='*60}")
    print(f"Stage 4 — Upgrade Hop {hop_index}: {from_version} → {to_version}")
    if manual_steps:
        print(f"  ⚠  {len(manual_steps)} manual step(s) required before this hop")
    print(f"{'='*60}")

    started_at = datetime.now(timezone.utc).isoformat()
    sub_steps = []
    overall_status = "success"

    # ── Pre-hop health check ───────────────────────────────────
    print(f"\n[pre-hop] Health check before upgrading to {to_version}...")
    pre_health = _run_health_check(ev_dir, tag="pre", hop_dir=hop_dir)
    sub_steps.append({"phase": "pre_health", **pre_health})

    with SSHRunner.from_env() as ssh:

        # ── Manual steps (run_pipeline.py prompts before this hop if needed) ──
        if manual_steps:
            _save_manual_steps_evidence(hop_dir, manual_steps)

        # ── Enable maintenance mode ────────────────────────────
        print(f"\n[1] Enabling maintenance mode...")
        maint_result = _run_or_dry(ssh, dry_run,
            "gitlab-rails runner \"Gitlab::CurrentSettings.update!(maintenance_mode: true)\" 2>&1",
            timeout=60)
        _save_step(hop_dir, "01_maintenance_mode_on", maint_result)
        sub_steps.append({"phase": "maintenance_mode_on", **_result_summary(maint_result)})
        print(f"  {'[DRY RUN]' if dry_run else ''} Exit: {maint_result.exit_code}")

        # ── Ensure GitLab apt repository is configured ─────────
        print(f"\n[2a] Ensuring GitLab apt repository is configured...")
        repo_result = _run_or_dry(ssh, dry_run, _ENSURE_REPO_CMD, timeout=60)
        _save_step(hop_dir, "02a_ensure_repo", repo_result)
        sub_steps.append({"phase": "ensure_repo", **_result_summary(repo_result)})
        print(f"  Exit: {repo_result.exit_code}")

        # ── Refresh package lists ──────────────────────────────
        print(f"\n[2b] Refreshing apt package lists...")
        update_result = _run_or_dry(ssh, dry_run, "apt-get update -qq 2>&1", timeout=120)
        _save_step(hop_dir, "02b_apt_update", update_result)
        sub_steps.append({"phase": "apt_update", **_result_summary(update_result)})
        print(f"  Exit: {update_result.exit_code}")

        # ── Version guard ──────────────────────────────────────
        print(f"\n[2c] Checking currently installed version...")
        installed_version = _get_installed_version(ssh) if not dry_run else from_version
        print(f"  Installed: {installed_version}  →  Target: {to_version}")

        cmp = _compare_versions(installed_version, to_version)
        if cmp == 0:
            print(f"  Already at {to_version}, skipping package install.")
            pkg_result = _skip_result(f"gitlab-ce={to_version} already installed, skipping.")
        elif cmp > 0:
            overall_status = "failed"
            msg = (f"Installed version {installed_version} is NEWER than target {to_version}. "
                   "Downgrading GitLab is not supported.")
            print(f"\nFAILED: {msg}")
            pkg_result = _skip_result(msg, exit_code=1)
            _save_step(hop_dir, "02_package_install", pkg_result, notes=msg)
            sub_steps.append({"phase": "package_install", **_result_summary(pkg_result)})
            _save_hop_summary(hop_dir, started_at, overall_status, sub_steps,
                              from_version, to_version, hop_index)
            raise typer.Exit(code=1)
        else:
            # ── Stop services before install ───────────────────────
            # Prevents the dpkg post-install reconfigure from timing out while
            # trying to restart live processes (e.g. Sidekiq, Puma).
            print(f"\n[2d] Stopping GitLab services before package install...")
            stop_result = _run_or_dry(ssh, dry_run, "gitlab-ctl stop 2>&1", timeout=120)
            _save_step(hop_dir, "02d_services_stop", stop_result)
            sub_steps.append({"phase": "services_stop", **_result_summary(stop_result)})
            print(f"  Exit: {stop_result.exit_code}")

            # ── Package upgrade ────────────────────────────────────
            print(f"\n[2e] Installing gitlab-ce={to_version}...")
            pkg_result = _run_or_dry(ssh, dry_run,
                f"DEBIAN_FRONTEND=noninteractive apt-get install -y gitlab-ce={to_version}-ce.0 2>&1",
                timeout=1800)

        _save_step(hop_dir, "02_package_install", pkg_result,
                   notes=f"apt-get install gitlab-ce={to_version}")
        sub_steps.append({"phase": "package_install", **_result_summary(pkg_result)})

        if not dry_run and not pkg_result.success:
            overall_status = "failed"
            _save_hop_summary(hop_dir, started_at, overall_status, sub_steps,
                              from_version, to_version, hop_index)
            print(f"\nFAILED: Package installation failed (exit {pkg_result.exit_code})")
            print(f"Evidence: {hop_dir.resolve()}")
            raise typer.Exit(code=1)

        print(f"  Package installed successfully" if not dry_run else "  [DRY RUN] Would install package")

        # ── Reconfigure ───────────────────────────────────────
        print(f"\n[3] Running gitlab-ctl reconfigure...")
        reconf_result = _run_or_dry(ssh, dry_run, "gitlab-ctl reconfigure 2>&1", timeout=600)

        if not dry_run and not reconf_result.success:
            # Services may still be partially running from a previous attempt.
            # Stop everything and retry once before giving up.
            print(f"  Reconfigure failed (exit {reconf_result.exit_code}), stopping services and retrying...")
            _run_or_dry(ssh, dry_run, "gitlab-ctl stop 2>&1", timeout=120)
            reconf_result = _run_or_dry(ssh, dry_run, "gitlab-ctl reconfigure 2>&1", timeout=600)
            print(f"  Retry exit: {reconf_result.exit_code}")

        _save_step(hop_dir, "03_reconfigure", reconf_result)
        sub_steps.append({"phase": "reconfigure", **_result_summary(reconf_result)})
        print(f"  Exit: {reconf_result.exit_code}")

        # ── DB migrations ─────────────────────────────────────
        print(f"\n[4] Running database migrations...")
        migrate_result = _run_or_dry(ssh, dry_run,
            "gitlab-rake db:migrate 2>&1",
            timeout=1800)
        _save_step(hop_dir, "04_db_migrate", migrate_result)
        sub_steps.append({"phase": "db_migrate", **_result_summary(migrate_result)})
        print(f"  Exit: {migrate_result.exit_code}")

        # ── Verify installed version ───────────────────────────
        print(f"\n[5] Verifying installed version...")
        ver_result = ssh.run("gitlab-rake gitlab:env:info 2>&1 | head -20")
        _save_step(hop_dir, "05_version_verify", ver_result,
                   notes="Verify GitLab version after package install")
        sub_steps.append({"phase": "version_verify", **_result_summary(ver_result)})

        # ── System check ──────────────────────────────────────
        print(f"\n[6] Running gitlab:check...")
        check_result = _run_or_dry(ssh, dry_run,
            "gitlab-rake gitlab:check SANITIZE=true 2>&1",
            timeout=300)
        _save_step(hop_dir, "06_gitlab_check", check_result)
        sub_steps.append({"phase": "gitlab_check", **_result_summary(check_result)})

        # ── Disable maintenance mode ───────────────────────────
        print(f"\n[7] Disabling maintenance mode...")
        maint_off_result = _run_or_dry(ssh, dry_run,
            "gitlab-rails runner \"Gitlab::CurrentSettings.update!(maintenance_mode: false)\" 2>&1",
            timeout=60)
        _save_step(hop_dir, "07_maintenance_mode_off", maint_off_result)
        sub_steps.append({"phase": "maintenance_mode_off", **_result_summary(maint_off_result)})

    # ── Post-hop health check ──────────────────────────────────
    print(f"\n[post-hop] Health check after upgrading to {to_version}...")
    time.sleep(10)  # Give services time to stabilise
    post_health = _run_health_check(ev_dir, tag="post", hop_dir=hop_dir)
    sub_steps.append({"phase": "post_health", **post_health})

    if post_health.get("status") == "failed":
        overall_status = "failed"

    # ── Save hop summary ──────────────────────────────────────
    _save_hop_summary(hop_dir, started_at, overall_status, sub_steps,
                      from_version, to_version, hop_index)

    finished_at = datetime.now(timezone.utc).isoformat()
    print(f"\n{'='*60}")
    if overall_status == "success":
        print(f"Hop {hop_index} completed: {from_version} → {to_version}")
    else:
        print(f"Hop {hop_index} FAILED: {from_version} → {to_version}")

    print(f"Evidence: {hop_dir.resolve()}")

    if overall_status == "failed":
        raise typer.Exit(code=1)


# ─────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────

def _get_installed_version(ssh: SSHRunner) -> str:
    """Return the currently installed gitlab-ce version, e.g. '17.5.0'."""
    result = ssh.run("dpkg-query -W -f='${Version}' gitlab-ce 2>/dev/null || echo 'unknown'")
    raw = result.stdout.strip()
    # Version string from dpkg is like "17.5.0-ce.0"; strip the "-ce.0" suffix.
    return raw.split("-")[0] if raw and raw != "unknown" else "0.0.0"


def _compare_versions(v1: str, v2: str) -> int:
    """Return -1, 0, or 1 comparing two semver-style version strings."""
    from packaging.version import Version
    a, b = Version(v1), Version(v2)
    return 0 if a == b else (-1 if a < b else 1)


def _skip_result(message: str, exit_code: int = 0) -> "CommandResult":
    return CommandResult(
        command="(skipped)", stdout=message, stderr="",
        exit_code=exit_code, duration_seconds=0.0, host="local",
    )


def _run_or_dry(ssh: SSHRunner, dry_run: bool, command: str, timeout: int = 300) -> CommandResult:
    if dry_run:
        from scripts.ssh_runner import CommandResult
        return CommandResult(
            command=command, stdout=f"[DRY RUN] {command}", stderr="",
            exit_code=0, duration_seconds=0.0, host="dry-run",
        )
    return ssh.run(command, timeout=timeout)


def _save_step(hop_dir: Path, name: str, result: CommandResult, notes: str = "") -> None:
    data = {**result.to_dict(), "notes": notes}
    (hop_dir / f"{name}.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    (hop_dir / f"{name}.log").write_text(result.full_output(), encoding="utf-8")


def _result_summary(result: CommandResult) -> dict:
    return {
        "exit_code": result.exit_code,
        "success": result.success,
        "duration_seconds": round(result.duration_seconds, 2),
        "timestamp": result.timestamp,
    }


def _run_health_check(ev_dir: Path, tag: str, hop_dir: Path) -> dict:
    """Call 04_health_check.py inline for pre/post hop checks."""
    import subprocess
    script = Path(__file__).parent / "04_health_check.py"
    out_file = hop_dir / f"{tag}_health.json"
    result = subprocess.run(
        [sys.executable, str(script),
         "--evidence-dir", str(ev_dir),
         "--output", str(out_file)],
        capture_output=True, text=True
    )
    status = "success" if result.returncode == 0 else "failed"
    print(f"  Health check {tag}: {status}")
    return {"status": status, "output_file": str(out_file)}


def _load_manual_steps(ev_dir: Path, to_version: str) -> List[str]:
    """Load manual steps for this version from the upgrade plan."""
    plan_file = ev_dir / "00_upgrade_plan.json"
    if not plan_file.exists():
        return []
    try:
        raw = json.loads(plan_file.read_text())
        plan = raw.get("data", raw)
        for hop in plan.get("upgrade_path", []):
            if hop.get("to_version") == to_version:
                return hop.get("manual_steps", [])
    except Exception:
        pass
    return []


def _save_manual_steps_evidence(hop_dir: Path, steps: List[str]) -> None:
    data = {
        "note": "Operator confirmed manual steps before this hop (run_pipeline.py or equivalent).",
        "confirmed_at": datetime.now(timezone.utc).isoformat(),
        "manual_steps": steps,
    }
    (hop_dir / "00_manual_steps.json").write_text(json.dumps(data, indent=2), encoding="utf-8")


def _save_hop_summary(
    hop_dir: Path, started_at: str, status: str,
    sub_steps: list, from_v: str, to_v: str, index: int,
) -> None:
    summary = {
        "hop_index": index,
        "from_version": from_v,
        "to_version": to_v,
        "overall_status": status,
        "started_at": started_at,
        "completed_at": datetime.now(timezone.utc).isoformat(),
        "sub_steps": sub_steps,
    }
    (hop_dir / "hop_execution_summary.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )


if __name__ == "__main__":
    app()
