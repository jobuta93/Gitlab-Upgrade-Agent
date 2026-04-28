#!/usr/bin/env python3
"""
GitLab Upgrade Agent — CLI entry point.

Used by Jenkins (Stage 0 of the upgrade pipeline) and directly by engineers.

Examples:
    # Auto-detect current version, upgrade to latest stable
    python run_agent.py

    # Upgrade to a specific version
    python run_agent.py --target 17.10.1

    # Use Ollama instead of OpenAI
    python run_agent.py --target 17.10.1 --provider ollama --model llama3.1:8b

    # Dry-run: print plan but do not save file
    python run_agent.py --target 17.10.1 --dry-run

Jenkins Jenkinsfile usage:
    sh 'python run_agent.py --target ${TARGET_VERSION} --output upgrade_plan.json'
"""
from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path
from typing import Optional

import typer
from dotenv import load_dotenv
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich import box

load_dotenv()

app = typer.Typer(add_completion=False)
console = Console()


def _setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
        datefmt="%H:%M:%S",
    )


@app.command()
def main(
    target: Optional[str] = typer.Option(
        None,
        "--target", "-t",
        help="Target GitLab version (e.g. 17.10.1). Defaults to latest stable.",
    ),
    provider: Optional[str] = typer.Option(
        None,
        "--provider", "-p",
        help="LLM provider: 'openai' or 'ollama'. Overrides LLM_PROVIDER in .env.",
    ),
    model: Optional[str] = typer.Option(
        None,
        "--model", "-m",
        help="LLM model name. Overrides OPENAI_MODEL / OLLAMA_MODEL in .env.",
    ),
    output: str = typer.Option(
        "upgrade_plan.json",
        "--output", "-o",
        help="Output file path for the upgrade plan JSON.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Print the plan to console but do not write the output file.",
    ),
    log_level: str = typer.Option(
        "INFO",
        "--log-level",
        help="Logging level: DEBUG, INFO, WARNING, ERROR.",
    ),
) -> None:
    _setup_logging(log_level)

    console.print(Panel.fit(
        "[bold]GitLab Upgrade AI Agent[/bold]\n"
        "Reads release notes · resolves upgrade path · generates plan",
        border_style="blue",
    ))

    # ── Override env vars from CLI args ─────────────────────────
    if provider:
        os.environ["LLM_PROVIDER"] = provider
    if model:
        key = "OPENAI_MODEL" if (provider or os.getenv("LLM_PROVIDER", "openai")) == "openai" else "OLLAMA_MODEL"
        os.environ[key] = model

    resolved_provider = os.getenv("LLM_PROVIDER", "openai")
    resolved_model = os.getenv("OPENAI_MODEL" if resolved_provider == "openai" else "OLLAMA_MODEL", "")
    console.print(f"[dim]LLM: {resolved_provider} / {resolved_model or 'default'}[/dim]\n")

    # ── Run the agent ────────────────────────────────────────────
    try:
        from agent import UpgradeAgent, create_llm

        llm = create_llm()
        agent = UpgradeAgent(llm=llm, evidence_base_dir="evidence")

        with console.status("[bold blue]Agent running...[/bold blue]"):
            plan, evidence_dir = agent.run(target_version=target)

    except EnvironmentError as e:
        console.print(f"[red]Configuration error:[/red] {e}")
        raise typer.Exit(code=1)
    except Exception as e:
        console.print(f"[red]Agent failed:[/red] {e}")
        logging.exception("Unhandled error in agent")
        raise typer.Exit(code=1)

    # ── Display results ──────────────────────────────────────────
    _print_plan(plan)

    # ── Save upgrade plan JSON ───────────────────────────────────
    if not dry_run:
        output_path = Path(output)
        output_path.write_text(
            json.dumps(plan.model_dump(), indent=2, default=str),
            encoding="utf-8",
        )
        # Write evidence dir path for Jenkins to read
        Path("evidence_dir.txt").write_text(str(evidence_dir), encoding="utf-8")

        console.print(f"\n[green]Plan saved:[/green]     {output_path.resolve()}")
        console.print(f"[green]Evidence dir:[/green]   {evidence_dir.resolve()}")
        report_path = evidence_dir / "change_record.html"
        if report_path.exists():
            console.print(f"[green]Change record:[/green]  {report_path.resolve()}")
    else:
        console.print("\n[yellow]Dry-run mode — files not saved.[/yellow]")
        console.print(f"[dim]Evidence dir:[/dim] {evidence_dir.resolve()}")

    # ── Exit with non-zero if high risk (Jenkins can use this) ───
    if plan.overall_risk.value == "high":
        console.print("[yellow]Note: overall risk is HIGH — review manual steps before proceeding.[/yellow]")


def _print_plan(plan) -> None:
    from rich.markdown import Markdown

    console.print(f"\n[bold]Upgrade:[/bold] {plan.current_version} → {plan.target_version}")
    console.print(f"[bold]Hops:[/bold] {plan.total_hops}   "
                  f"[bold]Overall risk:[/bold] {_risk_color(plan.overall_risk.value)}   "
                  f"[bold]Downtime:[/bold] {plan.total_estimated_downtime}")
    console.print(f"[bold]Maintenance window:[/bold] {plan.recommended_window.value}\n")

    # Summary
    console.print(Panel(plan.ai_summary, title="AI Summary", border_style="cyan"))

    # Hop table
    if plan.upgrade_path:
        table = Table(title="Upgrade Path", box=box.SIMPLE_HEAVY, show_lines=True)
        table.add_column("Hop", style="dim", width=6)
        table.add_column("From → To", min_width=30)
        table.add_column("Required Stop", justify="center")
        table.add_column("Risk")
        table.add_column("Manual Steps", justify="center")
        table.add_column("Downtime")

        for i, hop in enumerate(plan.upgrade_path, 1):
            table.add_row(
                str(i),
                f"{hop.from_version} → {hop.to_version}",
                "[bold red]YES[/bold red]" if hop.required_stop else "no",
                _risk_color(hop.risk_level.value),
                str(len(hop.manual_steps)) if hop.manual_steps else "—",
                hop.estimated_downtime,
            )
        console.print(table)

    # Manual steps (if any)
    all_manual = [(hop.to_version, s) for hop in plan.upgrade_path for s in hop.manual_steps]
    if all_manual:
        console.print("[bold yellow]Manual steps required:[/bold yellow]")
        for version, step in all_manual:
            console.print(f"  [dim]v{version}[/dim] {step}")

    # Pre/Post actions
    if plan.pre_upgrade_actions:
        console.print("\n[bold]Pre-upgrade actions:[/bold]")
        for action in plan.pre_upgrade_actions:
            console.print(f"  • {action}")

    if plan.post_upgrade_validation:
        console.print("\n[bold]Post-upgrade validation:[/bold]")
        for check in plan.post_upgrade_validation:
            console.print(f"  • {check}")


def _risk_color(risk: str) -> str:
    colors = {"low": "green", "medium": "yellow", "high": "red"}
    return f"[{colors.get(risk, 'white')}]{risk}[/{colors.get(risk, 'white')}]"


if __name__ == "__main__":
    app()
