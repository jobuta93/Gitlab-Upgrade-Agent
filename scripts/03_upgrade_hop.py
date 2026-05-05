#!/usr/bin/env python3
"""
Stage 4 — Execute One Version Hop.

Upgrades GitLab from FROM_VERSION to TO_VERSION via SSH.
Saves full command output as evidence for each sub-step.
Pauses and prompts for manual steps if any are present in the plan.

Supports both single-node (GITLAB_SSH_HOST) and multi-node
(GITLAB_APP_NODES) topologies via SSHRunnerPool.  In multi-node mode:
  • Package install, repo setup, reconfigure — run on ALL app nodes.
  • db:migrate, maintenance mode, version verify — PRIMARY node only.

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
from typing import List, Set

import typer
from dotenv import load_dotenv

load_dotenv()
sys.path.insert(0, str(Path(__file__).parent.parent))

from scripts.ssh_runner import SSHRunner, SSHRunnerPool, CommandResult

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
    print(f"Stage 4 - Upgrade Hop {hop_index}: {from_version} -> {to_version}")
    if manual_steps:
        print(f"  [!] {len(manual_steps)} manual step(s) required before this hop")
    print(f"{'='*60}")

    started_at = datetime.now(timezone.utc).isoformat()
    sub_steps = []
    overall_status = "success"

    # ── Pre-hop health check ───────────────────────────────────
    print(f"\n[pre-hop] Health check before upgrading to {to_version}...")
    pre_health = _run_health_check(ev_dir, tag="pre", hop_dir=hop_dir)
    sub_steps.append({"phase": "pre_health", **pre_health})

    with SSHRunnerPool.from_env() as pool:
        node_label = f"{len(pool.all_nodes)} node(s)" if pool.is_multi_node else "single node"
        print(f"  Connected to {node_label}. Primary: {pool.primary.host}")
        if pool.is_external_pg:
            print("  External PostgreSQL detected — gitlab-ctl pg-upgrade will be skipped.")

        # ── Manual steps (run_pipeline.py prompts before this hop if needed) ──
        if manual_steps:
            _save_manual_steps_evidence(hop_dir, manual_steps)

        # ── Enable maintenance mode (PRIMARY only) ─────────────
        print(f"\n[1] Enabling maintenance mode on {pool.primary.host}...")
        maint_result = _run_or_dry(pool.primary, dry_run,
            "gitlab-rails runner \"Gitlab::CurrentSettings.update!(maintenance_mode: true)\" 2>&1",
            timeout=60)
        _save_step(hop_dir, "01_maintenance_mode_on", maint_result)
        sub_steps.append({"phase": "maintenance_mode_on", **_result_summary(maint_result)})
        print(f"  {'[DRY RUN]' if dry_run else ''} Exit: {maint_result.exit_code}")

        # ── Ensure GitLab apt repository is configured (ALL nodes) ─
        print(f"\n[2a] Ensuring GitLab apt repository is configured on all nodes...")
        repo_results = _run_or_dry_on_all(pool, dry_run, _ENSURE_REPO_CMD, timeout=60)
        _save_multi_step(hop_dir, "02a_ensure_repo", repo_results)
        sub_steps.append({"phase": "ensure_repo", **_multi_result_summary(repo_results)})
        _print_node_exits(repo_results)

        # ── Refresh package lists (ALL nodes) ─────────────────
        print(f"\n[2b] Refreshing apt package lists on all nodes...")
        update_results = _run_or_dry_on_all(pool, dry_run, "apt-get update -qq 2>&1", timeout=120)
        _save_multi_step(hop_dir, "02b_apt_update", update_results)
        sub_steps.append({"phase": "apt_update", **_multi_result_summary(update_results)})
        _print_node_exits(update_results)

        # ── Version guard (PRIMARY) ────────────────────────────
        print(f"\n[2c] Checking currently installed version on {pool.primary.host}...")
        installed_version = _get_installed_version(pool.primary) if not dry_run else from_version
        print(f"  Installed: {installed_version}  ->  Target: {to_version}")

        cmp = _compare_versions(installed_version, to_version)
        if cmp == 0:
            print(f"  Already at {to_version}, skipping package install.")
            pkg_results = [_skip_result(f"gitlab-ce={to_version} already installed, skipping.", host=n.host)
                           for n in pool.all_nodes]
        elif cmp > 0:
            overall_status = "failed"
            msg = (f"Installed version {installed_version} is NEWER than target {to_version}. "
                   "Downgrading GitLab is not supported.")
            print(f"\nFAILED: {msg}")
            pkg_results = [_skip_result(msg, exit_code=1, host=n.host) for n in pool.all_nodes]
            _save_multi_step(hop_dir, "02_package_install", pkg_results, notes=msg)
            sub_steps.append({"phase": "package_install", **_multi_result_summary(pkg_results)})
            _save_hop_summary(hop_dir, started_at, overall_status, sub_steps,
                              from_version, to_version, hop_index)
            raise typer.Exit(code=1)
        else:
            # ── Stop services before install (ALL nodes) ───────────
            # Prevents the dpkg post-install reconfigure from timing out while
            # trying to restart live processes (e.g. Sidekiq, Puma).
            #
            # IMPORTANT: do NOT stop bundled PostgreSQL on Omnibus single-node installs.
            # The `gitlab-ce` dpkg scripts may run an automatic SQL backup during install
            # and it requires the DB to be reachable.
            print(f"\n[2d] Stopping GitLab services on all nodes (keep PostgreSQL up when bundled)...")
            stop_results = [
                _stop_services_for_upgrade(node, dry_run=dry_run, external_pg=pool.is_external_pg)
                for node in pool.all_nodes
            ]
            _save_multi_step(hop_dir, "02d_services_stop", stop_results)
            sub_steps.append({"phase": "services_stop", **_multi_result_summary(stop_results)})
            _print_node_exits(stop_results)

            # ── Package upgrade (ALL nodes) ────────────────────────
            print(f"\n[2e] Installing gitlab-ce={to_version} on all nodes...")
            install_cmd = f"DEBIAN_FRONTEND=noninteractive apt-get install -y gitlab-ce={to_version}-ce.0 2>&1"
            pkg_results = _run_or_dry_on_all(pool, dry_run, install_cmd, timeout=1800)

        _save_multi_step(hop_dir, "02_package_install", pkg_results,
                         notes=f"apt-get install gitlab-ce={to_version}")
        sub_steps.append({"phase": "package_install", **_multi_result_summary(pkg_results)})

        failed_installs = [r for r in pkg_results if not r.success and not dry_run]
        if failed_installs:
            overall_status = "failed"
            hosts = ", ".join(r.host for r in failed_installs)
            _save_hop_summary(hop_dir, started_at, overall_status, sub_steps,
                              from_version, to_version, hop_index)
            print(f"\nFAILED: Package installation failed on: {hosts}")
            print(f"Evidence: {hop_dir.resolve()}")
            raise typer.Exit(code=1)

        print(f"  Package installed successfully on all nodes" if not dry_run
              else "  [DRY RUN] Would install package on all nodes")

        # ── Reconfigure (ALL nodes) ────────────────────────────
        print(f"\n[3] Running gitlab-ctl reconfigure on all nodes...")
        reconf_results = []
        for node in pool.all_nodes:
            r = _run_or_dry(node, dry_run, "gitlab-ctl reconfigure 2>&1", timeout=600)
            if not dry_run and not r.success:
                # Stop services and retry once on this node before giving up.
                print(f"  Reconfigure failed on {node.host} (exit {r.exit_code}), retrying...")
                _run_or_dry(node, dry_run, "gitlab-ctl stop 2>&1", timeout=120)
                r = _run_or_dry(node, dry_run, "gitlab-ctl reconfigure 2>&1", timeout=600)
                print(f"  Retry exit on {node.host}: {r.exit_code}")
            reconf_results.append(r)

        _save_multi_step(hop_dir, "03_reconfigure", reconf_results)
        sub_steps.append({"phase": "reconfigure", **_multi_result_summary(reconf_results)})
        _print_node_exits(reconf_results)

        # ── DB migrations (PRIMARY only) ───────────────────────
        print(f"\n[4] Running database migrations on {pool.primary.host} (primary only)...")
        migrate_result = _run_or_dry(pool.primary, dry_run,
            "gitlab-rake db:migrate 2>&1",
            timeout=1800)
        _save_step(hop_dir, "04_db_migrate", migrate_result)
        sub_steps.append({"phase": "db_migrate", **_result_summary(migrate_result)})
        print(f"  Exit: {migrate_result.exit_code}")

        # ── PostgreSQL upgrade (PRIMARY, Omnibus-bundled only) ─
        # Skipped when GITLAB_PG_EXTERNAL=true (managed by DBA externally).
        if not pool.is_external_pg:
            pg_upgrade_cmd = _detect_pg_upgrade_cmd(pool.primary) if not dry_run else None
            if pg_upgrade_cmd:
                print(f"\n[4b] Running PostgreSQL upgrade on {pool.primary.host}...")
                pg_result = _run_or_dry(pool.primary, dry_run, pg_upgrade_cmd, timeout=900)
                _save_step(hop_dir, "04b_pg_upgrade", pg_result,
                           notes="Omnibus bundled PostgreSQL major-version upgrade")
                sub_steps.append({"phase": "pg_upgrade", **_result_summary(pg_result)})
                print(f"  Exit: {pg_result.exit_code}")

        # ── Verify installed version (PRIMARY) ────────────────
        print(f"\n[5] Verifying installed version on {pool.primary.host}...")
        ver_result = pool.primary.run("gitlab-rake gitlab:env:info 2>&1 | head -20")
        _save_step(hop_dir, "05_version_verify", ver_result,
                   notes="Verify GitLab version after package install")
        sub_steps.append({"phase": "version_verify", **_result_summary(ver_result)})

        # ── System check (PRIMARY) ─────────────────────────────
        print(f"\n[6] Running gitlab:check on {pool.primary.host}...")
        check_result = _run_or_dry(pool.primary, dry_run,
            "gitlab-rake gitlab:check SANITIZE=true 2>&1",
            timeout=300)
        _save_step(hop_dir, "06_gitlab_check", check_result)
        sub_steps.append({"phase": "gitlab_check", **_result_summary(check_result)})

        # ── Service status (ALL nodes) ─────────────────────────
        print(f"\n[6b] Verifying services are running (gitlab-ctl status) on all nodes...")
        status_results = _run_or_dry_on_all(pool, dry_run, "gitlab-ctl status 2>&1", timeout=120)
        _save_multi_step(hop_dir, "06b_ctl_status", status_results,
                         notes="Verify all GitLab services are running after reconfigure/migrations")
        sub_steps.append({"phase": "ctl_status", **_multi_result_summary(status_results)})
        _print_node_exits(status_results)

        # ── Service recovery (ALL nodes) ───────────────────────
        # If any services are down, try to start them and re-check status.
        if not dry_run:
            print(f"\n[6c] Recovering any down services (start + recheck)...")
            recovery_results: List[CommandResult] = []
            for r in status_results:
                down = _parse_down_services(r.stdout)
                if not down:
                    recovery_results.append(
                        CommandResult(
                            command="(no-op)",
                            stdout="All services were running; no recovery needed.",
                            stderr="",
                            exit_code=0,
                            duration_seconds=0.0,
                            host=r.host,
                        )
                    )
                    continue

                cmd = _service_recovery_loop_shell(max_passes=3)
                # Re-use a fresh SSHRunner for this host by finding it in the pool.
                node = next(n for n in pool.all_nodes if n.host == r.host)
                recovery_results.append(_run_or_dry(node, dry_run=False, command=cmd, timeout=600))

            _save_multi_step(
                hop_dir,
                "06c_service_recovery",
                recovery_results,
                notes="Attempted to start/restart any services reported as down, then re-checked status",
            )
            sub_steps.append({"phase": "service_recovery", **_multi_result_summary(recovery_results)})
            _print_node_exits(recovery_results)

        # ── Disable maintenance mode (PRIMARY only) ────────────
        print(f"\n[7] Disabling maintenance mode on {pool.primary.host}...")
        maint_off_result = _run_or_dry(pool.primary, dry_run,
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
        print(f"Hop {hop_index} completed: {from_version} -> {to_version}")
    else:
        print(f"Hop {hop_index} FAILED: {from_version} -> {to_version}")

    print(f"Evidence: {hop_dir.resolve()}")

    if overall_status == "failed":
        raise typer.Exit(code=1)


# ─────────────────────────────────────────────────────────────
# Single-node helpers
# ─────────────────────────────────────────────────────────────

def _get_installed_version(ssh: SSHRunner) -> str:
    """Return the currently installed gitlab-ce version, e.g. '17.5.0'."""
    result = ssh.run("dpkg-query -W -f='${Version}' gitlab-ce 2>/dev/null || echo 'unknown'")
    raw = result.stdout.strip()
    # Version string from dpkg is like "17.5.0-ce.0"; strip the "-ce.0" suffix.
    return raw.split("-")[0] if raw and raw != "unknown" else "0.0.0"


def _detect_pg_upgrade_cmd(ssh: SSHRunner) -> str | None:
    """Return the gitlab-ctl pg-upgrade command if a PG upgrade is pending, else None."""
    r = ssh.run("gitlab-ctl pg-upgrade --help 2>&1 | head -3")
    # pg-upgrade only exists in Omnibus; check whether upgrading is needed.
    check = ssh.run(
        "gitlab-ctl pg-upgrade-check 2>&1 || true"
    )
    if "already" in check.stdout.lower() or "up to date" in check.stdout.lower():
        return None
    # If pg-upgrade-check indicates an upgrade is needed, return the command.
    if check.exit_code == 0 and "upgrade" not in check.stdout.lower():
        return None
    return "gitlab-ctl pg-upgrade 2>&1"


def _compare_versions(v1: str, v2: str) -> int:
    """Return -1, 0, or 1 comparing two semver-style version strings."""
    from packaging.version import Version
    a, b = Version(v1), Version(v2)
    return 0 if a == b else (-1 if a < b else 1)


def _skip_result(message: str, exit_code: int = 0, host: str = "local") -> "CommandResult":
    return CommandResult(
        command="(skipped)", stdout=message, stderr="",
        exit_code=exit_code, duration_seconds=0.0, host=host,
    )


def _run_or_dry(ssh: SSHRunner, dry_run: bool, command: str, timeout: int = 300) -> CommandResult:
    if dry_run:
        return CommandResult(
            command=command, stdout=f"[DRY RUN] {command}", stderr="",
            exit_code=0, duration_seconds=0.0, host=ssh.host,
        )
    return ssh.run(command, timeout=timeout)


def _stop_services_for_upgrade(ssh: SSHRunner, *, dry_run: bool, external_pg: bool) -> CommandResult:
    """
    Stop services safely before package install.

    - For external PG: it's safe to stop everything on the app node (no local DB).
    - For bundled PG: avoid stopping PostgreSQL because dpkg preinstall may run a SQL backup.
      Stop only app-tier services; make sure PostgreSQL is running.
    """
    if external_pg:
        return _run_or_dry(ssh, dry_run, "gitlab-ctl stop 2>&1", timeout=120)

    cmd = (
        "gitlab-ctl stop puma 2>&1 || true; "
        "gitlab-ctl stop sidekiq 2>&1 || true; "
        "gitlab-ctl stop nginx 2>&1 || true; "
        "gitlab-ctl start postgresql 2>&1 || true; "
        "gitlab-ctl status postgresql 2>&1 || true"
    )
    return _run_or_dry(ssh, dry_run, cmd, timeout=180)


def _parse_down_services(status_output: str) -> Set[str]:
    """
    Parse `gitlab-ctl status` output and return service names that are down.

    Expected omnibus output lines include:
      down: postgresql: 686s, normally up; run: log: (pid 364) 3248s
    """
    down: Set[str] = set()
    for raw in (status_output or "").splitlines():
        line = raw.strip()
        if not line.startswith("down:"):
            continue
        # down: <service>: ...
        rest = line[len("down:"):].strip()
        svc = rest.split(":", 1)[0].strip()
        if svc:
            down.add(svc)
    return down


def _service_recovery_loop_shell(max_passes: int = 3) -> str:
    """
    Repeatedly run `gitlab-ctl status`, start/restart each down service one at a time,
    then status again until nothing is down or *max_passes* is reached.

    This matches the operational flow: detect from status, recover, re-detect.
    """
    mp = str(int(max_passes))
    inner = (
        "set +e\n"
        f"MAX={mp}\n"
        "pass=1\n"
        "while [ \"$pass\" -le \"$MAX\" ]; do\n"
        "  echo \"=== gitlab-ctl status (pass $pass/$MAX) ===\"\n"
        "  STAT_OUT=$(gitlab-ctl status 2>&1)\n"
        "  printf '%s\\n' \"$STAT_OUT\"\n"
        "  DOWN=$(printf '%s\\n' \"$STAT_OUT\" | sed -n 's/^down:[[:space:]]*\\([^:[:space:]]*\\):.*/\\1/p' | awk '!seen[$0]++')\n"
        "  if [ -z \"$DOWN\" ]; then\n"
        "    echo \"All services report as run/up (no 'down:' lines).\"\n"
        "    exit 0\n"
        "  fi\n"
        "  echo \"--- down services this pass ---\"\n"
        "  printf '%s\\n' \"$DOWN\"\n"
        "  while IFS= read -r svc; do\n"
        "    [ -z \"$svc\" ] && continue\n"
        "    echo \"=== recover: ${svc} ===\"\n"
        "    gitlab-ctl start \"$svc\" 2>&1\n"
        "    ec=$?\n"
        "    if [ \"$ec\" -ne 0 ]; then\n"
        "      echo \"start failed (${ec}), trying restart...\"\n"
        "      gitlab-ctl restart \"$svc\" 2>&1\n"
        "    fi\n"
        "  done <<EOF\n"
        "$DOWN\n"
        "EOF\n"
        "  pass=$((pass + 1))\n"
        "done\n"
        "echo \"=== final gitlab-ctl status (after $MAX passes) ===\"\n"
        "gitlab-ctl status 2>&1\n"
        "exit 12\n"
    )
    return "bash -lc " + sh_quote(inner)


def sh_quote(s: str) -> str:
    """POSIX single-quote escaping for embedding in bash -lc '...'."""
    return "'" + s.replace("'", "'\"'\"'") + "'"


# ─────────────────────────────────────────────────────────────
# Multi-node helpers
# ─────────────────────────────────────────────────────────────

def _run_or_dry_on_all(
    pool: SSHRunnerPool, dry_run: bool, command: str, timeout: int = 300
) -> List[CommandResult]:
    """Run *command* on all nodes in *pool*, respecting dry_run."""
    return [_run_or_dry(node, dry_run, command, timeout) for node in pool.all_nodes]


def _print_node_exits(results: List[CommandResult]) -> None:
    for r in results:
        status = "OK" if r.success else f"FAILED (exit {r.exit_code})"
        print(f"  {r.host}: {status}")


# ─────────────────────────────────────────────────────────────
# Evidence helpers
# ─────────────────────────────────────────────────────────────

def _save_step(hop_dir: Path, name: str, result: CommandResult, notes: str = "") -> None:
    data = {**result.to_dict(), "notes": notes}
    (hop_dir / f"{name}.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    (hop_dir / f"{name}.log").write_text(result.full_output(), encoding="utf-8")


def _save_multi_step(
    hop_dir: Path, name: str, results: List[CommandResult], notes: str = ""
) -> None:
    """Save results from multiple nodes for a single logical step."""
    combined = {
        "notes": notes,
        "overall_success": all(r.success for r in results),
        "nodes": [r.to_dict() for r in results],
    }
    (hop_dir / f"{name}.json").write_text(json.dumps(combined, indent=2), encoding="utf-8")
    log_parts = [f"=== Node: {r.host} ===\n{r.full_output()}" for r in results]
    (hop_dir / f"{name}.log").write_text("\n\n".join(log_parts), encoding="utf-8")


def _result_summary(result: CommandResult) -> dict:
    return {
        "exit_code": result.exit_code,
        "success": result.success,
        "duration_seconds": round(result.duration_seconds, 2),
        "timestamp": result.timestamp,
    }


def _multi_result_summary(results: List[CommandResult]) -> dict:
    all_success = all(r.success for r in results)
    return {
        "exit_code": 0 if all_success else 1,
        "success": all_success,
        "duration_seconds": round(max(r.duration_seconds for r in results), 2),
        "timestamp": results[0].timestamp if results else "",
        "nodes": [r.host for r in results],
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
