"""
Change Record Report Generator.

Reads evidence artifacts from a run directory and produces
a self-contained HTML change record suitable for:
  - Attaching to a Jira/ServiceNow change ticket
  - Publishing to Confluence
  - Archiving alongside evidence JSON in the run directory
  - Email attachment to management
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


def generate_report(
    evidence_dir: Path,
    plan_data: Optional[Dict] = None,
    manifest: Optional[Dict] = None,
    output_file: Optional[Path] = None,
) -> Path:
    """
    Generate a change_record.html inside evidence_dir.

    Args:
        evidence_dir: Path to the run's evidence directory.
        plan_data:    UpgradePlan dict (optional, loaded from file if absent).
        manifest:     manifest.json dict (optional, loaded from file if absent).
        output_file:  Where to write HTML. Defaults to evidence_dir/change_record.html.
    """
    evidence_dir = Path(evidence_dir)

    if manifest is None:
        manifest_path = evidence_dir / "manifest.json"
        manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}

    if plan_data is None:
        plan_path = evidence_dir / "00_upgrade_plan.json"
        if plan_path.exists():
            raw = json.loads(plan_path.read_text())
            plan_data = raw.get("data", raw)

    output_file = output_file or evidence_dir / "change_record.html"
    html = _build_html(manifest, plan_data or {}, evidence_dir)
    output_file.write_text(html, encoding="utf-8")

    logger.info(f"[reporter] Change record saved: {output_file.resolve()}")
    return output_file


# ─────────────────────────────────────────────────────────────
# HTML builder
# ─────────────────────────────────────────────────────────────

def _build_html(manifest: Dict, plan: Dict, evidence_dir: Path) -> str:
    from_v = manifest.get("from_version", plan.get("current_version", "—"))
    to_v = manifest.get("to_version", plan.get("target_version", "—"))
    status = manifest.get("overall_status", "unknown")
    started = _fmt_dt(manifest.get("started_at", ""))
    finished = _fmt_dt(manifest.get("finished_at", ""))
    duration = manifest.get("total_duration_seconds")
    duration_str = f"{int(duration // 60)}m {int(duration % 60)}s" if duration else "—"
    risk = plan.get("overall_risk", "—")
    total_hops = plan.get("total_hops", "—")
    ai_summary = plan.get("ai_summary", "—")
    run_id = manifest.get("run_id", evidence_dir.name)

    status_color = {"success": "#16a34a", "failed": "#dc2626", "partial": "#d97706"}.get(status, "#6b7280")
    risk_color = {"high": "#dc2626", "medium": "#d97706", "low": "#16a34a"}.get(risk, "#6b7280")

    hops_html = _build_hops_section(plan.get("upgrade_path", []), evidence_dir)
    steps_html = _build_steps_table(manifest.get("steps", []))
    pre_actions_html = _build_list("Pre-upgrade Actions", plan.get("pre_upgrade_actions", []))
    post_actions_html = _build_list("Post-upgrade Validation", plan.get("post_upgrade_validation", []))

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>GitLab Upgrade Change Record — {from_v} → {to_v}</title>
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
          font-size: 14px; line-height: 1.6; color: #1f2937; background: #f9fafb; }}
  .page {{ max-width: 1100px; margin: 0 auto; padding: 32px 24px; }}
  h1 {{ font-size: 22px; font-weight: 700; color: #111827; }}
  h2 {{ font-size: 15px; font-weight: 600; color: #374151; margin: 28px 0 10px; border-bottom: 1px solid #e5e7eb; padding-bottom: 6px; }}
  h3 {{ font-size: 13px; font-weight: 600; color: #374151; margin: 16px 0 6px; }}
  p {{ color: #4b5563; margin-bottom: 8px; }}
  .header-bar {{ display: flex; justify-content: space-between; align-items: flex-start;
                  border-bottom: 2px solid #e5e7eb; padding-bottom: 20px; margin-bottom: 24px; }}
  .header-title {{ display: flex; flex-direction: column; gap: 4px; }}
  .header-meta {{ font-size: 12px; color: #6b7280; }}
  .badge {{ display: inline-block; padding: 2px 10px; border-radius: 9999px;
             font-size: 12px; font-weight: 600; color: #fff; }}
  .grid-4 {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin-bottom: 4px; }}
  .stat-card {{ background: #fff; border: 1px solid #e5e7eb; border-radius: 8px;
                 padding: 14px 16px; }}
  .stat-value {{ font-size: 24px; font-weight: 700; }}
  .stat-label {{ font-size: 11px; color: #6b7280; text-transform: uppercase; letter-spacing: .05em; margin-top: 2px; }}
  .summary-box {{ background: #fff; border: 1px solid #e5e7eb; border-radius: 8px;
                   padding: 16px; margin-bottom: 4px; color: #374151; font-size: 13px; line-height: 1.7; }}
  table {{ width: 100%; border-collapse: collapse; background: #fff; border-radius: 8px;
            overflow: hidden; border: 1px solid #e5e7eb; }}
  th {{ background: #f3f4f6; font-size: 11px; font-weight: 600; text-transform: uppercase;
         letter-spacing: .05em; color: #6b7280; padding: 10px 12px; text-align: left;
         border-bottom: 1px solid #e5e7eb; }}
  td {{ padding: 10px 12px; border-bottom: 1px solid #f3f4f6; font-size: 13px; vertical-align: top; }}
  tr:last-child td {{ border-bottom: none; }}
  tr:hover td {{ background: #f9fafb; }}
  .hop-card {{ background: #fff; border: 1px solid #e5e7eb; border-radius: 8px;
                margin-bottom: 12px; overflow: hidden; }}
  .hop-header {{ display: flex; justify-content: space-between; align-items: center;
                  padding: 12px 16px; background: #f8fafc; border-bottom: 1px solid #e5e7eb; }}
  .hop-title {{ font-weight: 600; font-size: 14px; }}
  .hop-body {{ padding: 14px 16px; }}
  .hop-grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }}
  .tag {{ display: inline-block; padding: 1px 8px; border-radius: 4px; font-size: 11px;
           font-weight: 500; margin: 2px; }}
  .tag-red {{ background: #fee2e2; color: #b91c1c; }}
  .tag-yellow {{ background: #fef3c7; color: #92400e; }}
  .tag-blue {{ background: #dbeafe; color: #1d4ed8; }}
  .tag-gray {{ background: #f3f4f6; color: #374151; }}
  .tag-green {{ background: #dcfce7; color: #15803d; }}
  .step-success {{ color: #16a34a; font-weight: 600; }}
  .step-failed {{ color: #dc2626; font-weight: 600; }}
  .step-skipped {{ color: #9ca3af; }}
  .step-warning {{ color: #d97706; font-weight: 600; }}
  .mono {{ font-family: 'SFMono-Regular', Consolas, monospace; font-size: 12px; }}
  .list-items {{ list-style: none; }}
  .list-items li {{ padding: 5px 0; border-bottom: 1px solid #f3f4f6; color: #374151; font-size: 13px; }}
  .list-items li:before {{ content: "→"; margin-right: 8px; color: #9ca3af; }}
  .list-items li:last-child {{ border-bottom: none; }}
  .sign-off {{ background: #fff; border: 1px solid #e5e7eb; border-radius: 8px;
                padding: 20px; margin-top: 8px; }}
  .sign-grid {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 16px; margin-top: 16px; }}
  .sign-box {{ border: 1px solid #d1d5db; border-radius: 6px; padding: 12px;
                min-height: 80px; }}
  .sign-box-label {{ font-size: 11px; color: #6b7280; text-transform: uppercase; margin-bottom: 4px; }}
  .footer {{ text-align: center; font-size: 11px; color: #9ca3af; margin-top: 40px;
              padding-top: 16px; border-top: 1px solid #e5e7eb; }}
  details summary {{ cursor: pointer; font-weight: 600; font-size: 12px; color: #4b5563; padding: 4px 0; }}
  details[open] summary {{ color: #111827; }}
  pre {{ background: #1f2937; color: #f9fafb; border-radius: 6px; padding: 12px;
          font-size: 11px; overflow-x: auto; margin-top: 8px; white-space: pre-wrap; word-break: break-word; }}
  .manual-step {{ padding: 8px 0; border-bottom: 1px solid #f3f4f6; }}
  .manual-step:last-child {{ border-bottom: none; }}
  .manual-step-title {{ font-size: 13px; font-weight: 600; color: #1f2937; margin-bottom: 4px; }}
  .manual-step-title::before {{ content: "→"; margin-right: 8px; color: #f59e0b; }}
  .manual-step-details {{ background: #1f2937; color: #f9fafb; border-radius: 4px; padding: 8px 10px;
                           font-family: 'SFMono-Regular', Consolas, monospace; font-size: 11px;
                           white-space: pre-wrap; word-break: break-word; margin: 4px 0; }}
  .manual-step-ref {{ font-size: 11px; margin-top: 3px; }}
  .release-summary {{ background: #f0f9ff; border: 1px solid #bae6fd; border-left: 4px solid #0ea5e9;
                       border-radius: 6px; padding: 10px 14px; margin-bottom: 12px; }}
  .release-summary-title {{ font-size: 11px; font-weight: 700; color: #0369a1; text-transform: uppercase;
                              letter-spacing: .05em; margin-bottom: 6px; }}
  .release-summary ul {{ list-style: none; margin: 0; padding: 0; }}
  .release-summary li {{ font-size: 12px; color: #0c4a6e; padding: 3px 0;
                          border-bottom: 1px solid #e0f2fe; line-height: 1.5; }}
  .release-summary li:last-child {{ border-bottom: none; }}
  .release-summary li::before {{ content: "•"; margin-right: 7px; color: #38bdf8; font-weight: 700; }}
  .pg-notice {{ background: #fffbeb; border: 1px solid #f59e0b; border-left: 4px solid #f59e0b;
                border-radius: 6px; padding: 12px 14px; margin: 12px 0; }}
  .pg-notice-title {{ font-size: 12px; font-weight: 700; color: #92400e; text-transform: uppercase;
                       letter-spacing: .05em; margin-bottom: 8px; display: flex; align-items: center; gap: 6px; }}
  .pg-section {{ margin-bottom: 10px; padding-bottom: 10px; border-bottom: 1px solid #fde68a; }}
  .pg-section:last-child {{ margin-bottom: 0; padding-bottom: 0; border-bottom: none; }}
  .pg-section-title {{ font-weight: 600; font-size: 13px; color: #78350f; margin-bottom: 4px; }}
  .pg-section-body {{ font-size: 12px; color: #92400e; line-height: 1.6; }}
</style>
</head>
<body>
<div class="page">

  <!-- ── Header ── -->
  <div class="header-bar">
    <div class="header-title">
      <h1>GitLab Upgrade Change Record</h1>
      <span class="header-meta">Run ID: <span class="mono">{run_id}</span></span>
      <span class="header-meta">Generated: {_now_str()}</span>
    </div>
    <div style="text-align:right">
      <div>
        <span class="badge" style="background:{status_color}">{status.upper()}</span>
      </div>
      <div style="margin-top:6px;font-size:12px;color:#6b7280">
        {started} → {finished} ({duration_str})
      </div>
    </div>
  </div>

  <!-- ── Summary stats ── -->
  <div class="grid-4">
    <div class="stat-card">
      <div class="stat-value">{from_v}</div>
      <div class="stat-label">From Version</div>
    </div>
    <div class="stat-card">
      <div class="stat-value">{to_v}</div>
      <div class="stat-label">To Version</div>
    </div>
    <div class="stat-card">
      <div class="stat-value" style="color:{risk_color}">{risk.upper()}</div>
      <div class="stat-label">Overall Risk</div>
    </div>
    <div class="stat-card">
      <div class="stat-value">{total_hops}</div>
      <div class="stat-label">Total Hops</div>
    </div>
  </div>

  <!-- ── AI Summary ── -->
  <h2>AI Summary</h2>
  <div class="summary-box">{ai_summary}</div>

  <!-- ── Upgrade path ── -->
  <h2>Upgrade Path — Step by Step Evidence</h2>
  {hops_html}

  {pre_actions_html}
  {post_actions_html}

  <!-- ── All artifacts ── -->
  <h2>Evidence Manifest ({len(manifest.get("steps", []))} artifacts)</h2>
  {steps_html}

  <!-- ── Sign-off ── -->
  <h2>Sign-off</h2>
  <div class="sign-off">
    <p style="font-size:13px;color:#4b5563">
      This change record serves as the official audit trail for the GitLab upgrade.
      All evidence files are stored in: <span class="mono">{str(evidence_dir.resolve())}</span>
    </p>
    <div class="sign-grid">
      <div class="sign-box">
        <div class="sign-box-label">Executed by</div>
        <div style="margin-top:32px;border-top:1px solid #d1d5db;padding-top:4px;font-size:11px;color:#9ca3af">Name / Date</div>
      </div>
      <div class="sign-box">
        <div class="sign-box-label">Reviewed by</div>
        <div style="margin-top:32px;border-top:1px solid #d1d5db;padding-top:4px;font-size:11px;color:#9ca3af">Name / Date</div>
      </div>
      <div class="sign-box">
        <div class="sign-box-label">Approved by</div>
        <div style="margin-top:32px;border-top:1px solid #d1d5db;padding-top:4px;font-size:11px;color:#9ca3af">Name / Date</div>
      </div>
    </div>
  </div>

  <div class="footer">
    GitLab Upgrade AI Agent · Change Record · {_now_str()}
  </div>

</div>
</body>
</html>"""


def _build_hops_section(hops: List[Dict], evidence_dir: Path) -> str:
    if not hops:
        return "<p style='color:#9ca3af'>No hops recorded.</p>"

    cards = []
    for i, hop in enumerate(hops, 1):
        from_v = hop.get("from_version", "?")
        to_v = hop.get("to_version", "?")
        risk = hop.get("risk_level", "low")
        required = hop.get("required_stop", False)
        breaking = hop.get("breaking_changes", [])
        manual = hop.get("manual_steps", [])
        deprecated = hop.get("deprecated_configs", [])
        release_summary = hop.get("release_summary", [])
        downtime = hop.get("estimated_downtime", "—")
        notes = hop.get("notes", "")
        release_url = hop.get("release_url", "")

        risk_color = {"high": "#dc2626", "medium": "#d97706", "low": "#16a34a"}.get(risk, "#6b7280")
        required_badge = '<span class="tag tag-red">Required Stop</span>' if required else ""

        breaking_html = "".join(f'<span class="tag tag-red">{_esc(c)}</span>' for c in breaking) or "<span class='tag tag-gray'>None</span>"
        manual_html = _build_manual_steps_html(manual)
        deprecated_html = "".join(f'<span class="tag tag-yellow mono">{_esc(c)}</span>' for c in deprecated) or "<span class='tag tag-gray'>None</span>"
        summary_html = _build_release_summary(release_summary)

        release_link = f'<a href="{release_url}" style="font-size:12px;color:#3b82f6">Release notes</a>' if release_url else ""

        pg_notice_html = _build_pg_notice(hop.get("postgresql_upgrade"))

        # Try to load pre/post health from evidence files
        hop_slug = f"hop_{i:02d}__{from_v}_to_{to_v}".replace(".", "-")
        pre_health_html = _load_evidence_preview(evidence_dir / "hops" / hop_slug / "pre_health.json")
        post_health_html = _load_evidence_preview(evidence_dir / "hops" / hop_slug / "post_health.json")
        upgrade_log_html = _load_evidence_preview(evidence_dir / "hops" / hop_slug / "upgrade_log.txt", is_text=True)

        cards.append(f"""
<div class="hop-card">
  <div class="hop-header">
    <div>
      <span class="hop-title">Hop {i}: {_esc(from_v)} → {_esc(to_v)}</span>
      {required_badge}
    </div>
    <div style="display:flex;align-items:center;gap:10px">
      <span class="badge" style="background:{risk_color}">{risk.upper()}</span>
      <span style="font-size:12px;color:#6b7280">{downtime}</span>
      {release_link}
    </div>
  </div>
  <div class="hop-body">
    {summary_html}
    <div class="hop-grid">
      <div>
        <h3>Breaking Changes</h3>
        <div>{breaking_html}</div>
        <h3 style="margin-top:12px">Deprecated Configs</h3>
        <div>{deprecated_html}</div>
      </div>
      <div>
        <h3>Manual Steps (pipeline pauses here)</h3>
        <div>{manual_html}</div>
      </div>
    </div>
    {pg_notice_html}
    {f'<p style="font-size:12px;color:#4b5563;margin-top:10px"><strong>Notes:</strong> {_esc(notes)}</p>' if notes else ""}
    <div style="margin-top:12px;display:grid;grid-template-columns:1fr 1fr 1fr;gap:12px">
      <details><summary>Pre-hop Health Check</summary>{pre_health_html}</details>
      <details><summary>Upgrade Log</summary>{upgrade_log_html}</details>
      <details><summary>Post-hop Health Check</summary>{post_health_html}</details>
    </div>
  </div>
</div>""")

    return "\n".join(cards)


def _build_manual_steps_html(steps: List[Dict]) -> str:
    """
    Render manual steps with title, details block, and reference link.
    Accepts both new ManualStep dicts and old plain-string format.
    """
    if not steps:
        return "<span style='color:#9ca3af;font-size:12px'>None — fully automated</span>"

    parts = []
    for step in steps:
        if isinstance(step, dict):
            title = step.get("title", "")
            details = step.get("details", "")
            ref = step.get("reference_url") or ""
        else:
            title, details, ref = str(step), "", ""

        details_html = (
            f'<div class="manual-step-details">{_esc(details)}</div>' if details else ""
        )
        ref_html = (
            f'<div class="manual-step-ref"><a href="{_esc(ref)}" target="_blank" '
            f'style="color:#3b82f6">📖 Reference documentation</a></div>'
            if ref else ""
        )
        parts.append(
            f'<div class="manual-step">'
            f'<div class="manual-step-title">{_esc(title)}</div>'
            f'{details_html}{ref_html}'
            f'</div>'
        )
    return "".join(parts)


def _build_release_summary(items: List[str]) -> str:
    """Render a blue summary box listing the key release highlights for a hop."""
    clean = [i for i in items if i and i.lower() != "none"]
    if not clean:
        return ""
    li_html = "".join(f"<li>{_esc(item)}</li>" for item in clean)
    return (
        '<div class="release-summary">'
        '<div class="release-summary-title">Release Highlights</div>'
        f'<ul>{li_html}</ul>'
        '</div>'
    )


def _build_pg_notice(notice: Optional[str]) -> str:
    """Render a PostgreSQL upgrade notice box for a hop card."""
    if not notice or not notice.strip():
        return ""

    # The notice text has sections separated by blank lines.
    # Each section's first line is the title, the rest is the body.
    sections_html = []
    for section in notice.strip().split("\n\n"):
        lines = [l.strip() for l in section.strip().splitlines() if l.strip()]
        if not lines:
            continue
        title = _esc(lines[0])
        body_lines = lines[1:]
        body_html = "<br>".join(_esc(l) for l in body_lines)
        sections_html.append(
            f'<div class="pg-section">'
            f'<div class="pg-section-title">{title}</div>'
            f'<div class="pg-section-body">{body_html}</div>'
            f'</div>'
        )

    if not sections_html:
        return ""

    return (
        '<div class="pg-notice">'
        '<div class="pg-notice-title">⚠ PostgreSQL Upgrade Notice</div>'
        + "".join(sections_html)
        + '</div>'
    )


def _build_steps_table(steps: List[Dict]) -> str:
    if not steps:
        return "<p style='color:#9ca3af'>No steps recorded.</p>"

    rows = []
    for s in steps:
        status = s.get("status", "unknown")
        css = {"success": "step-success", "failed": "step-failed",
               "skipped": "step-skipped", "warning": "step-warning"}.get(status, "")
        dur = s.get("duration_seconds")
        dur_str = f"{dur:.1f}s" if dur is not None else "—"
        ts = _fmt_dt(s.get("recorded_at", ""))
        notes = _esc(s.get("notes", ""))
        rows.append(f"""
        <tr>
          <td class="mono">{_esc(s.get("step",""))}</td>
          <td class="{css}">{status}</td>
          <td>{ts}</td>
          <td>{dur_str}</td>
          <td class="mono" style="color:#6b7280;font-size:11px">{_esc(s.get("sha256",""))}</td>
          <td style="color:#6b7280">{notes}</td>
        </tr>""")

    return f"""
<table>
  <thead>
    <tr>
      <th>Artifact</th>
      <th>Status</th>
      <th>Recorded At</th>
      <th>Duration</th>
      <th>SHA256 (short)</th>
      <th>Notes</th>
    </tr>
  </thead>
  <tbody>{"".join(rows)}</tbody>
</table>"""


def _build_list(title: str, items: List[str]) -> str:
    if not items:
        return ""
    li = "".join(f"<li>{_esc(item)}</li>" for item in items)
    return f"<h2>{title}</h2><ul class='list-items'>{li}</ul>"


def _load_evidence_preview(path: Path, is_text: bool = False) -> str:
    if not path.exists():
        return "<p style='color:#9ca3af;font-size:12px'>No evidence file found.</p>"
    try:
        content = path.read_text(encoding="utf-8")
        if not is_text:
            data = json.loads(content)
            content = json.dumps(data.get("data", data), indent=2)
        preview = content[:2000] + ("\n... [truncated]" if len(content) > 2000 else "")
        return f"<pre>{_esc(preview)}</pre>"
    except Exception as e:
        return f"<p style='color:#dc2626;font-size:12px'>Error reading file: {e}</p>"


def _esc(text: str) -> str:
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def _fmt_dt(iso: str) -> str:
    if not iso:
        return "—"
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        return dt.strftime("%Y-%m-%d %H:%M:%S UTC")
    except Exception:
        return iso


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")
