"""
GitLab upgrade docs scraper.

Fetches the official GitLab upgrade path documentation and extracts
which versions are required stops (cannot be skipped).

Primary source: https://docs.gitlab.com/ee/update/
"""
from __future__ import annotations

import logging
import re
from typing import List, Tuple

import httpx
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

UPGRADE_DOCS_URL = "https://docs.gitlab.com/ee/update/"
_TIMEOUT = 30

# ─────────────────────────────────────────────────────────────
# Known required stops — used as fallback if scraping fails.
# Based on GitLab official upgrade path docs (updated 2025).
# Always verify against: https://docs.gitlab.com/ee/update/
# ─────────────────────────────────────────────────────────────
KNOWN_REQUIRED_STOPS: List[str] = [
    "14.0",
    "14.3",
    "14.9",
    "15.0",
    "15.1",
    "15.4",
    "15.11",
    "16.0",
    "16.1",
    "16.3",
    "16.7",
    "16.11",
    "17.3",
    "17.5",
]


def _parse_version(v: str) -> Tuple[int, int, int]:
    """Parse '16.11.3' into (16, 11, 3). Missing patch defaults to 0."""
    parts = v.strip().split(".")
    try:
        major = int(parts[0]) if len(parts) > 0 else 0
        minor = int(parts[1]) if len(parts) > 1 else 0
        patch = int(parts[2]) if len(parts) > 2 else 0
        return major, minor, patch
    except ValueError:
        return 0, 0, 0


def _version_gte(v: str, reference: str) -> bool:
    return _parse_version(v) >= _parse_version(reference)


def _version_lte(v: str, reference: str) -> bool:
    return _parse_version(v) <= _parse_version(reference)


def fetch_required_stops_from_docs() -> List[str]:
    """
    Scrapes https://docs.gitlab.com/ee/update/ to extract required version stops.
    Falls back to KNOWN_REQUIRED_STOPS if scraping fails.
    Returns a list of version strings like ['15.0', '15.11', '16.0', ...].
    """
    logger.info(f"[docs_scraper] Fetching upgrade docs: {UPGRADE_DOCS_URL}")
    try:
        resp = httpx.get(UPGRADE_DOCS_URL, timeout=_TIMEOUT, follow_redirects=True)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "lxml")

        stops: List[str] = []

        # Look for version numbers near keywords that indicate required stops
        page_text = soup.get_text(separator="\n")
        # Pattern: version numbers in context of "required" / "must" / "stop"
        for line in page_text.splitlines():
            line_lower = line.lower()
            if any(kw in line_lower for kw in ["required", "must stop", "mandatory", "cannot skip"]):
                # Extract version patterns like 14.3, 16.11, etc.
                found = re.findall(r"\b(\d{1,2}\.\d{1,2})\b", line)
                stops.extend(found)

        stops = list(dict.fromkeys(stops))  # deduplicate, preserve order
        if stops:
            logger.info(f"[docs_scraper] Found {len(stops)} required stops from docs: {stops}")
            return stops

        logger.warning("[docs_scraper] Could not extract stops from docs — using known fallback list")
        return KNOWN_REQUIRED_STOPS

    except Exception as e:
        logger.warning(f"[docs_scraper] Scraping failed ({e}) — using known fallback list")
        return KNOWN_REQUIRED_STOPS


def resolve_upgrade_path(current: str, target: str) -> List[str]:
    """
    Resolves the ordered list of versions to upgrade through, including
    all required stops between current and target.

    Returns an ordered list of target versions for each hop.
    Example: ['16.0.8', '16.11.5', '17.3.1', '17.10.1']
    """
    logger.info(f"[docs_scraper] Resolving upgrade path: {current} → {target}")

    required_stops = fetch_required_stops_from_docs()

    path: List[str] = []
    cur_major, cur_minor, _ = _parse_version(current)
    tgt_major, tgt_minor, _ = _parse_version(target)

    for stop in required_stops:
        stop_major, stop_minor, _ = _parse_version(stop)

        # Include stops that are strictly between current and target
        if (stop_major, stop_minor) > (cur_major, cur_minor) and \
           (stop_major, stop_minor) < (tgt_major, tgt_minor):
            # Use the latest known patch for this stop
            latest_patch = _get_latest_patch_for_minor(stop_major, stop_minor)
            path.append(latest_patch)

    # Always end with the actual target
    if not path or _parse_version(path[-1])[:2] != (tgt_major, tgt_minor):
        path.append(target)

    logger.info(f"[docs_scraper] Upgrade path: {current} → {' → '.join(path)}")
    return path


def _get_latest_patch_for_minor(major: int, minor: int) -> str:
    """
    Fetch the latest stable patch version for a given major.minor from GitLab API.
    Falls back to .0 if unreachable.
    """
    try:
        resp = httpx.get(
            "https://gitlab.com/api/v4/projects/gitlab-org%2Fgitlab/releases",
            params={"per_page": 100},
            timeout=30,
        )
        resp.raise_for_status()
        releases = resp.json()

        candidates: List[Tuple[int, str]] = []
        for r in releases:
            tag: str = r.get("tag_name", "").lstrip("v")
            parts = tag.split(".")
            if len(parts) == 3:
                try:
                    rmaj, rmin, rpatch = int(parts[0]), int(parts[1]), int(parts[2])
                    if rmaj == major and rmin == minor:
                        candidates.append((rpatch, tag))
                except ValueError:
                    continue

        if candidates:
            candidates.sort(key=lambda x: x[0], reverse=True)
            return candidates[0][1]
    except Exception as e:
        logger.warning(f"[docs_scraper] Could not fetch patch for {major}.{minor}: {e}")

    return f"{major}.{minor}.0"
