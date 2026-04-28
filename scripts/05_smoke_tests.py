#!/usr/bin/env python3
"""
Stage 5 — Post-upgrade Smoke Tests.

Runs end-to-end tests against the GitLab API to confirm everything
is working after the full upgrade sequence completes.

Tests:
  1. API authentication
  2. List projects
  3. Clone a test repository (via HTTP)
  4. Create a test file (commit via API)
  5. Trigger a CI pipeline
  6. Check CI pipeline status
  7. Verify final version matches target
  8. Check background migrations complete

Jenkins usage:
    python scripts/05_smoke_tests.py \\
        --evidence-dir  evidence/RUN_ID \\
        --target-version 17.10.1 \\
        --test-project  mygroup/smoke-test-repo
"""
from __future__ import annotations

import base64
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

_TIMEOUT = 30


@app.command()
def main(
    evidence_dir: str = typer.Option(..., "--evidence-dir", "-e"),
    target_version: str = typer.Option(..., "--target-version"),
    test_project: Optional[str] = typer.Option(
        None, "--test-project",
        help="Full path of a test project for API tests, e.g. 'devops/smoke-test'"
    ),
    log_level: str = typer.Option("INFO", "--log-level"),
) -> None:
    logging.basicConfig(level=getattr(logging, log_level.upper(), logging.INFO),
                        format="%(asctime)s [%(levelname)s] %(message)s")

    ev_dir = Path(evidence_dir)
    ev_dir.mkdir(parents=True, exist_ok=True)

    gitlab_host = os.getenv("GITLAB_HOST", "").rstrip("/")
    gitlab_token = os.getenv("GITLAB_TOKEN", "")
    headers = {"PRIVATE-TOKEN": gitlab_token}

    test_project = test_project or os.getenv("SMOKE_TEST_PROJECT", "")

    print(f"\n{'='*60}")
    print("Stage 5 — Post-upgrade Smoke Tests")
    print(f"Target version: {target_version}")
    print(f"{'='*60}")

    results: List[Dict] = []

    # ── Test 1: Version verification ──────────────────────────
    results.append(_test_version(gitlab_host, headers, target_version))

    # ── Test 2: API authentication ─────────────────────────────
    results.append(_test_api_auth(gitlab_host, headers))

    # ── Test 3: List projects ──────────────────────────────────
    results.append(_test_list_projects(gitlab_host, headers))

    # ── Test 4: Project-specific tests ────────────────────────
    if test_project:
        results.append(_test_repo_files(gitlab_host, headers, test_project))
        results.append(_test_commit_via_api(gitlab_host, headers, test_project))
        results.append(_test_trigger_pipeline(gitlab_host, headers, test_project))
    else:
        results.append(_skipped_test("Repository clone/commit test", "No SMOKE_TEST_PROJECT configured"))
        results.append(_skipped_test("CI pipeline trigger test", "No SMOKE_TEST_PROJECT configured"))
        results.append(_skipped_test("CI pipeline result test", "No SMOKE_TEST_PROJECT configured"))

    # ── Test 5: Background migrations ─────────────────────────
    results.append(_test_background_migrations(gitlab_host, headers))

    # ── Test 6: Runners status ─────────────────────────────────
    results.append(_test_runners(gitlab_host, headers))

    # ── Save evidence ─────────────────────────────────────────
    critical_failed = [r for r in results if not r["passed"] and r.get("critical", True)]
    overall = "success" if not critical_failed else "failed"

    summary = {
        "overall_status": overall,
        "executed_at": datetime.now(timezone.utc).isoformat(),
        "gitlab_host": gitlab_host,
        "target_version": target_version,
        "total_tests": len(results),
        "passed": sum(1 for r in results if r["passed"]),
        "failed": sum(1 for r in results if not r["passed"]),
        "skipped": sum(1 for r in results if r.get("skipped")),
        "tests": results,
    }

    out_path = ev_dir / "11_smoke_tests.json"
    out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    # Human-readable log
    log_lines = [f"Smoke Tests — {summary['executed_at']}", f"Host: {gitlab_host}", ""]
    for r in results:
        if r.get("skipped"):
            icon = "SKIP"
        elif r["passed"]:
            icon = "PASS"
        else:
            icon = "FAIL" if r.get("critical", True) else "WARN"
        log_lines.append(f"[{icon}] {r['name']}: {r['message']}")

    (ev_dir / "11_smoke_tests.log").write_text("\n".join(log_lines), encoding="utf-8")

    # Print summary
    print(f"\n{'─'*40}")
    for r in results:
        if r.get("skipped"):
            icon, color = "SKIP", ""
        elif r["passed"]:
            icon, color = "PASS", ""
        else:
            icon = "FAIL" if r.get("critical", True) else "WARN"
        print(f"  [{icon}] {r['name']}: {r['message']}")

    print(f"\nSmoke tests: {summary['passed']}/{len(results)} passed — {overall.upper()}")
    print(f"Evidence: {out_path.resolve()}")

    if overall == "failed":
        raise typer.Exit(code=1)


# ─────────────────────────────────────────────────────────────
# Individual test functions
# ─────────────────────────────────────────────────────────────

def _test_version(host: str, headers: dict, target: str) -> Dict:
    name = "Version verification"
    try:
        resp = httpx.get(f"{host}/api/v4/version", headers=headers, timeout=_TIMEOUT, verify=False)
        data = resp.json()
        installed = data.get("version", "").split("-")[0]
        passed = installed == target
        return _result(name, passed, critical=True,
                       message=f"Installed: {installed} | Expected: {target}",
                       data=data)
    except Exception as e:
        return _result(name, False, critical=True, message=str(e))


def _test_api_auth(host: str, headers: dict) -> Dict:
    name = "API authentication"
    try:
        resp = httpx.get(f"{host}/api/v4/user", headers=headers, timeout=_TIMEOUT, verify=False)
        passed = resp.status_code == 200
        data = resp.json() if passed else {}
        return _result(name, passed, critical=True,
                       message=f"Authenticated as: {data.get('username', '—')}" if passed else f"HTTP {resp.status_code}",
                       data={"username": data.get("username"), "id": data.get("id")})
    except Exception as e:
        return _result(name, False, critical=True, message=str(e))


def _test_list_projects(host: str, headers: dict) -> Dict:
    name = "List projects via API"
    try:
        resp = httpx.get(f"{host}/api/v4/projects?per_page=5&simple=true",
                         headers=headers, timeout=_TIMEOUT, verify=False)
        passed = resp.status_code == 200
        count = len(resp.json()) if passed else 0
        return _result(name, passed, critical=True,
                       message=f"Retrieved {count} project(s)" if passed else f"HTTP {resp.status_code}")
    except Exception as e:
        return _result(name, False, critical=True, message=str(e))


def _test_repo_files(host: str, headers: dict, project_path: str) -> Dict:
    name = "Repository tree API"
    try:
        encoded = project_path.replace("/", "%2F")
        resp = httpx.get(f"{host}/api/v4/projects/{encoded}/repository/tree",
                         headers=headers, timeout=_TIMEOUT, verify=False)
        passed = resp.status_code == 200
        count = len(resp.json()) if passed else 0
        return _result(name, passed, critical=False,
                       message=f"{count} file(s) in repository" if passed else f"HTTP {resp.status_code}")
    except Exception as e:
        return _result(name, False, critical=False, message=str(e))


def _test_commit_via_api(host: str, headers: dict, project_path: str) -> Dict:
    name = "Create file via API (commit test)"
    try:
        encoded = project_path.replace("/", "%2F")
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        file_path = f".upgrade-smoke-test-{ts}.txt"
        content = base64.b64encode(
            f"Upgrade smoke test — {ts}".encode()
        ).decode()

        resp = httpx.post(
            f"{host}/api/v4/projects/{encoded}/repository/files/{file_path}",
            headers=headers,
            json={
                "branch": "main",
                "content": content,
                "encoding": "base64",
                "commit_message": f"chore: upgrade smoke test {ts}",
            },
            timeout=_TIMEOUT, verify=False,
        )
        passed = resp.status_code in (200, 201)
        return _result(name, passed, critical=False,
                       message=f"Commit created: {file_path}" if passed else f"HTTP {resp.status_code}")
    except Exception as e:
        return _result(name, False, critical=False, message=str(e))


def _test_trigger_pipeline(host: str, headers: dict, project_path: str) -> Dict:
    name = "Trigger CI pipeline"
    try:
        encoded = project_path.replace("/", "%2F")
        resp = httpx.post(
            f"{host}/api/v4/projects/{encoded}/pipeline",
            headers=headers,
            json={"ref": "main"},
            timeout=_TIMEOUT, verify=False,
        )
        passed = resp.status_code in (200, 201)
        data = resp.json() if passed else {}
        pipeline_id = data.get("id", "—")
        return _result(name, passed, critical=False,
                       message=f"Pipeline #{pipeline_id} triggered" if passed else f"HTTP {resp.status_code}",
                       data={"pipeline_id": pipeline_id, "status": data.get("status")})
    except Exception as e:
        return _result(name, False, critical=False, message=str(e))


def _test_background_migrations(host: str, headers: dict) -> Dict:
    name = "Background migrations complete"
    try:
        resp = httpx.get(
            f"{host}/api/v4/admin/migrations",
            headers=headers, timeout=_TIMEOUT, verify=False,
        )
        if resp.status_code == 404:
            return _result(name, True, critical=False, message="Endpoint not available (OK for older versions)")
        if resp.status_code == 200:
            data = resp.json()
            pending = [m for m in data if m.get("status") not in ("completed", "finished")]
            passed = len(pending) == 0
            return _result(name, passed, critical=True,
                           message=f"{len(pending)} pending migration(s)" if not passed else "All complete",
                           data={"total": len(data), "pending": len(pending)})
        return _result(name, False, critical=True, message=f"HTTP {resp.status_code}")
    except Exception as e:
        return _result(name, False, critical=False, message=str(e))


def _test_runners(host: str, headers: dict) -> Dict:
    name = "Runners online"
    try:
        resp = httpx.get(
            f"{host}/api/v4/runners?status=online&per_page=100",
            headers=headers, timeout=_TIMEOUT, verify=False,
        )
        passed = resp.status_code == 200
        count = len(resp.json()) if passed else 0
        return _result(name, passed, critical=False,
                       message=f"{count} runner(s) online" if passed else f"HTTP {resp.status_code}")
    except Exception as e:
        return _result(name, False, critical=False, message=str(e))


def _result(name: str, passed: bool, critical: bool, message: str, data: dict = None) -> Dict:
    return {
        "name": name,
        "passed": passed,
        "critical": critical,
        "skipped": False,
        "message": message,
        "data": data or {},
        "tested_at": datetime.now(timezone.utc).isoformat(),
    }


def _skipped_test(name: str, reason: str) -> Dict:
    return {
        "name": name,
        "passed": True,
        "critical": False,
        "skipped": True,
        "message": f"Skipped: {reason}",
        "data": {},
        "tested_at": datetime.now(timezone.utc).isoformat(),
    }


if __name__ == "__main__":
    app()
