#!/usr/bin/env python3
"""
Email the HTML change record after an upgrade (optional follow-up to run_pipeline.py).

Uses SMTP from environment variables and attaches evidence_dir/change_record.html.

Environment:
  SMTP_HOST — mail server hostname
  SMTP_PORT — default 587 (STARTTLS) or use 465 with SMTP_SSL
  SMTP_USER / SMTP_PASSWORD — optional (omit for local relay without auth)
  EMAIL_FROM — From address
  EMAIL_TO — comma-separated recipients
  SMTP_USE_SSL — set to "true" for implicit TLS on port 465 (SMTP_SSL)

Examples:
  python scripts/send_change_record_email.py --evidence-dir evidence/RUN_ID
  python scripts/send_change_record_email.py --html-file /path/to/change_record.html \\
      --subject "GitLab upgrade complete — 17.10.1"
"""
from __future__ import annotations

import logging
import os
import smtplib
import sys
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

import typer
from dotenv import load_dotenv

load_dotenv()

app = typer.Typer(add_completion=False)
logger = logging.getLogger(__name__)


def _require_env(name: str) -> str:
    v = os.getenv(name, "").strip()
    if not v:
        logger.error("Missing required environment variable: %s", name)
        raise typer.Exit(2)
    return v


@app.command()
def main(
    evidence_dir: str | None = typer.Option(
        None,
        "--evidence-dir",
        "-e",
        help="Directory containing change_record.html",
    ),
    html_file: str | None = typer.Option(
        None,
        "--html-file",
        "-f",
        help="Direct path to change_record.html (overrides --evidence-dir)",
    ),
    subject: str | None = typer.Option(
        None,
        "--subject",
        "-s",
        help="Email subject line",
    ),
    body: str = typer.Option(
        "See attached GitLab upgrade change record (HTML).",
        "--body",
        help="Plain-text body",
    ),
    log_level: str = typer.Option("INFO", "--log-level"),
) -> None:
    logging.basicConfig(
        level=getattr(logging, log_level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    if html_file:
        path = Path(html_file).expanduser().resolve()
    elif evidence_dir:
        path = Path(evidence_dir).expanduser().resolve() / "change_record.html"
    else:
        raise typer.BadParameter("Provide --evidence-dir or --html-file.")

    if not path.is_file():
        logger.error("Change record not found: %s", path)
        raise typer.Exit(1)

    host = _require_env("SMTP_HOST")
    port = int(os.getenv("SMTP_PORT", "587"))
    mail_from = _require_env("EMAIL_FROM")
    mail_to_raw = _require_env("EMAIL_TO")
    recipients = [r.strip() for r in mail_to_raw.split(",") if r.strip()]
    if not recipients:
        raise typer.BadParameter("EMAIL_TO must list at least one address.")

    user = os.getenv("SMTP_USER", "").strip()
    password = os.getenv("SMTP_PASSWORD", "").strip()
    use_ssl = os.getenv("SMTP_USE_SSL", "").lower() in ("1", "true", "yes")

    subj = subject or f"GitLab upgrade change record — {path.parent.name}"

    msg = MIMEMultipart()
    msg["Subject"] = subj
    msg["From"] = mail_from
    msg["To"] = ", ".join(recipients)
    msg.attach(MIMEText(body, "plain", "utf-8"))

    html_bytes = path.read_bytes()
    attachment = MIMEApplication(html_bytes, _subtype="octet-stream")
    attachment.add_header("Content-Disposition", "attachment", filename="change_record.html")
    msg.attach(attachment)

    logger.info("Sending email via %s:%s to %s", host, port, recipients)

    try:
        if use_ssl:
            with smtplib.SMTP_SSL(host, port, timeout=60) as smtp:
                if user and password:
                    smtp.login(user, password)
                smtp.sendmail(mail_from, recipients, msg.as_string())
        else:
            with smtplib.SMTP(host, port, timeout=60) as smtp:
                smtp.ehlo()
                smtp.starttls()
                smtp.ehlo()
                if user and password:
                    smtp.login(user, password)
                smtp.sendmail(mail_from, recipients, msg.as_string())
    except Exception as e:
        logger.exception("SMTP send failed: %s", e)
        raise typer.Exit(2)

    logger.info("Change record emailed successfully (%s)", path.name)


if __name__ == "__main__":
    app()
