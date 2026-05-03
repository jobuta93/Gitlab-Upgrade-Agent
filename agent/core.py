"""
Core upgrade agent orchestrator.

Runs as a deterministic pipeline — each step calls a tool, LLM analysis
is applied at each hop, and the final plan is synthesized at the end.

Pipeline:
  1. Detect current version (GitLab API)
  2. Resolve upgrade path (docs scraper + required stops)
  3. For each hop: fetch release notes + LLM extraction
  4. Synthesize final UpgradePlan with LLM
  5. Return validated UpgradePlan object

Evidence is collected at every step and written to an evidence directory.
A change_record.html report is generated at the end.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage

from .evidence import EvidenceCollector, generate_report
from .llm_factory import create_llm
from .schemas import UpgradePlan, VersionHop, ManualStep, RiskLevel, MaintenanceWindow
from .tools import (
    get_current_version,
    get_latest_stable_version,
    resolve_upgrade_path,
    fetch_release_notes,
    extract_upgrade_info,
    get_release_url,
)
from .tools.docs_scraper import resolve_upgrade_path_with_pg_notices

logger = logging.getLogger(__name__)

_RISK_ORDER = {"low": 0, "medium": 1, "high": 2}

_SYNTHESIZE_SYSTEM = """\
You are a senior GitLab system administrator writing an upgrade plan for your team.
Be precise, practical, and concise. Focus on what the ops team actually needs to do.
"""

_SYNTHESIZE_PROMPT = """\
Based on the following GitLab upgrade analysis, write:

1. A plain-English SUMMARY (3–5 sentences) covering:
   - The upgrade path and number of hops
   - The highest risk areas and why
   - What manual steps the team should prepare for
   - Your recommendation for the maintenance window timing

2. A list of PRE_UPGRADE_ACTIONS (things to do before starting the first hop):
   - Backup verification
   - Disk space check
   - Notify stakeholders
   - Any version-specific pre-actions from the analysis below

3. A list of POST_UPGRADE_VALIDATION steps (after all hops complete):
   - Health check commands
   - Smoke test actions
   - What to verify in the GitLab UI

4. TOTAL_DOWNTIME estimate (e.g. '45–60 min including buffer')

5. RECOMMENDED_WINDOW: one of: urgent / weekday_night / weekend / any

Upgrade analysis:
{analysis}

Format EXACTLY as:
SUMMARY:
<text>

PRE_UPGRADE_ACTIONS:
- <action>

POST_UPGRADE_VALIDATION:
- <check>

TOTAL_DOWNTIME: <estimate>

RECOMMENDED_WINDOW: <value>
"""


class UpgradeAgent:
    """
    Orchestrates the full upgrade planning pipeline.

    Usage:
        agent = UpgradeAgent()
        plan, evidence_dir = agent.run(target_version="17.10.1")
    """

    def __init__(
        self,
        llm: Optional[BaseChatModel] = None,
        evidence_base_dir: str = "evidence",
    ):
        self.llm = llm or create_llm()
        self.evidence_base_dir = evidence_base_dir

    def run(
        self,
        target_version: Optional[str] = None,
    ) -> tuple[UpgradePlan, Path]:
        """
        Run the full agent pipeline and return (UpgradePlan, evidence_directory).

        Args:
            target_version: Target GitLab version. If None, uses latest stable.

        Returns:
            Tuple of (UpgradePlan, Path to evidence directory)
        """
        logger.info("=" * 60)
        logger.info("GitLab Upgrade Agent — starting")
        logger.info("=" * 60)

        overall_status = "success"

        # ── Step 1: Detect current version ──────────────────────
        logger.info("[Step 1] Detecting current GitLab version...")
        t0 = time.monotonic()
        current = get_current_version()
        logger.info(f"         Current version: {current}")

        # ── Step 2: Resolve target version ──────────────────────
        if not target_version:
            logger.info("[Step 2] No target specified — fetching latest stable...")
            target_version = get_latest_stable_version()
        logger.info(f"         Target version: {target_version}")

        # Initialise evidence collector now that we know both versions
        ec = EvidenceCollector(
            base_dir=self.evidence_base_dir,
            from_version=current,
            to_version=target_version,
        )

        ec.save_step("01_version_detection", {
            "current_version": current,
            "target_version": target_version,
            "gitlab_host": __import__("os").getenv("GITLAB_HOST", ""),
        }, duration_seconds=time.monotonic() - t0,
           notes="Current version read from GitLab API /api/v4/version")

        if current == target_version:
            logger.info("Already on target version — no upgrade needed.")
            plan = self._already_up_to_date(current)
            ec.save_step("02_upgrade_path", {"message": "Already on target version", "hops": []},
                         notes="No upgrade required")
            ec.save_step("00_upgrade_plan", plan.model_dump())
            manifest = ec.finalize(overall_status="skipped")
            report_path = generate_report(ec.run_path, plan.model_dump(), manifest)
            logger.info(f"[evidence] Report: {report_path}")
            return plan, ec.run_path

        # ── Step 3: Resolve upgrade path ────────────────────────
        logger.info("[Step 3] Resolving upgrade path...")
        t0 = time.monotonic()
        hop_targets_with_pg = resolve_upgrade_path_with_pg_notices(current, target_version)
        hop_targets = [v for v, _ in hop_targets_with_pg]
        logger.info(f"         Path: {current} → {' → '.join(hop_targets)}")

        ec.save_step("02_upgrade_path", {
            "from_version": current,
            "to_version": target_version,
            "hops": hop_targets,
            "total_hops": len(hop_targets),
            "pg_notices": {v: n for v, n in hop_targets_with_pg if n},
        }, duration_seconds=time.monotonic() - t0,
           notes="Upgrade path resolved from GitLab docs required stops")

        # ── Step 4: Analyse each hop ─────────────────────────────
        logger.info(f"[Step 4] Analysing {len(hop_targets)} hop(s)...")
        hops: List[VersionHop] = []
        previous = current

        for i, (hop_target, pg_notice) in enumerate(hop_targets_with_pg, 1):
            hop_ev = ec.hop_dir(i, previous, hop_target)
            hop = self._analyse_hop(previous, hop_target, hop_ev, pg_notice=pg_notice)
            hops.append(hop)
            previous = hop_target

        # ── Step 5: Synthesize final plan ────────────────────────
        logger.info("[Step 5] Synthesizing upgrade plan with LLM...")
        t0 = time.monotonic()
        plan = self._synthesize_plan(current, target_version, hops)

        ec.save_step("00_upgrade_plan", plan.model_dump(),
                     duration_seconds=time.monotonic() - t0,
                     notes="Final upgrade plan synthesized by LLM")

        # ── Step 6: Generate change record report ────────────────
        logger.info("[Step 6] Generating change record report...")
        manifest = ec.finalize(overall_status=overall_status)
        report_path = generate_report(ec.run_path, plan.model_dump(), manifest)

        logger.info("=" * 60)
        logger.info(f"Plan ready — {len(hops)} hops, risk: {plan.overall_risk}, "
                    f"downtime: {plan.total_estimated_downtime}")
        logger.info(f"Evidence  → {ec.run_path.resolve()}")
        logger.info(f"Report    → {report_path.resolve()}")
        logger.info("=" * 60)
        return plan, ec.run_path

    # ─────────────────────────────────────────────────────────────
    # Private helpers
    # ─────────────────────────────────────────────────────────────

    def _analyse_hop(
        self,
        from_version: str,
        to_version: str,
        hop_ev=None,
        pg_notice: Optional[str] = None,
    ) -> VersionHop:
        """Fetch release notes and run LLM extraction for one version hop."""
        from .evidence.collector import HopEvidence
        logger.info(f"   Analysing hop: {from_version} → {to_version}")

        # 1. Fetch release notes
        t0 = time.monotonic()
        notes_text = fetch_release_notes(to_version)
        if hop_ev:
            hop_ev.save_text("release_notes", notes_text,
                             notes=f"Release notes fetched for v{to_version}",
                             duration_seconds=time.monotonic() - t0)

        # 2. LLM extraction
        t0 = time.monotonic()
        info = extract_upgrade_info(to_version, notes_text, self.llm)
        if hop_ev:
            hop_ev.save("extracted_info", info,
                        notes="Breaking changes, manual steps, risk extracted by LLM",
                        duration_seconds=time.monotonic() - t0)

        # 3. Determine required stop
        from .tools.docs_scraper import KNOWN_REQUIRED_STOPS
        major, minor, _ = _parse_version(to_version)
        is_required = f"{major}.{minor}" in KNOWN_REQUIRED_STOPS

        hop = VersionHop(
            from_version=from_version,
            to_version=to_version,
            required_stop=is_required,
            risk_level=RiskLevel(info["risk_level"]),
            breaking_changes=info["breaking_changes"],
            manual_steps=[ManualStep(**s) for s in info.get("manual_steps", [])],
            deprecated_configs=info["deprecated_configs"],
            estimated_downtime=_estimate_downtime(info),
            release_summary=info.get("release_summary", []),
            postgresql_upgrade=pg_notice,
            notes=info["notes"],
            release_url=get_release_url(to_version),
        )

        if hop_ev:
            hop_ev.save("hop_summary", hop.model_dump(),
                        notes=f"Hop analysis complete — risk: {hop.risk_level.value}")

        return hop

    def _synthesize_plan(
        self,
        current: str,
        target: str,
        hops: List[VersionHop],
    ) -> UpgradePlan:
        """Call LLM to generate the overall summary, pre/post actions, and window recommendation."""

        analysis = _format_analysis_for_llm(hops)
        prompt = _SYNTHESIZE_PROMPT.format(analysis=analysis)
        messages = [
            SystemMessage(content=_SYNTHESIZE_SYSTEM),
            HumanMessage(content=prompt),
        ]
        response = self.llm.invoke(messages)
        parsed = _parse_synthesis(response.content)

        overall_risk = max(
            (h.risk_level for h in hops),
            key=lambda r: _RISK_ORDER[r.value],
            default=RiskLevel.low,
        )

        return UpgradePlan(
            generated_at=datetime.now(timezone.utc).isoformat(),
            current_version=current,
            target_version=target,
            overall_risk=overall_risk,
            total_hops=len(hops),
            has_required_stops=any(h.required_stop for h in hops),
            upgrade_path=hops,
            pre_upgrade_actions=parsed["pre_upgrade_actions"],
            post_upgrade_validation=parsed["post_upgrade_validation"],
            total_estimated_downtime=parsed["total_downtime"],
            recommended_window=parsed["recommended_window"],
            ai_summary=parsed["summary"],
        )

    def _already_up_to_date(self, version: str) -> "UpgradePlan":
        return UpgradePlan(
            generated_at=datetime.now(timezone.utc).isoformat(),
            current_version=version,
            target_version=version,
            overall_risk=RiskLevel.low,
            total_hops=0,
            has_required_stops=False,
            upgrade_path=[],
            pre_upgrade_actions=[],
            post_upgrade_validation=[],
            total_estimated_downtime="0 min",
            recommended_window=MaintenanceWindow.any,
            ai_summary=f"GitLab is already at version {version}. No upgrade needed.",
        )


# ─────────────────────────────────────────────────────────────
# Parsing helpers
# ─────────────────────────────────────────────────────────────

def _estimate_downtime(info: dict) -> str:
    """Rough estimate based on complexity of the hop."""
    manual = len(info.get("manual_steps", []))
    breaking = len(info.get("breaking_changes", []))

    if manual >= 3 or breaking >= 5:
        return "25–35 min"
    elif manual >= 1 or breaking >= 2:
        return "15–25 min"
    else:
        return "10–15 min"


def _format_analysis_for_llm(hops: List[VersionHop]) -> str:
    parts = []
    for hop in hops:
        section = [
            f"Hop: {hop.from_version} → {hop.to_version}",
            f"  Required stop: {hop.required_stop}",
            f"  Risk: {hop.risk_level.value}",
            f"  Breaking changes: {len(hop.breaking_changes)}",
            f"  Manual steps: {len(hop.manual_steps)}",
        ]
        if hop.breaking_changes:
            section.append("  Breaking changes:")
            section.extend(f"    - {c}" for c in hop.breaking_changes)
        if hop.manual_steps:
            section.append("  Manual steps:")
            section.extend(f"    - {s.title}" for s in hop.manual_steps)
        if hop.notes:
            section.append(f"  Notes: {hop.notes}")
        parts.append("\n".join(section))
    return "\n\n".join(parts)


def _parse_synthesis(text: str) -> dict:
    import re

    result = {
        "summary": "",
        "pre_upgrade_actions": [],
        "post_upgrade_validation": [],
        "total_downtime": "Unknown",
        "recommended_window": MaintenanceWindow.weekend,
    }

    patterns = {
        "summary": r"SUMMARY:\n(.*?)(?=\nPRE_UPGRADE_ACTIONS:|$)",
        "pre_upgrade_actions": r"PRE_UPGRADE_ACTIONS:\n(.*?)(?=\nPOST_UPGRADE_VALIDATION:|$)",
        "post_upgrade_validation": r"POST_UPGRADE_VALIDATION:\n(.*?)(?=\nTOTAL_DOWNTIME:|$)",
        "total_downtime": r"TOTAL_DOWNTIME:\s*(.*?)(?=\n|$)",
        "recommended_window": r"RECOMMENDED_WINDOW:\s*(\w+)",
    }

    for key, pattern in patterns.items():
        match = re.search(pattern, text, re.DOTALL | re.IGNORECASE)
        if not match:
            continue
        value = match.group(1).strip()

        if key in ("pre_upgrade_actions", "post_upgrade_validation"):
            result[key] = [
                line.lstrip("- •*").strip()
                for line in value.splitlines()
                if line.strip() and line.strip().lower() != "none"
            ]
        elif key == "recommended_window":
            window_map = {
                "urgent": MaintenanceWindow.urgent,
                "weekday_night": MaintenanceWindow.weekday_night,
                "weekend": MaintenanceWindow.weekend,
                "any": MaintenanceWindow.any,
            }
            result[key] = window_map.get(value.lower(), MaintenanceWindow.weekend)
        else:
            result[key] = value

    return result


def _parse_version(v: str):
    parts = v.strip().split(".")
    try:
        return int(parts[0]), int(parts[1] if len(parts) > 1 else 0), int(parts[2] if len(parts) > 2 else 0)
    except (ValueError, IndexError):
        return 0, 0, 0
