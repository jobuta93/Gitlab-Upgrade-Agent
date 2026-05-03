"""
Evidence Collector — saves structured output from every upgrade step.

Creates a timestamped evidence directory with one JSON file per step,
plus raw text logs for command outputs.

Directory layout:
    evidence/
    └── 20260428_153000__15.11.8_to_17.10.1/
        ├── 00_upgrade_plan.json
        ├── 01_preflight.json
        ├── 02_backup.json
        ├── 03_approval.json
        ├── hops/
        │   ├── hop_01__15.11.8_to_16.0.8/
        │   │   ├── release_notes.txt
        │   │   ├── extracted_info.json
        │   │   ├── pre_health.json
        │   │   ├── upgrade_log.txt
        │   │   └── post_health.json
        │   └── hop_02__16.0.8_to_16.11.5/
        │       └── ...
        ├── 10_smoke_tests.json
        ├── 11_final_health.json
        ├── manifest.json         ← index of all evidence files + checksums
        └── change_record.html    ← human-readable report (generated at end)
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


class EvidenceCollector:
    """
    Collects, saves, and tracks all upgrade step outputs as evidence.

    Usage:
        ec = EvidenceCollector(base_dir="evidence", from_version="15.11.8", to_version="17.10.1")
        ec.save_step("01_preflight", {"disk_space": "OK", "backup_age": "2h"})
        ec.save_text("hop_01/upgrade_log", raw_log_output)
        manifest = ec.finalize()
    """

    def __init__(
        self,
        base_dir: str = "evidence",
        from_version: str = "unknown",
        to_version: str = "unknown",
        run_id: Optional[str] = None,
    ):
        self.from_version = from_version
        self.to_version = to_version
        self.started_at = datetime.now(timezone.utc)

        ts = self.started_at.strftime("%Y%m%d_%H%M%S")
        slug = f"{from_version}_to_{to_version}".replace(".", "-")
        folder_name = run_id or f"{ts}__{slug}"

        self.run_dir = Path(base_dir) / folder_name
        self.run_dir.mkdir(parents=True, exist_ok=True)
        (self.run_dir / "hops").mkdir(exist_ok=True)

        self._steps: List[Dict] = []
        logger.info(f"[evidence] Run directory: {self.run_dir.resolve()}")

    # ─────────────────────────────────────────────────────────────
    # Public API
    # ─────────────────────────────────────────────────────────────

    def save_step(
        self,
        step_name: str,
        data: Any,
        status: str = "success",
        duration_seconds: Optional[float] = None,
        notes: str = "",
    ) -> Path:
        """
        Save a structured JSON artifact for one pipeline step.

        Args:
            step_name: File name without extension, e.g. '01_preflight'
            data: Dict / list / scalar to serialize as JSON
            status: 'success' | 'failed' | 'skipped' | 'warning'
            duration_seconds: How long the step took
            notes: Free-text annotation added to the manifest entry
        """
        envelope = {
            "step": step_name,
            "status": status,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "duration_seconds": duration_seconds,
            "notes": notes,
            "data": data,
        }

        file_path = self._resolve_path(step_name, ".json")
        file_path.write_text(json.dumps(envelope, indent=2, default=str), encoding="utf-8")

        checksum = _sha256(file_path)
        self._steps.append({
            "step": step_name,
            "file": str(file_path.relative_to(self.run_dir)),
            "status": status,
            "recorded_at": envelope["recorded_at"],
            "duration_seconds": duration_seconds,
            "notes": notes,
            "sha256": checksum,
        })

        logger.info(f"[evidence] Saved step '{step_name}' → {file_path.name} [{status}]")
        return file_path

    def save_text(
        self,
        step_name: str,
        content: str,
        status: str = "success",
        duration_seconds: Optional[float] = None,
        notes: str = "",
    ) -> Path:
        """
        Save a raw text artifact (e.g. command output, log).
        Also records a manifest entry with checksum.
        """
        file_path = self._resolve_path(step_name, ".txt")
        file_path.write_text(content, encoding="utf-8")

        checksum = _sha256(file_path)
        self._steps.append({
            "step": step_name,
            "file": str(file_path.relative_to(self.run_dir)),
            "status": status,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "duration_seconds": duration_seconds,
            "notes": notes,
            "sha256": checksum,
        })

        logger.info(f"[evidence] Saved text '{step_name}' → {file_path.name}")
        return file_path

    def hop_dir(self, hop_index: int, from_ver: str, to_ver: str) -> "HopEvidence":
        """
        Returns a HopEvidence context for one version hop.
        Creates the hop subdirectory automatically.
        """
        slug = f"hop_{hop_index:02d}__{from_ver}_to_{to_ver}".replace(".", "-")
        hop_path = self.run_dir / "hops" / slug
        hop_path.mkdir(parents=True, exist_ok=True)
        return HopEvidence(
            hop_path=hop_path,
            parent=self,
            hop_index=hop_index,
            from_version=from_ver,
            to_version=to_ver,
        )

    def finalize(self, overall_status: str = "success") -> Dict:
        """
        Writes manifest.json — an index of all evidence files with checksums.
        Returns the manifest dict.
        """
        finished_at = datetime.now(timezone.utc)
        duration = (finished_at - self.started_at).total_seconds()

        manifest = {
            "run_id": self.run_dir.name,
            "from_version": self.from_version,
            "to_version": self.to_version,
            "overall_status": overall_status,
            "started_at": self.started_at.isoformat(),
            "finished_at": finished_at.isoformat(),
            "total_duration_seconds": duration,
            "evidence_directory": str(self.run_dir.resolve()),
            "total_artifacts": len(self._steps),
            "steps": self._steps,
        }

        manifest_path = self.run_dir / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        logger.info(f"[evidence] Manifest saved: {manifest_path.resolve()}")
        logger.info(f"[evidence] Total artifacts: {len(self._steps)}")

        return manifest

    @property
    def run_path(self) -> Path:
        return self.run_dir

    # ─────────────────────────────────────────────────────────────
    # Internal
    # ─────────────────────────────────────────────────────────────

    def _resolve_path(self, step_name: str, ext: str) -> Path:
        """Resolve file path, creating subdirs if needed (e.g. 'hops/hop_01/...')."""
        parts = step_name.replace("\\", "/").split("/")
        if len(parts) > 1:
            sub = self.run_dir.joinpath(*parts[:-1])
            sub.mkdir(parents=True, exist_ok=True)
            return sub / (parts[-1] + ext)
        return self.run_dir / (step_name + ext)


class HopEvidence:
    """
    Scoped evidence collector for a single version hop.
    Saves all artifacts inside the hop's subdirectory.
    """

    def __init__(
        self,
        hop_path: Path,
        parent: EvidenceCollector,
        hop_index: int,
        from_version: str,
        to_version: str,
    ):
        self._path = hop_path
        self._parent = parent
        self.hop_index = hop_index
        self.from_version = from_version
        self.to_version = to_version
        self._started = datetime.now(timezone.utc)

    def save(
        self,
        name: str,
        data: Any,
        status: str = "success",
        duration_seconds: Optional[float] = None,
        notes: str = "",
    ) -> Path:
        """Save a JSON artifact inside this hop's directory."""
        rel = f"hops/{self._path.name}/{name}"
        return self._parent.save_step(
            rel, data, status=status, duration_seconds=duration_seconds, notes=notes
        )

    def save_text(
        self,
        name: str,
        content: str,
        status: str = "success",
        duration_seconds: Optional[float] = None,
        notes: str = "",
    ) -> Path:
        """Save a text artifact inside this hop's directory."""
        rel = f"hops/{self._path.name}/{name}"
        return self._parent.save_text(
            rel, content, status=status, duration_seconds=duration_seconds, notes=notes
        )

    def duration(self) -> float:
        return (datetime.now(timezone.utc) - self._started).total_seconds()


# ─────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────

def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()[:16]  # Short fingerprint is enough for audit trail
