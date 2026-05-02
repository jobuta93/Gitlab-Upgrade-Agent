#!/usr/bin/env python3
"""
Poll GitLab.com for the latest stable CE release and compare it to this instance.

Use from cron or a scheduled Jenkins job (weekly). Posts to Slack when the
instance is behind an optional webhook URL.

Environment:
  GITLAB_HOST, GITLAB_TOKEN — required (same as the rest of the project)
  SLACK_WEBHOOK_URL — optional; Slack Incoming Webhook URL for notifications

Examples:
  python scripts/release_monitor.py
  python scripts/release_monitor.py --slack --fail-if-behind
  python scripts/release_monitor.py --dry-run
"""
from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

import httpx
import typer
from dotenv import load_dotenv

load_dotenv()
sys.path.insert(0, str(Path(__file__).parent.parent))

from agent.tools.gitlab_api import get_current_version, get_latest_stable_version

app = typer.Typer(add_completion=False)
logger = logging.getLogger(__name__)


def _version_tuple(v: str) -> tuple[int, ...]:
    parts: list[int] = []
    for segment in v.strip().split("."):
        digits = "".join(c for c in segment if c.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


def _compare_versions(a: str, b: str) -> int:
    """Return 1 if a>b, -1 if a<b, 0 if equal (semver-like)."""
    ta, tb = _version_tuple(a), _version_tuple(b)
    n = max(len(ta), len(tb))
    ta = ta + (0,) * (n - len(ta))
    tb = tb + (0,) * (n - len(tb))
    if ta > tb:
        return 1
    if ta < tb:
        return -1
    return 0


def _post_slack(webhook_url: str, text: str) -> None:
    r = httpx.post(
        webhook_url,
        json={"text": text},
        headers={"Content-Type": "application/json"},
        timeout=30,
    )
    r.raise_for_status()


@app.command()
def main(
    dry_run: bool = typer.Option(False, "--dry-run", help="Print actions only; do not call Slack"),
    slack: bool = typer.Option(False, "--slack", help="Notify Slack when behind (needs SLACK_WEBHOOK_URL)"),
    fail_if_behind: bool = typer.Option(
        False,
        "--fail-if-behind",
        help="Exit with code 1 when a newer stable release exists than this instance",
    ),
    quiet: bool = typer.Option(False, "--quiet", "-q", help="Only log errors"),
    log_level: str = typer.Option("INFO", "--log-level"),
) -> None:
    logging.basicConfig(
        level=getattr(logging, log_level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    latest = get_latest_stable_version()
    if dry_run:
        logger.info("[dry-run] Would compare instance version to latest stable %s", latest)

    current = get_current_version()
    cmp = _compare_versions(latest, current)

    if not quiet:
        print(f"Instance (self-hosted): {current}")
        print(f"Latest stable (gitlab.com): {latest}")

    if cmp <= 0:
        if not quiet:
            print("Status: Up to date with latest stable from GitLab.com (or newer).")
        raise typer.Exit(0)

    behind_msg = (
        f"*GitLab upgrade available*\n"
        f"• Instance `{current}` is behind latest stable `{latest}`.\n"
        f"• Host: {os.getenv('GITLAB_HOST', '(GITLAB_HOST)')}\n"
        f"• Run the upgrade planner / Jenkins pipeline when ready."
    )

    if not quiet:
        print(f"Status: Newer stable release available ({latest} > {current}).")

    webhook = os.getenv("SLACK_WEBHOOK_URL", "").strip()
    if slack:
        if not webhook:
            logger.error("SLACK_WEBHOOK_URL is not set; cannot notify Slack.")
            raise typer.Exit(2)
        if dry_run:
            logger.info("[dry-run] Would POST to Slack webhook (%d chars)", len(behind_msg))
        else:
            try:
                _post_slack(webhook, behind_msg)
                logger.info("Slack notification sent.")
            except Exception as e:
                logger.exception("Slack notification failed: %s", e)
                raise typer.Exit(3)

    if fail_if_behind:
        raise typer.Exit(1)


if __name__ == "__main__":
    app()
