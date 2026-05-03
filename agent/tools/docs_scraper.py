"""
GitLab upgrade docs scraper.

Fetches the official GitLab upgrade path documentation and extracts
which versions are required stops (cannot be skipped).

Primary source: https://docs.gitlab.com/update/upgrade_paths/
"""
from __future__ import annotations

import logging
import re
from typing import Dict, List, Optional, Tuple

import httpx
from bs4 import BeautifulSoup, Tag

logger = logging.getLogger(__name__)

UPGRADE_DOCS_URL = "https://docs.gitlab.com/update/upgrade_paths/"
_TIMEOUT = 30

# ─────────────────────────────────────────────────────────────
# Known required stops — used as fallback if scraping fails.
# Source: https://docs.gitlab.com/update/upgrade_paths/
# Last updated: 2026-05
# ─────────────────────────────────────────────────────────────
KNOWN_REQUIRED_STOPS: List[str] = [
    # GitLab 14
    "14.0", "14.3", "14.9",
    # GitLab 15
    "15.0", "15.1", "15.4", "15.11",
    # GitLab 16
    "16.0", "16.1", "16.2", "16.3", "16.7", "16.11",
    # GitLab 17
    "17.1", "17.3", "17.5", "17.8", "17.11",
    # GitLab 18 (stops at x.2, x.5, x.8, x.11)
    "18.2", "18.5", "18.8", "18.11",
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
    Scrapes https://docs.gitlab.com/update/upgrade_paths/ to extract required stops.
    Falls back to KNOWN_REQUIRED_STOPS if scraping fails or yields too few results.

    The page uses two structures we parse:
      1. Tables with a "Required version" column (GitLab 15, 16, 17).
      2. Inline prose listing stops as `x.y` backtick tokens (GitLab 18+).

    Returns an ordered, deduplicated list of "major.minor" strings.
    """
    logger.info(f"[docs_scraper] Fetching upgrade paths: {UPGRADE_DOCS_URL}")
    try:
        resp = httpx.get(UPGRADE_DOCS_URL, timeout=_TIMEOUT, follow_redirects=True)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "lxml")
        stops: List[str] = []

        # ── Strategy 1: parse "Required version" tables ──────────
        # Each table on the page has a header row; the first <th> is "Required version".
        for table in soup.find_all("table"):
            headers = [th.get_text(strip=True).lower() for th in table.find_all("th")]
            if not headers or "required version" not in headers[0]:
                continue
            for row in table.find_all("tr")[1:]:  # skip header row
                cells = row.find_all("td")
                if not cells:
                    continue
                cell_text = cells[0].get_text(strip=True)
                # Cell text is like "17.11.7" or "17.3.7" — keep only major.minor
                m = re.match(r"(\d{1,2}\.\d{1,2})", cell_text)
                if m:
                    stops.append(m.group(1))

        # ── Strategy 2: inline backtick version lists ─────────────
        # GitLab 18 section says: "versions `18.2`, `18.5`, `18.8`, and `18.11`"
        for code in soup.find_all("code"):
            text = code.get_text(strip=True)
            if re.fullmatch(r"\d{1,2}\.\d{1,2}", text):
                stops.append(text)

        stops = list(dict.fromkeys(stops))  # deduplicate, preserve order

        # Require at least a handful of stops to consider scraping successful
        if len(stops) >= 5:
            logger.info(f"[docs_scraper] Scraped {len(stops)} required stops: {stops}")
            return stops

        logger.warning(
            f"[docs_scraper] Only found {len(stops)} stops from docs page — using known fallback list"
        )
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
    return [hop for hop, _ in _resolve_path_with_pg(current, target)]


def resolve_upgrade_path_with_pg_notices(current: str, target: str) -> List[Tuple[str, Optional[str]]]:
    """
    Like resolve_upgrade_path, but also returns the PostgreSQL upgrade notice for each hop.

    Returns a list of (version, pg_notice_or_None) tuples in upgrade order.
    Example:
        [('17.11.0', None), ('18.0.0', 'PostgreSQL 14 not supported...'), ('18.11.0', 'PG 17.7 upgrade...')]
    """
    return _resolve_path_with_pg(current, target)


def _resolve_path_with_pg(current: str, target: str) -> List[Tuple[str, Optional[str]]]:
    logger.info(f"[docs_scraper] Resolving upgrade path: {current} → {target} (source: {UPGRADE_DOCS_URL})")

    required_stops = fetch_required_stops_from_docs()
    required_stops = sorted(required_stops, key=lambda v: _parse_version(v))

    versions: List[str] = []
    cur_major, cur_minor, _ = _parse_version(current)
    tgt_major, tgt_minor, _ = _parse_version(target)

    for stop in required_stops:
        stop_major, stop_minor, _ = _parse_version(stop)
        if (stop_major, stop_minor) > (cur_major, cur_minor) and \
           (stop_major, stop_minor) < (tgt_major, tgt_minor):
            versions.append(_get_latest_patch_for_minor(stop_major, stop_minor))

    if not versions or _parse_version(versions[-1])[:2] != (tgt_major, tgt_minor):
        versions.append(target)

    logger.info(f"[docs_scraper] Upgrade path: {current} → {' → '.join(versions)}")

    # Fetch PG notices for all unique major versions in the path
    majors = {_parse_version(v)[0] for v in versions}
    pg_pages: Dict[int, BeautifulSoup] = {}
    for major in majors:
        soup = _fetch_version_changes_page(major)
        if soup:
            pg_pages[major] = soup

    result: List[Tuple[str, Optional[str]]] = []
    prev_major, prev_minor, _ = _parse_version(current)
    for ver in versions:
        major, minor, _ = _parse_version(ver)

        # Collect PG notices for every intermediate minor version between the
        # previous hop and this one. This catches notices like "Upgrade to 18.0"
        # when the hop actually lands on 18.2 (first required stop in 18.x).
        notices: List[str] = []
        if major == prev_major:
            scan_range = range(prev_minor + 1, minor + 1)
            for m in scan_range:
                n = _extract_pg_notice(pg_pages.get(major), major, m)
                if n:
                    notices.append(n)
        else:
            # Crossed a major boundary: scan from 0 of new major up to the target minor
            for m in range(0, minor + 1):
                n = _extract_pg_notice(pg_pages.get(major), major, m)
                if n:
                    notices.append(n)

        combined = "\n\n".join(notices) if notices else None
        result.append((ver, combined))
        prev_major, prev_minor = major, minor

    return result


# ─────────────────────────────────────────────────────────────
# PostgreSQL upgrade notice extraction
# ─────────────────────────────────────────────────────────────

_VERSION_CHANGES_URL = "https://docs.gitlab.com/update/versions/gitlab_{major}_changes"

# Per-major-version cache so we fetch each changes page at most once per run.
_pg_page_cache: Dict[int, Optional[BeautifulSoup]] = {}


def _fetch_version_changes_page(major: int) -> Optional[BeautifulSoup]:
    """Fetch and parse https://docs.gitlab.com/update/versions/gitlab_{major}_changes."""
    if major in _pg_page_cache:
        return _pg_page_cache[major]

    url = _VERSION_CHANGES_URL.format(major=major)
    logger.info(f"[docs_scraper] Fetching version changes page: {url}")
    try:
        resp = httpx.get(url, timeout=_TIMEOUT, follow_redirects=True)
        if resp.status_code == 200:
            soup = BeautifulSoup(resp.text, "lxml")
            _pg_page_cache[major] = soup
            return soup
        logger.warning(f"[docs_scraper] Version changes page returned {resp.status_code}: {url}")
    except Exception as e:
        logger.warning(f"[docs_scraper] Could not fetch version changes page for {major}: {e}")

    _pg_page_cache[major] = None
    return None


def _extract_pg_notice(soup: Optional[BeautifulSoup], major: int, minor: int) -> Optional[str]:
    """
    Extract PostgreSQL upgrade notices affecting the given major.minor version
    from the pre-parsed gitlab_{major}_changes page.

    On the changes pages, PostgreSQL notices appear as standalone <h3> headings
    whose title contains "postgresql". Each heading is immediately followed by a
    <ul> that lists "Affected versions: X.Y.Z". We match that against the target
    major.minor and collect the body paragraphs of matching sections.
    """
    if soup is None:
        return None

    pg_pattern = re.compile(r"postgresql|pg.upgrade|pg-upgrade", re.IGNORECASE)
    # Match "18.0", "18.0.0", "18.0.1", etc. in affected-versions text
    version_pattern = re.compile(
        rf"\b{re.escape(str(major))}\.{re.escape(str(minor))}(?:\.\d+)?\b"
    )

    notices: List[str] = []

    for heading in soup.find_all(re.compile(r"^h[2-4]$")):
        heading_text = heading.get_text(strip=True)
        if not pg_pattern.search(heading_text):
            continue

        # Collect the body of this section until the next heading of same/higher level
        heading_level = int(heading.name[1])
        body_tags: List[Tag] = []
        for sibling in heading.next_siblings:
            if not isinstance(sibling, Tag):
                continue
            if re.match(r"^h[1-4]$", sibling.name) and int(sibling.name[1]) <= heading_level:
                break
            body_tags.append(sibling)

        if not body_tags:
            continue

        # Check if the affected versions (in the first <ul>) include our target
        affected_text = body_tags[0].get_text(separator=" ", strip=True) if body_tags else ""
        if not version_pattern.search(affected_text):
            continue

        # Build the notice: heading + all body paragraphs
        parts = [heading_text]
        for tag in body_tags:
            text = tag.get_text(separator=" ", strip=True)
            text = re.sub(r"\s{2,}", " ", text).strip()
            if text and text not in parts:
                parts.append(text)

        notices.append("\n".join(parts))

    if notices:
        notice = "\n\n".join(notices)
        logger.info(f"[docs_scraper] Found PG notice for {major}.{minor}: {notice[:80]}...")
        return notice

    return None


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
