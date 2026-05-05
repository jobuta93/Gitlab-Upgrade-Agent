#!/usr/bin/env python3
"""
Run the full GitLab upgrade sequence locally: AI plan → preflight → approval →
backup → hop-by-hop upgrade → smoke tests → final health check and HTML report.

Requires the same environment variables as the individual scripts under scripts/
(GITLAB_HOST, GITLAB_TOKEN, GITLAB_SSH_USER, GITLAB_SSH_KEY_PATH, etc.).

Examples:
    python run_pipeline.py --target 17.10.1
    python run_pipeline.py --dry-run --yes
    python run_pipeline.py --skip-plan --evidence-dir evidence/20260428_153000__16-11-3_to_17-10-1

If upgrade_plan.json + evidence_dir.txt already exist from a prior run_agent and the target
version is unchanged (--target match, or no --target when plan matches latest stable),
run_pipeline skips calling run_agent.py unless you pass --force-plan.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import typer
from dotenv import load_dotenv

load_dotenv()

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

app = typer.Typer(add_completion=False)

# Static table of GitLab versions that require a PostgreSQL major-version upgrade on Omnibus.
# Keys are the *to_version* of the hop (prefix-matched on major.minor).
# Used as a fallback when the AI agent did not populate `postgresql_upgrade` on the hop.
_PG_UPGRADE_NOTICES: dict[str, str] = {
    "14.0": (
        "PostgreSQL bundled upgrade: PG 11 → 12.\n"
        "  After `gitlab-ctl reconfigure` completes, run:\n"
        "    gitlab-ctl pg-upgrade -V 12\n"
        "  Then restart all services: gitlab-ctl restart"
    ),
    "15.0": (
        "PostgreSQL bundled upgrade: PG 12 → 13.\n"
        "  After `gitlab-ctl reconfigure` completes, run:\n"
        "    gitlab-ctl pg-upgrade -V 13\n"
        "  Then restart all services: gitlab-ctl restart"
    ),
    "16.1": (
        "PostgreSQL bundled upgrade: PG 13 → 14.\n"
        "  After `gitlab-ctl reconfigure` completes, run:\n"
        "    gitlab-ctl pg-upgrade -V 14\n"
        "  Then restart all services: gitlab-ctl restart"
    ),
}


_IS_EXTERNAL_PG: bool = os.environ.get("GITLAB_PG_EXTERNAL", "false").strip().lower() in (
    "true", "1", "yes"
)

_EXTERNAL_PG_SUFFIX = (
    "\n\n  NOTE: External PostgreSQL detected (GITLAB_PG_EXTERNAL=true).\n"
    "  The `gitlab-ctl pg-upgrade` command does NOT apply here.\n"
    "  The DBA must upgrade the PostgreSQL server on {pg_host} manually\n"
    "  using pg_upgrade, pg_dumpall/restore, or their cloud provider's upgrade tool\n"
    "  BEFORE this hop is executed."
)


def _get_pg_notice(hop: Dict[str, Any]) -> Optional[str]:
    """Return a PostgreSQL upgrade notice for this hop, or None if none applies."""
    # Prefer what the AI agent explicitly filled in.
    ai_notice: Optional[str] = hop.get("postgresql_upgrade")
    if not ai_notice:
        # Fallback: check static table by major.minor prefix of to_version.
        to_v: str = str(hop.get("to_version", ""))
        parts = to_v.split(".")
        if len(parts) >= 2:
            key = f"{parts[0]}.{parts[1]}"
            ai_notice = _PG_UPGRADE_NOTICES.get(key)

    if not ai_notice:
        return None

    if _IS_EXTERNAL_PG:
        pg_host = os.environ.get("GITLAB_PG_HOST", "the PostgreSQL server")
        ai_notice += _EXTERNAL_PG_SUFFIX.format(pg_host=pg_host)

    return ai_notice


def _build_topology_from_env() -> List[Dict[str, Any]]:
    """Build a topology list from env vars for inclusion in saved evidence."""
    nodes: List[Dict[str, Any]] = []

    app_nodes_raw = os.environ.get("GITLAB_APP_NODES", "").strip()
    if app_nodes_raw:
        hosts = [h.strip() for h in app_nodes_raw.split(",") if h.strip()]
        primary_host = os.environ.get("GITLAB_PRIMARY_NODE", hosts[0]).strip()
        for h in hosts:
            nodes.append({"host": h, "role": "app", "primary": h == primary_host, "external": False})
    else:
        ssh_host = (
            os.environ.get("GITLAB_SSH_HOST", "")
            or os.environ.get("GITLAB_HOST", "localhost")
        ).replace("https://", "").replace("http://", "").rstrip("/")
        nodes.append({"host": ssh_host, "role": "app", "primary": True, "external": False})

    pg_host = os.environ.get("GITLAB_PG_HOST", "").strip()
    if pg_host:
        nodes.append({"host": pg_host, "role": "postgresql", "primary": False, "external": _IS_EXTERNAL_PG})

    return nodes


def _stamp_topology(evidence_dir: Path, topology: List[Dict[str, Any]]) -> None:
    """Write topology into 00_upgrade_plan.json so the HTML report can render it."""
    plan_file = evidence_dir / "00_upgrade_plan.json"
    if not plan_file.exists():
        return
    try:
        raw = json.loads(plan_file.read_text(encoding="utf-8"))
        inner = raw.get("data", raw)
        inner["topology"] = topology
        if "data" in raw:
            raw["data"] = inner
        else:
            raw = inner
        plan_file.write_text(json.dumps(raw, indent=2), encoding="utf-8")
    except Exception:
        pass


def _run(cmd: List[str], *, cwd: Path = ROOT) -> None:
    typer.echo("+ " + " ".join(cmd))
    r = subprocess.run(cmd, cwd=cwd)
    if r.returncode != 0:
        raise typer.Exit(r.returncode)


def _version_tuple(v: str) -> tuple[int, ...]:
    parts: list[int] = []
    for segment in str(v).strip().lstrip("v").split("."):
        digits = "".join(c for c in segment if c.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


def _versions_equal(a: str, b: str) -> bool:
    return _version_tuple(a) == _version_tuple(b)


def _can_reuse_agent_artifacts(plan_path: Path, cli_target: Optional[str]) -> tuple[bool, Optional[Path]]:
    """
    Return (True, evidence_dir) if run_agent.py output can be reused without re-running.

    Requires workspace plan file, evidence_dir.txt, and matching 00_upgrade_plan.json in that dir.
    Target must match cli_target when provided; otherwise must match latest stable from GitLab.com.
    """
    ed_file = ROOT / "evidence_dir.txt"
    if not plan_path.is_file() or not ed_file.is_file():
        return False, None

    try:
        plan_data = json.loads(plan_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return False, None

    planned_target = plan_data.get("target_version")
    if not planned_target:
        return False, None

    evidence_root = Path(ed_file.read_text(encoding="utf-8").strip()).expanduser()
    if not evidence_root.is_dir():
        return False, None

    hop_plan_path = evidence_root / "00_upgrade_plan.json"
    if not hop_plan_path.is_file():
        return False, None

    try:
        raw_ev = json.loads(hop_plan_path.read_text(encoding="utf-8"))
        ev_plan = raw_ev.get("data", raw_ev)
        ev_target = ev_plan.get("target_version")
    except (json.JSONDecodeError, OSError):
        return False, None

    if not ev_target or not _versions_equal(ev_target, planned_target):
        return False, None

    if cli_target is not None:
        if not _versions_equal(cli_target, planned_target):
            return False, None
    else:
        try:
            from agent.tools.gitlab_api import get_latest_stable_version

            latest = get_latest_stable_version()
        except Exception:
            return False, None
        if not _versions_equal(latest, planned_target):
            return False, None

    return True, evidence_root.resolve()


def _load_plan(evidence_dir: Path, plan_file: Path) -> Dict[str, Any]:
    primary = evidence_dir / "00_upgrade_plan.json"
    if primary.exists():
        raw = json.loads(primary.read_text(encoding="utf-8"))
        return raw.get("data", raw)
    if plan_file.exists():
        return json.loads(plan_file.read_text(encoding="utf-8"))
    typer.echo(
        typer.style(
            f"No plan found at {primary} or {plan_file.resolve()}.",
            fg=typer.colors.RED,
        ),
        err=True,
    )
    raise typer.Exit(1)


def _save_approval(evidence_dir: Path, approver: str, ticket: str, dry_run: bool) -> None:
    payload = {
        "step": "approval",
        "status": "approved",
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "data": {
            "approver": approver,
            "change_ticket": ticket or "N/A",
            "approved_at": datetime.now(timezone.utc).isoformat(),
            "build_url": "",
            "runner": "run_pipeline.py",
            "dry_run": dry_run,
        },
    }
    path = evidence_dir / "05_approval.json"
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    typer.echo(f"Approval recorded: {path}")


def _save_hop_approval(
    evidence_dir: Path,
    hop_index: int,
    from_version: str,
    to_version: str,
    approver: str,
    ticket: str,
    dry_run: bool,
) -> None:
    payload = {
        "step": "hop_approval",
        "status": "approved",
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "data": {
            "hop_index": hop_index,
            "from_version": from_version,
            "to_version": to_version,
            "approver": approver,
            "change_ticket": ticket or "N/A",
            "approved_at": datetime.now(timezone.utc).isoformat(),
            "runner": "run_pipeline.py",
            "dry_run": dry_run,
        },
    }
    slug = f"hop_{hop_index:02d}__{from_version}_to_{to_version}".replace(".", "-")
    hop_dir = evidence_dir / "hops" / slug
    hop_dir.mkdir(parents=True, exist_ok=True)
    path = hop_dir / "00_hop_approval.json"
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    typer.echo(f"Hop approval recorded: {path}")


def _finalize_evidence(evidence_dir: Path, log_level: str) -> None:
    _run(
        [
            sys.executable,
            str(ROOT / "scripts" / "04_health_check.py"),
            "--evidence-dir",
            str(evidence_dir),
            "--output",
            str(evidence_dir / "12_final_health.json"),
            "--log-level",
            log_level,
        ]
    )

    from agent.evidence.reporter import generate_report

    plan_path = evidence_dir / "00_upgrade_plan.json"
    if not plan_path.exists():
        typer.echo(
            typer.style(
                "Missing 00_upgrade_plan.json — skipping HTML change record regeneration.",
                fg=typer.colors.YELLOW,
            )
        )
        return

    raw = json.loads(plan_path.read_text(encoding="utf-8"))
    plan_data = raw.get("data", raw)
    manifest_path = evidence_dir / "manifest.json"
    manifest: Dict[str, Any] = {}
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    report_path = generate_report(evidence_dir, plan_data, manifest)
    typer.echo(f"Change record: {report_path.resolve()}")


@app.command()
def main(
    target: Optional[str] = typer.Option(
        None,
        "--target",
        "-t",
        help="Target GitLab version for the AI planner (ignored with --skip-plan).",
    ),
    skip_plan: bool = typer.Option(
        False,
        "--skip-plan",
        help="Do not run the AI agent; use existing evidence dir (and plan files there).",
    ),
    evidence_dir: Optional[str] = typer.Option(
        None,
        "--evidence-dir",
        "-e",
        help="Evidence directory; required with --skip-plan. Otherwise read from evidence_dir.txt after planning.",
    ),
    plan_file: str = typer.Option(
        "upgrade_plan.json",
        "--plan-file",
        "-p",
        help="Workspace upgrade plan JSON (fallback if 00_upgrade_plan.json is missing).",
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Simulate destructive SSH steps."),
    skip_snapshot: bool = typer.Option(
        False,
        "--skip-snapshot",
        help="Pass through to backup script.",
    ),
    yes: bool = typer.Option(
        False,
        "--yes",
        "-y",
        help="Non-interactive: approve all gates and manual-step prompts (use with care).",
    ),
    provider: Optional[str] = typer.Option(
        None, "--provider", help="LLM provider for run_agent.py (openai / ollama)."
    ),
    model: Optional[str] = typer.Option(None, "--model", "-m", help="LLM model override."),
    test_project: Optional[str] = typer.Option(
        None,
        "--test-project",
        help="Smoke-test project path (defaults to SMOKE_TEST_PROJECT).",
    ),
    force_plan: bool = typer.Option(
        False,
        "--force-plan",
        help="Always run run_agent.py (ignore cached plan + evidence_dir.txt).",
    ),
    log_level: str = typer.Option("INFO", "--log-level"),
) -> None:
    """Execute end-to-end upgrade steps in order."""
    plan_path = ROOT / plan_file

    # ── Stage 0 — AI planner ────────────────────────────────────
    if not skip_plan:
        reuse_ok = False
        ev_from_cache: Optional[Path] = None
        if not force_plan:
            reuse_ok, ev_from_cache = _can_reuse_agent_artifacts(plan_path, target)

        if reuse_ok and ev_from_cache is not None:
            typer.echo(
                typer.style(
                    "Skipping run_agent.py — existing plan matches target "
                    f"({plan_path.name} → {ev_from_cache.name}). "
                    "Use --force-plan to regenerate.",
                    fg=typer.colors.GREEN,
                )
            )
            ev_path = ev_from_cache
        else:
            agent_cmd: List[str] = [
                sys.executable,
                str(ROOT / "run_agent.py"),
                "--output",
                str(plan_path),
                "--log-level",
                log_level,
            ]
            if target:
                agent_cmd.extend(["--target", target])
            if dry_run:
                agent_cmd.append("--dry-run")
            if provider:
                agent_cmd.extend(["--provider", provider])
            if model:
                agent_cmd.extend(["--model", model])

            _run(agent_cmd)

            ed_file = ROOT / "evidence_dir.txt"
            if not ed_file.exists():
                typer.echo(
                    typer.style(
                        "run_agent.py did not write evidence_dir.txt.", fg=typer.colors.RED
                    )
                )
                raise typer.Exit(1)
            ev_path = Path(ed_file.read_text(encoding="utf-8").strip()).expanduser().resolve()
    else:
        if not evidence_dir:
            raise typer.BadParameter("--evidence-dir is required when using --skip-plan.")
        ev_path = Path(evidence_dir).expanduser().resolve()
        if not ev_path.is_dir():
            raise typer.BadParameter(f"Evidence directory does not exist: {ev_path}")

    typer.echo(typer.style(f"\nEvidence directory: {ev_path}\n", bold=True))

    plan = _load_plan(ev_path, plan_path)
    target_version = plan["target_version"]
    hops: List[Dict[str, Any]] = plan.get("upgrade_path") or []

    # ── Topology summary ────────────────────────────────────────
    topology = _build_topology_from_env()
    plan["topology"] = topology
    # Persist topology into the evidence plan so the HTML report can render it.
    _stamp_topology(ev_path, topology)

    typer.echo(typer.style("── Target topology ──", bold=True))
    for node in topology:
        role_tag = f"[{node['role']}]"
        flags = []
        if node.get("primary"):
            flags.append("primary")
        if node.get("external"):
            flags.append("external")
        flag_str = f"  ({', '.join(flags)})" if flags else ""
        typer.echo(f"  {role_tag:<14} {node['host']}{flag_str}")
    if _IS_EXTERNAL_PG:
        typer.echo(typer.style(
            "  ⚠  External PostgreSQL — DBA must run pg_upgrade manually before hops that require it.",
            fg=typer.colors.YELLOW,
        ))
    typer.echo()

    # ── Stage 1 — Preflight ─────────────────────────────────────
    _run(
        [
            sys.executable,
            str(ROOT / "scripts" / "01_preflight.py"),
            "--evidence-dir",
            str(ev_path),
            "--log-level",
            log_level,
        ]
    )

    # ── Stage 2 — Approval ──────────────────────────────────────
    typer.echo(typer.style("\n── Approval gate ──\n", bold=True))
    typer.echo(
        f"Plan: {plan.get('current_version')} → {target_version} "
        f"| hops: {len(hops)} | risk: {plan.get('overall_risk')}"
    )
    if dry_run:
        typer.echo(typer.style("(dry-run mode)", fg=typer.colors.YELLOW))

    if not yes:
        if not typer.confirm("Approve this upgrade and continue to backup?", default=False):
            raise typer.Abort()
        approver = typer.prompt("Your name (approver)", default=os.getenv("USER", ""))
        ticket = typer.prompt("Change ticket (optional)", default="")
    else:
        approver = os.getenv("USER", "non-interactive")
        ticket = ""

    _save_approval(ev_path, approver, ticket, dry_run)

    # ── Stage 3 — Backup ────────────────────────────────────────
    label = f"pre-upgrade-{target_version}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    backup_cmd: List[str] = [
        sys.executable,
        str(ROOT / "scripts" / "02_backup.py"),
        "--evidence-dir",
        str(ev_path),
        "--label",
        label,
        "--log-level",
        log_level,
    ]
    if skip_snapshot:
        backup_cmd.append("--skip-snapshot")
    _run(backup_cmd)

    # ── Stage 4 — Hops ──────────────────────────────────────────
    for i, hop in enumerate(hops, start=1):
        from_v = hop.get("from_version")
        to_v = hop.get("to_version")
        manual_steps: List[str] = hop.get("manual_steps") or []

        typer.echo(typer.style(f"\n── Hop {i}/{len(hops)}: {from_v} → {to_v} ──\n", bold=True))

        pg_notice = _get_pg_notice(hop)
        if pg_notice and not dry_run:
            typer.echo(typer.style("=" * 60, fg=typer.colors.YELLOW))
            typer.echo(typer.style("  ⚠  PostgreSQL upgrade required for this hop", fg=typer.colors.YELLOW, bold=True))
            typer.echo(typer.style("=" * 60, fg=typer.colors.YELLOW))
            for line in pg_notice.splitlines():
                typer.echo(typer.style(f"  {line}", fg=typer.colors.YELLOW))
            typer.echo(typer.style("=" * 60, fg=typer.colors.YELLOW))
            typer.echo()
            if not yes:
                typer.confirm(
                    "Acknowledge PostgreSQL upgrade notice and continue?",
                    default=False,
                    abort=True,
                )

        if manual_steps and not dry_run:
            typer.echo(typer.style("Manual steps required before this hop:", fg=typer.colors.YELLOW))
            for step in manual_steps:
                # Support both ManualStep dicts (new) and plain strings (old plan files)
                if isinstance(step, dict):
                    title = step.get("title", str(step))
                    details = step.get("details", "")
                    ref = step.get("reference_url") or ""
                else:
                    title, details, ref = str(step), "", ""
                typer.echo(f"  • {title}")
                if details:
                    for line in details.splitlines():
                        typer.echo(typer.style(f"      {line}", fg=typer.colors.BRIGHT_BLACK))
                if ref:
                    typer.echo(typer.style(f"      Ref: {ref}", fg=typer.colors.BLUE))
            if not yes:
                typer.confirm("Confirm these manual steps are done, then proceed?", default=False)

        # ── Per-hop approval gate ───────────────────────────────
        if not yes:
            if not typer.confirm(f"Approve Hop {i}: {from_v} -> {to_v} and proceed?", default=False):
                raise typer.Abort()
        _save_hop_approval(
            ev_path,
            hop_index=i,
            from_version=str(from_v),
            to_version=str(to_v),
            approver=approver,
            ticket=ticket,
            dry_run=dry_run,
        )

        hop_cmd: List[str] = [
            sys.executable,
            str(ROOT / "scripts" / "03_upgrade_hop.py"),
            "--from-version",
            str(from_v),
            "--to-version",
            str(to_v),
            "--evidence-dir",
            str(ev_path),
            "--hop-index",
            str(i),
            "--log-level",
            log_level,
        ]
        if dry_run:
            hop_cmd.append("--dry-run")
        _run(hop_cmd)

    # ── Stage 5 — Smoke tests ────────────────────────────────────
    if dry_run:
        typer.echo(
            typer.style(
                "\nSkipping smoke tests in --dry-run (would hit live API).\n",
                fg=typer.colors.YELLOW,
            )
        )
    else:
        smoke_cmd: List[str] = [
            sys.executable,
            str(ROOT / "scripts" / "05_smoke_tests.py"),
            "--evidence-dir",
            str(ev_path),
            "--target-version",
            str(target_version),
            "--log-level",
            log_level,
        ]
        tp = test_project or os.getenv("SMOKE_TEST_PROJECT", "")
        if tp:
            smoke_cmd.extend(["--test-project", tp])
        _run(smoke_cmd)

    # ── Stage 6 — Finalize evidence ────────────────────────────
    _finalize_evidence(ev_path, log_level)

    typer.echo(typer.style("\nPipeline finished successfully.\n", fg=typer.colors.GREEN, bold=True))


if __name__ == "__main__":
    app()
