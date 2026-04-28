#!/usr/bin/env python3
"""
Health Check — calls GitLab API and liveness endpoints.
Used both standalone (by Jenkins) and inline by 03_upgrade_hop.py.

Jenkins usage:
    python scripts/04_health_check.py --evidence-dir evidence/RUN_ID --output results.json
"""
from __future__ import annotations

import json
import logging
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

import httpx
import typer
from dotenv import load_dotenv

load_dotenv()
sys.path.insert(0, str(Path(__file__).parent.parent))

app = typer.Typer(add_completion=False)
logger = logging.getLogger(__name__)

_TIMEOUT = 15


@app.command()
def main(
    evidence_dir: str = typer.Option(..., "--evidence-dir", "-e"),
    output: Optional[str] = typer.Option(None, "--output", "-o",
        help="Override output path (defaults to evidence_dir/10_health_check.json)"),
    retries: int = typer.Option(3, "--retries", help="Retry count for failed checks"),
    log_level: str = typer.Option("INFO", "--log-level"),
) -> None:
    logging.basicConfig(level=getattr(logging, log_level.upper(), logging.INFO),
                        format="%(asctime)s [%(levelname)s] %(message)s")

    ev_dir = Path(evidence_dir)
    ev_dir.mkdir(parents=True, exist_ok=True)

    gitlab_host = os.getenv("GITLAB_HOST", "").rstrip("/")
    gitlab_token = os.getenv("GITLAB_TOKEN", "")
    headers = {"PRIVATE-TOKEN": gitlab_token} if gitlab_token else {}

    checks = _run_all_checks(gitlab_host, headers, retries)

    overall = "success" if all(c["passed"] for c in checks if c["critical"]) else "failed"
    summary = {
        "overall_status": overall,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "gitlab_host": gitlab_host,
        "total_checks": len(checks),
        "passed": sum(1 for c in checks if c["passed"]),
        "failed": sum(1 for c in checks if not c["passed"]),
        "checks": checks,
    }

    out_path = Path(output) if output else ev_dir / "10_health_check.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    # Human-readable log
    log_lines = [f"Health Check — {summary['checked_at']}", f"Host: {gitlab_host}", ""]
    for c in checks:
        icon = "PASS" if c["passed"] else ("FAIL" if c["critical"] else "WARN")
        log_lines.append(f"[{icon}] {c['name']}: {c['message']} ({c['response_ms']}ms)")

    (out_path.with_suffix(".log")).write_text("\n".join(log_lines), encoding="utf-8")

    print(f"Health check: {summary['passed']}/{len(checks)} passed — {overall}")
    print(f"Evidence: {out_path.resolve()}")

    if overall == "failed":
        raise typer.Exit(code=1)


def _run_all_checks(host: str, headers: dict, retries: int) -> List[Dict]:
    checks = []

    # 1. Liveness
    checks.append(_http_check(
        name="Liveness endpoint",
        url=f"{host}/-/liveness",
        headers={},
        expected_status=200,
        critical=True,
        retries=retries,
    ))

    # 2. Readiness
    checks.append(_http_check(
        name="Readiness endpoint",
        url=f"{host}/-/readiness",
        headers={},
        expected_status=200,
        critical=True,
        retries=retries,
    ))

    # 3. Web UI
    checks.append(_http_check(
        name="Web UI (sign-in page)",
        url=f"{host}/users/sign_in",
        headers={},
        expected_status=200,
        critical=True,
        retries=retries,
    ))

    # 4. API version endpoint
    version_check = _http_check(
        name="API version endpoint",
        url=f"{host}/api/v4/version",
        headers=headers,
        expected_status=200,
        critical=True,
        retries=retries,
    )
    # Extract version from response
    if version_check["passed"] and version_check.get("response_body"):
        try:
            body = json.loads(version_check["response_body"])
            version_check["gitlab_version"] = body.get("version", "unknown")
        except Exception:
            pass
    checks.append(version_check)

    # 5. API projects (auth check)
    checks.append(_http_check(
        name="API authentication",
        url=f"{host}/api/v4/projects?per_page=1",
        headers=headers,
        expected_status=200,
        critical=bool(headers),
        retries=retries,
    ))

    # 6. Metrics endpoint (Prometheus)
    checks.append(_http_check(
        name="Prometheus metrics",
        url=f"{host}/-/metrics",
        headers=headers,
        expected_status=200,
        critical=False,
        retries=1,
    ))

    return checks


def _http_check(
    name: str,
    url: str,
    headers: dict,
    expected_status: int,
    critical: bool,
    retries: int = 1,
) -> Dict:
    last_error = ""
    for attempt in range(1, retries + 1):
        t0 = time.monotonic()
        try:
            resp = httpx.get(url, headers=headers, timeout=_TIMEOUT, verify=False,
                             follow_redirects=True)
            ms = int((time.monotonic() - t0) * 1000)
            passed = resp.status_code == expected_status
            body = resp.text[:500] if len(resp.text) < 500 else resp.text[:500] + "..."
            return {
                "name": name,
                "url": url,
                "critical": critical,
                "passed": passed,
                "http_status": resp.status_code,
                "expected_status": expected_status,
                "response_ms": ms,
                "response_body": body if not passed else "",
                "message": f"HTTP {resp.status_code}" + ("" if passed else f" (expected {expected_status})"),
                "attempt": attempt,
                "checked_at": datetime.now(timezone.utc).isoformat(),
            }
        except Exception as e:
            last_error = str(e)
            ms = int((time.monotonic() - t0) * 1000)
            if attempt < retries:
                time.sleep(5)

    return {
        "name": name,
        "url": url,
        "critical": critical,
        "passed": False,
        "http_status": 0,
        "expected_status": expected_status,
        "response_ms": 0,
        "response_body": "",
        "message": f"Connection failed: {last_error[:100]}",
        "attempt": retries,
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }


if __name__ == "__main__":
    app()
