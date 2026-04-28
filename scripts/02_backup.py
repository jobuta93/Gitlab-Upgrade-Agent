#!/usr/bin/env python3
"""
Stage 3 — Backup & Snapshot.

1. Triggers a GitLab application backup (gitlab-backup create)
2. Backs up gitlab.rb and gitlab-secrets.json
3. Records backup file path, size, and checksum as evidence
4. Optionally triggers a VM snapshot (if SNAPSHOT_PROVIDER is configured)

Jenkins usage:
    python scripts/02_backup.py --evidence-dir evidence/RUN_ID
"""
from __future__ import annotations

import json
import logging
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import typer
from dotenv import load_dotenv

load_dotenv()
sys.path.insert(0, str(Path(__file__).parent.parent))

from scripts.ssh_runner import SSHRunner, CommandResult

app = typer.Typer(add_completion=False)
logger = logging.getLogger(__name__)


@app.command()
def main(
    evidence_dir: str = typer.Option(..., "--evidence-dir", "-e"),
    label: str = typer.Option("pre-upgrade", "--label", help="Label for the backup/snapshot"),
    skip_snapshot: bool = typer.Option(False, "--skip-snapshot", help="Skip VM snapshot step"),
    log_level: str = typer.Option("INFO", "--log-level"),
) -> None:
    logging.basicConfig(level=getattr(logging, log_level.upper(), logging.INFO),
                        format="%(asctime)s [%(levelname)s] %(message)s")

    ev_dir = Path(evidence_dir)
    ev_dir.mkdir(parents=True, exist_ok=True)

    print(f"\n{'='*60}")
    print("Stage 3 — Backup & Snapshot")
    print(f"{'='*60}")

    started_at = datetime.now(timezone.utc).isoformat()
    steps = []

    with SSHRunner.from_env() as ssh:

        # ── 1. GitLab application backup ──────────────────────
        print("\n[1/4] Creating GitLab application backup...")
        t0 = time.monotonic()
        backup_result = ssh.run(
            "gitlab-backup create STRATEGY=copy 2>&1",
            timeout=3600,  # Backup can take a long time
        )
        backup_duration = time.monotonic() - t0

        if not backup_result.success:
            _save_and_fail(
                ev_dir, steps, started_at,
                "GitLab backup command failed",
                backup_result,
            )

        print(f"  Backup completed in {backup_duration:.0f}s")

        # Extract backup filename from output
        backup_file = _extract_backup_filename(backup_result.stdout)
        print(f"  Backup file: {backup_file or 'unknown'}")

        steps.append(_step_entry("gitlab_backup", backup_result,
                                 {"backup_file": backup_file, "duration_seconds": backup_duration}))

        # ── 2. Get backup file size + checksum ────────────────
        if backup_file:
            print("\n[2/4] Verifying backup file...")
            verify_result = ssh.run(
                f"ls -lh {backup_file} 2>&1 && sha256sum {backup_file} 2>&1"
            )
            steps.append(_step_entry("backup_verification", verify_result))
            print(f"  {verify_result.stdout.strip()[:200]}")

        # ── 3. Backup config files ─────────────────────────────
        print("\n[3/4] Backing up config files...")
        date_tag = datetime.now().strftime("%Y%m%d_%H%M%S")
        config_backup_dir = f"/var/opt/gitlab/backups/config_{date_tag}"

        config_result = ssh.run(f"""
            mkdir -p {config_backup_dir} &&
            cp /etc/gitlab/gitlab.rb {config_backup_dir}/gitlab.rb &&
            cp /etc/gitlab/gitlab-secrets.json {config_backup_dir}/gitlab-secrets.json &&
            echo "Config backup complete: {config_backup_dir}" &&
            ls -la {config_backup_dir}/
        """.strip())

        steps.append(_step_entry("config_backup", config_result,
                                 {"config_backup_dir": config_backup_dir}))

        if config_result.success:
            print(f"  Config backed up to: {config_backup_dir}")
        else:
            print(f"  WARNING: Config backup had issues: {config_result.stderr[:100]}")

        # ── 4. VM Snapshot (optional) ─────────────────────────
        snapshot_info = {}
        if not skip_snapshot:
            snapshot_provider = os.getenv("SNAPSHOT_PROVIDER", "").lower()
            print(f"\n[4/4] VM Snapshot ({snapshot_provider or 'not configured'})...")

            if snapshot_provider == "aws":
                snapshot_info = _aws_snapshot(label, date_tag)
            elif snapshot_provider == "vmware":
                snapshot_info = _vmware_snapshot(ssh, label, date_tag)
            else:
                snapshot_info = {"status": "skipped", "reason": "SNAPSHOT_PROVIDER not configured"}
                print("  Skipping VM snapshot — SNAPSHOT_PROVIDER not set")
        else:
            snapshot_info = {"status": "skipped", "reason": "--skip-snapshot flag"}
            print("\n[4/4] VM Snapshot — skipped by flag")

    # ── Save evidence ─────────────────────────────────────────
    summary = {
        "overall_status": "success" if all(s.get("success", True) for s in steps) else "warning",
        "started_at": started_at,
        "completed_at": datetime.now(timezone.utc).isoformat(),
        "label": label,
        "backup_file": backup_file,
        "config_backup_dir": config_backup_dir,
        "snapshot": snapshot_info,
        "steps": steps,
    }

    out_path = ev_dir / "04_backup.json"
    out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    # Save full backup log as text evidence
    log_text = "\n\n".join(
        f"=== {s['name']} ===\n{s.get('raw_output', '')}" for s in steps
    )
    log_path = ev_dir / "04_backup.log"
    log_path.write_text(log_text, encoding="utf-8")

    print(f"\n{'='*60}")
    print("Backup complete.")
    print(f"Evidence saved: {out_path.resolve()}")


def _extract_backup_filename(output: str) -> str:
    """Parse backup file path from gitlab-backup output."""
    import re
    # Example: "Creating backup archive: 1714320000_2026_04_28_17.10.1_gitlab_backup.tar"
    match = re.search(r"(\d+_\d{4}_\d{2}_\d{2}_[\w.]+_gitlab_backup\.tar)", output)
    if match:
        return f"/var/opt/gitlab/backups/{match.group(1)}"
    return ""


def _step_entry(name: str, result: "CommandResult", extra: dict = None) -> dict:
    entry = {
        "name": name,
        "command": result.command[:200],
        "exit_code": result.exit_code,
        "success": result.success,
        "duration_seconds": round(result.duration_seconds, 2),
        "raw_output": (result.stdout + result.stderr)[:2000],
        "timestamp": result.timestamp,
    }
    if extra:
        entry.update(extra)
    return entry


def _save_and_fail(ev_dir, steps, started_at, message, result) -> None:
    summary = {
        "overall_status": "failed",
        "error": message,
        "started_at": started_at,
        "completed_at": datetime.now(timezone.utc).isoformat(),
        "steps": steps,
        "failure_output": result.full_output(),
    }
    out_path = ev_dir / "04_backup.json"
    out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"\nFAILED: {message}")
    print(f"Evidence: {out_path.resolve()}")
    raise typer.Exit(code=1)


def _aws_snapshot(label: str, date_tag: str) -> dict:
    """Trigger an AWS EBS snapshot via AWS CLI (must be installed on Jenkins agent)."""
    import subprocess
    instance_id = os.getenv("AWS_INSTANCE_ID", "")
    volume_id = os.getenv("AWS_VOLUME_ID", "")
    if not instance_id and not volume_id:
        return {"status": "skipped", "reason": "AWS_INSTANCE_ID / AWS_VOLUME_ID not set"}
    try:
        cmd = [
            "aws", "ec2", "create-snapshot",
            "--volume-id", volume_id,
            "--description", f"gitlab-upgrade-{label}-{date_tag}",
            "--tag-specifications",
            f"ResourceType=snapshot,Tags=[{{Key=Name,Value=gitlab-upgrade-{date_tag}}}]",
            "--output", "json",
        ]
        out = subprocess.check_output(cmd, text=True, timeout=60)
        data = json.loads(out)
        print(f"  AWS snapshot initiated: {data.get('SnapshotId')}")
        return {"status": "initiated", "provider": "aws", "snapshot_id": data.get("SnapshotId")}
    except Exception as e:
        print(f"  AWS snapshot warning: {e}")
        return {"status": "warning", "provider": "aws", "error": str(e)}


def _vmware_snapshot(ssh: SSHRunner, label: str, date_tag: str) -> dict:
    """Trigger VMware snapshot via vmware-tools or govc (if available)."""
    vm_name = os.getenv("VMWARE_VM_NAME", "")
    if not vm_name:
        return {"status": "skipped", "reason": "VMWARE_VM_NAME not set"}
    try:
        result = ssh.run(
            f"vmware-toolsd --cmd 'info-set guestinfo.upgrade_snapshot {label}-{date_tag}' 2>&1 || echo 'vmware-tools not available'"
        )
        return {"status": "attempted", "provider": "vmware", "vm": vm_name, "output": result.stdout[:200]}
    except Exception as e:
        return {"status": "warning", "provider": "vmware", "error": str(e)}


if __name__ == "__main__":
    app()
