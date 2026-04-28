"""
GitLab API tools — read live data from your self-hosted GitLab instance.
"""
from __future__ import annotations

import os
import logging
from typing import Any, Dict

import httpx

logger = logging.getLogger(__name__)

_TIMEOUT = 15


def _headers() -> Dict[str, str]:
    token = os.getenv("GITLAB_TOKEN", "")
    return {"PRIVATE-TOKEN": token} if token else {}


def _base_url() -> str:
    host = os.getenv("GITLAB_HOST", "").rstrip("/")
    if not host:
        raise EnvironmentError("GITLAB_HOST is not set in your .env file.")
    return f"{host}/api/v4"


# ─────────────────────────────────────────────────────────────
# Tool functions (called directly by the agent orchestrator)
# ─────────────────────────────────────────────────────────────

def get_current_version() -> str:
    """
    Returns the current GitLab version installed on your instance.
    Example return value: '16.11.3'
    """
    url = f"{_base_url()}/version"
    logger.info(f"[gitlab_api] GET {url}")
    try:
        resp = httpx.get(url, headers=_headers(), timeout=_TIMEOUT, verify=False)
        resp.raise_for_status()
        data = resp.json()
        version: str = data["version"]
        # Strip edition suffix if present: '16.11.3-ee' → '16.11.3'
        version = version.split("-")[0]
        logger.info(f"[gitlab_api] Current version: {version}")
        return version
    except httpx.HTTPStatusError as e:
        raise RuntimeError(f"GitLab API error: {e.response.status_code} — {e.response.text}")
    except Exception as e:
        raise RuntimeError(f"Could not reach GitLab at {_base_url()}: {e}")


def get_instance_health() -> Dict[str, Any]:
    """
    Returns a health summary of the GitLab instance.
    Includes: version, liveness, readiness status.
    """
    base = os.getenv("GITLAB_HOST", "").rstrip("/")
    results: Dict[str, Any] = {}

    for endpoint in ["-/liveness", "-/readiness"]:
        url = f"{base}/{endpoint}"
        try:
            resp = httpx.get(url, timeout=_TIMEOUT, verify=False)
            results[endpoint] = {"status": resp.status_code, "ok": resp.status_code == 200}
        except Exception as e:
            results[endpoint] = {"status": "unreachable", "ok": False, "error": str(e)}

    results["version"] = get_current_version()
    return results


def count_running_pipelines() -> int:
    """
    Returns how many CI/CD pipelines are currently running across all projects.
    Used in pre-flight checks to warn if too many pipelines are active.
    """
    url = f"{_base_url()}/pipelines?status=running&per_page=100"
    try:
        resp = httpx.get(url, headers=_headers(), timeout=_TIMEOUT, verify=False)
        resp.raise_for_status()
        return len(resp.json())
    except Exception as e:
        logger.warning(f"[gitlab_api] Could not count running pipelines: {e}")
        return -1


def get_latest_stable_version() -> str:
    """
    Fetches the latest stable GitLab CE version from the official GitLab.com releases API.
    Returns a version string like '17.10.1'.
    """
    url = "https://gitlab.com/api/v4/projects/gitlab-org%2Fgitlab/releases"
    logger.info("[gitlab_api] Fetching latest stable version from gitlab.com")
    try:
        resp = httpx.get(url, params={"per_page": 5}, timeout=30)
        resp.raise_for_status()
        releases = resp.json()
        for release in releases:
            tag: str = release.get("tag_name", "")
            # Filter to stable CE releases: 'v17.10.1' format
            if tag.startswith("v") and tag.count(".") == 2:
                version = tag.lstrip("v")
                logger.info(f"[gitlab_api] Latest stable: {version}")
                return version
        raise RuntimeError("Could not find a stable release tag.")
    except Exception as e:
        raise RuntimeError(f"Failed to fetch latest version from gitlab.com: {e}")
