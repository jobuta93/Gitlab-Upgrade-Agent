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
    """Construct and fetch the GitLab blog release post URL."""
    # Try to find the release post via a search
    major, minor, _ = _parse_version(version)
    search_url = (
        f"https://about.gitlab.com/releases/{major}.{minor}/"
    )
    try:
        resp = httpx.get(search_url, timeout=_TIMEOUT, follow_redirects=True)
        if resp.status_code == 200:
            soup = BeautifulSoup(resp.text, "lxml")
            text = soup.get_text(separator="\n")
            logger.info(f"[release_parser] Got blog text for {version} ({len(text)} chars)")
            return text
    except Exception as e:
        logger.debug(f"[release_parser] Blog fetch failed for {version}: {e}")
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
   (cannot be automated). Examples: rake tasks to run before/after upgrade,
   database migrations requiring manual intervention, config file changes required.

3. DEPRECATED_CONFIGS: gitlab.rb configuration keys that are deprecated or removed
   in this version.

4. RISK_LEVEL: Overall risk for upgrading to this version. Choose ONE: low / medium / high
   - high: multiple breaking changes, required manual steps, or known data migration issues
   - medium: some breaking changes or config changes needed
   - low: bug fixes and minor improvements only

5. NOTES: Any other critical information an admin should know before this upgrade.

Format your response EXACTLY as:
BREAKING_CHANGES:
- <item>
- <item>

MANUAL_STEPS:
- <item>
- <item>

DEPRECATED_CONFIGS:
- <item>
- <item>

RISK_LEVEL: <low|medium|high>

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
        "notes": "",
    }

    sections = {
        "breaking_changes": r"BREAKING_CHANGES:\n(.*?)(?=\nMANUAL_STEPS:|$)",
        "manual_steps": r"MANUAL_STEPS:\n(.*?)(?=\nDEPRECATED_CONFIGS:|$)",
        "deprecated_configs": r"DEPRECATED_CONFIGS:\n(.*?)(?=\nRISK_LEVEL:|$)",
        "risk_level": r"RISK_LEVEL:\s*(\w+)",
        "notes": r"NOTES:\s*(.*?)$",
    }

    for key, pattern in sections.items():
        match = re.search(pattern, text, re.DOTALL | re.IGNORECASE)
        if not match:
            continue

        value = match.group(1).strip()

        if key == "risk_level":
            risk = value.lower().strip()
            result["risk_level"] = risk if risk in ("low", "medium", "high") else "medium"
        elif key == "notes":
            result["notes"] = value if value.lower() != "none" else ""
        else:
            items = [
                line.lstrip("- •*").strip()
                for line in value.splitlines()
                if line.strip() and line.strip().lower() != "none"
            ]
            result[key] = items

    return result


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
    """Returns the expected URL for a GitLab release blog post."""
    major, minor, _ = _parse_version(version)
    return f"https://about.gitlab.com/releases/{major}.{minor}/"
