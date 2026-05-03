"""
Release notes parser — fetches GitLab release notes for a specific version
and uses an LLM to extract structured information:
  - Breaking changes
  - Required manual steps
  - Deprecated configs
  - Risk assessment
"""
from __future__ import annotations

import logging
import re
from typing import Dict, List, Optional, Tuple

import httpx
from bs4 import BeautifulSoup
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage

logger = logging.getLogger(__name__)

_TIMEOUT = 30
_MAX_CONTENT_CHARS = 12_000  # Trim release notes to avoid exceeding context window


# ─────────────────────────────────────────────────────────────
# Fetch release notes
# ─────────────────────────────────────────────────────────────

def fetch_release_notes(version: str) -> str:
    """
    Fetches release notes text for a given GitLab version.
    Tries GitLab.com API first, then falls back to the blog post.
    Returns plain text content (trimmed).
    """
    logger.info(f"[release_parser] Fetching release notes for v{version}")

    text = _fetch_from_gitlab_api(version)
    if not text:
        text = _fetch_from_blog(version)
    if not text:
        logger.warning(f"[release_parser] No release notes found for v{version}")
        return f"[No release notes found for GitLab {version}]"

    # Trim to avoid LLM context overflow
    if len(text) > _MAX_CONTENT_CHARS:
        text = text[:_MAX_CONTENT_CHARS] + "\n\n[...truncated...]"

    return text


def _fetch_from_gitlab_api(version: str) -> Optional[str]:
    """Fetch from GitLab.com releases API."""
    tag = f"v{version}"
    url = f"https://gitlab.com/api/v4/projects/gitlab-org%2Fgitlab/releases/{tag}"
    try:
        resp = httpx.get(url, timeout=_TIMEOUT)
        if resp.status_code == 200:
            data = resp.json()
            description = data.get("description", "")
            if description:
                logger.info(f"[release_parser] Got notes from API for {version} ({len(description)} chars)")
                return description
    except Exception as e:
        logger.debug(f"[release_parser] API fetch failed for {version}: {e}")
    return None


def _fetch_from_blog(version: str) -> Optional[str]:
    """Fetch the GitLab release post from docs.gitlab.com (current location for all versions)."""
    major, minor, _ = _parse_version(version)
    # GitLab moved all release notes to docs.gitlab.com.
    # URL pattern: https://docs.gitlab.com/releases/{major}/gitlab-{major}-{minor}-released/
    candidates = [
        f"https://docs.gitlab.com/releases/{major}/gitlab-{major}-{minor}-released/",
        # Legacy about.gitlab.com as last-resort fallback for very old versions.
        f"https://about.gitlab.com/releases/{major}.{minor}/",
    ]
    for url in candidates:
        try:
            resp = httpx.get(url, timeout=_TIMEOUT, follow_redirects=True)
            if resp.status_code == 200:
                soup = BeautifulSoup(resp.text, "lxml")
                text = soup.get_text(separator="\n")
                logger.info(f"[release_parser] Got release notes for {version} from {url} ({len(text)} chars)")
                return text
        except Exception as e:
            logger.debug(f"[release_parser] Fetch failed for {url}: {e}")
    return None


# ─────────────────────────────────────────────────────────────
# LLM extraction
# ─────────────────────────────────────────────────────────────

_SYSTEM_PROMPT = """\
You are a GitLab upgrade specialist. Your task is to analyze GitLab release notes
and extract structured information that a system administrator needs before upgrading.

Be precise. Only include items that are genuinely relevant to an upgrade.
Do NOT invent information not present in the text.
"""

_EXTRACT_PROMPT = """\
Analyze the following GitLab {version} release notes and extract:

1. BREAKING_CHANGES: Features, APIs, or behaviors removed or fundamentally changed.
   Include only changes that could break an existing installation.

2. MANUAL_STEPS: Steps that a system administrator MUST perform manually
   (cannot be automated). For EACH step use this exact block format:

   STEP:
     TITLE: <one-line description>
     DETAILS: <step-by-step instructions with exact commands, rake tasks, or config changes>
     REFERENCE: <URL to official GitLab docs, or "none">

   Example:
   STEP:
     TITLE: Enable metadata database for container registry
     DETAILS: Run the following rake task on the GitLab server:
       sudo gitlab-rake gitlab:container_registry:migrate:enable_metadata_database
       Verify with: sudo gitlab-rake gitlab:container_registry:migrate:status
     REFERENCE: https://docs.gitlab.com/ee/administration/packages/container_registry_metadata_database.html

3. DEPRECATED_CONFIGS: gitlab.rb configuration keys that are deprecated or removed
   in this version.

4. RISK_LEVEL: Overall risk for upgrading to this version. Choose ONE: low / medium / high
   - high: multiple breaking changes, required manual steps, or known data migration issues
   - medium: some breaking changes or config changes needed
   - low: bug fixes and minor improvements only

5. RELEASE_SUMMARY: 3–7 bullet points of the most important changes in this release
   that a system administrator should be aware of. Focus on: security fixes, performance
   improvements, new admin/config options, database migrations with significant impact,
   and notable feature changes. Do NOT repeat items from BREAKING_CHANGES or MANUAL_STEPS.

6. NOTES: Any other critical information an admin should know before this upgrade.

Format your response EXACTLY as:
BREAKING_CHANGES:
- <item>
- <item>

MANUAL_STEPS:
STEP:
  TITLE: <title>
  DETAILS: <details>
  REFERENCE: <url or none>

DEPRECATED_CONFIGS:
- <item>
- <item>

RISK_LEVEL: <low|medium|high>

RELEASE_SUMMARY:
- <item>
- <item>

NOTES: <text>

If a section has no items, write "None" on the next line.

Release notes:
---
{release_notes}
---
"""


def extract_upgrade_info(
    version: str,
    release_notes: str,
    llm: BaseChatModel,
) -> Dict:
    """
    Uses the LLM to extract structured upgrade information from release notes.
    Returns a dict with keys: breaking_changes, manual_steps, deprecated_configs,
    risk_level, notes.
    """
    logger.info(f"[release_parser] Extracting upgrade info for v{version} with LLM")

    prompt = _EXTRACT_PROMPT.format(version=version, release_notes=release_notes)
    messages = [
        SystemMessage(content=_SYSTEM_PROMPT),
        HumanMessage(content=prompt),
    ]

    response = llm.invoke(messages)
    raw_text: str = response.content

    return _parse_llm_response(raw_text)


def _parse_llm_response(text: str) -> Dict:
    """Parse the structured LLM response into a Python dict."""
    result = {
        "breaking_changes": [],
        "manual_steps": [],
        "deprecated_configs": [],
        "risk_level": "low",
        "release_summary": [],
        "notes": "",
    }

    list_sections = {
        "breaking_changes": r"BREAKING_CHANGES:\n(.*?)(?=\nMANUAL_STEPS:|$)",
        "deprecated_configs": r"DEPRECATED_CONFIGS:\n(.*?)(?=\nRISK_LEVEL:|$)",
        "release_summary": r"RELEASE_SUMMARY:\n(.*?)(?=\nNOTES:|$)",
    }
    for key, pattern in list_sections.items():
        match = re.search(pattern, text, re.DOTALL | re.IGNORECASE)
        if match:
            items = [
                line.lstrip("- •*").strip()
                for line in match.group(1).strip().splitlines()
                if line.strip() and line.strip().lower() != "none"
            ]
            result[key] = items

    # Risk level
    m = re.search(r"RISK_LEVEL:\s*(\w+)", text, re.IGNORECASE)
    if m:
        risk = m.group(1).lower().strip()
        result["risk_level"] = risk if risk in ("low", "medium", "high") else "medium"

    # Notes
    m = re.search(r"NOTES:\s*(.*?)$", text, re.DOTALL | re.IGNORECASE)
    if m:
        val = m.group(1).strip()
        result["notes"] = val if val.lower() != "none" else ""

    # Manual steps — parse STEP: blocks; fall back to plain bullet list
    result["manual_steps"] = _parse_manual_steps(text)

    return result


def _parse_manual_steps(text: str) -> list:
    """
    Parse MANUAL_STEPS section into a list of ManualStep-compatible dicts.
    Handles both the structured STEP: block format and the old plain bullet list.
    """
    # Extract the MANUAL_STEPS section
    section_match = re.search(
        r"MANUAL_STEPS:\n(.*?)(?=\nDEPRECATED_CONFIGS:|\nRISK_LEVEL:|$)",
        text, re.DOTALL | re.IGNORECASE,
    )
    if not section_match:
        return []

    section = section_match.group(1)

    # ── Structured STEP: block format ───────────────────────────
    step_blocks = re.split(r"\n(?=STEP:)", section.strip(), flags=re.IGNORECASE)
    structured = []
    for block in step_blocks:
        if not re.match(r"STEP:", block.strip(), re.IGNORECASE):
            continue
        title_m = re.search(r"TITLE:\s*(.+)", block, re.IGNORECASE)
        details_m = re.search(r"DETAILS:\s*(.*?)(?=\n\s*REFERENCE:|\Z)", block, re.DOTALL | re.IGNORECASE)
        ref_m = re.search(r"REFERENCE:\s*(.+)", block, re.IGNORECASE)

        title = title_m.group(1).strip() if title_m else ""
        details = details_m.group(1).strip() if details_m else ""
        ref = ref_m.group(1).strip() if ref_m else ""
        ref_url = ref if ref and ref.lower() not in ("none", "n/a", "-", "") else None

        if title:
            structured.append({
                "title": title,
                "details": details,
                "reference_url": ref_url,
            })

    if structured:
        return structured

    # ── Fallback: plain bullet list (old format) ─────────────────
    plain = [
        line.lstrip("- •*").strip()
        for line in section.splitlines()
        if line.strip() and line.strip().lower() != "none"
    ]
    return [{"title": item, "details": "", "reference_url": None} for item in plain]


# ─────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────

def _parse_version(v: str) -> Tuple[int, int, int]:
    parts = v.strip().split(".")
    try:
        return int(parts[0]), int(parts[1] if len(parts) > 1 else 0), int(parts[2] if len(parts) > 2 else 0)
    except (ValueError, IndexError):
        return 0, 0, 0


def get_release_url(version: str) -> str:
    """Returns the canonical URL for a GitLab release post."""
    major, minor, _ = _parse_version(version)
    return f"https://docs.gitlab.com/releases/{major}/gitlab-{major}-{minor}-released/"
