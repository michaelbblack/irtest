#!/usr/bin/env python3
"""
InRule Cyber Premium Calculator - Rich CLI Interface

Run with: python cli.py
"""

import argparse
import csv
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

# Ensure the script's own directory is on sys.path so local imports work
# (required for Windows embedded Python distributions)
sys.path.insert(0, str(Path(__file__).resolve().parent))

from rich.console import Console
from rich.panel import Panel
from rich.progress import BarColumn, MofNCompleteColumn, Progress, TextColumn, TimeElapsedColumn
from rich.prompt import IntPrompt, Prompt
from rich.table import Table

from inrule_client import InRuleClient, load_config

console = Console()


def prompt_parameters(config: dict) -> dict:
    """Interactively prompt the user for rating parameters (like the VB.NET console app)."""
    defaults = config["defaults"]

    console.print(Panel("[bold]InRule Cyber Premium Calculator[/bold]", style="blue"))

    limit_options = config.get("limit_options", ["500K", "1MM", "2MM", "3MM", "5MM"])
    limit_group = Prompt.ask(
        "Limit Group", default=defaults["limit_group"], choices=limit_options
    )
    agg_limit_group = Prompt.ask(
        "Aggregate Limit Group", default=defaults["agg_limit_group"], choices=limit_options
    )
    starting_revenue = IntPrompt.ask("Starting Revenue", default=defaults["starting_revenue"])
    ending_revenue = IntPrompt.ask("Ending Revenue", default=defaults["ending_revenue"])
    increment = IntPrompt.ask("Revenue Increment", default=defaults["increment"])

    return {
        "limit_group": limit_group,
        "agg_limit_group": agg_limit_group,
        "starting_revenue": starting_revenue,
        "ending_revenue": ending_revenue,
        "increment": increment,
    }


def run(
    config: dict,
    params: dict,
    business_classes: list[str] | None = None,
    max_workers: int | None = None,
    output_path: str | None = None,
):
    """Execute the premium calculation run."""
    if business_classes is None:
        business_classes = config.get("business_classes", [])
    if max_workers is None:
        max_workers = config.get("concurrency", {}).get("max_workers", 5)

    client = InRuleClient(config)

    revenue_steps = list(
        range(params["starting_revenue"], params["ending_revenue"] + 1, params["increment"])
    )
    total = len(business_classes) * len(revenue_steps)

    console.print(
        f"\n[bold]Running {total:,} calculations[/bold] "
        f"({len(business_classes)} classes x {len(revenue_steps)} revenue steps, "
        f"{max_workers} workers)\n"
    )

    results: dict[str, dict[int, int | None]] = {}
    errors: list[dict] = []

    def _calc(bclass: str, rev: int):
        retention = client.get_retention_group(rev)
        premium = client.calculate_premium(
            bclass, rev, params["limit_group"], params["agg_limit_group"], retention
        )
        return bclass, rev, premium

    with Progress(
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        MofNCompleteColumn(),
        TimeElapsedColumn(),
        console=console,
    ) as progress:
        task_id = progress.add_task("Calculating premiums", total=total)

        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {
                pool.submit(_calc, bc, rev): (bc, rev)
                for bc in business_classes
                for rev in revenue_steps
            }

            for future in as_completed(futures):
                bc, rev = futures[future]
                try:
                    _, _, premium = future.result()
                    results.setdefault(bc, {})[rev] = premium
                except Exception as exc:
                    console.print(f"[red]Error:[/red] {bc} @ ${rev:,}: {exc}")
                    errors.append({"class": bc, "revenue": rev, "error": str(exc)})
                    results.setdefault(bc, {})[rev] = None

                progress.advance(task_id)

    client.close()

    # ---- Display summary table ----
    table = Table(title="Premium Results (sample)", show_lines=True)
    table.add_column("Business Class", style="cyan", no_wrap=True)
    for rev in revenue_steps[:8]:  # Show first 8 revenue columns to fit terminal
        table.add_column(f"${rev:,}", justify="right")
    if len(revenue_steps) > 8:
        table.add_column("...", justify="center")

    for bc in sorted(results.keys()):
        row = [bc]
        for rev in revenue_steps[:8]:
            val = results[bc].get(rev)
            row.append(f"${val:,}" if val is not None else "[red]ERR[/red]")
        if len(revenue_steps) > 8:
            row.append("...")
        table.add_row(*row)

    console.print(table)

    # ---- Write output file ----
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    if output_path is None:
        output_dir = Path(__file__).parent / "output"
        output_dir.mkdir(exist_ok=True)
        output_path = str(output_dir / f"cyber_premiums_{timestamp}.csv")

    with open(output_path, "w", newline="") as f:
        writer = csv.writer(f)
        header = ["Business Class"] + [str(r) for r in sorted(revenue_steps)]
        writer.writerow(header)
        for bc in sorted(results.keys()):
            row = [bc] + [
                results[bc].get(rev, "") for rev in sorted(revenue_steps)
            ]
            writer.writerow(row)

    console.print(f"\n[green]Results saved to:[/green] {output_path}")

    succeeded = total - len(errors)
    console.print(
        f"[bold]{succeeded:,}[/bold] succeeded, "
        f"[bold red]{len(errors):,}[/bold red] failed "
        f"out of [bold]{total:,}[/bold] total."
    )


def main():
    parser = argparse.ArgumentParser(description="InRule Cyber Premium Calculator")
    parser.add_argument("--config", default=None, help="Path to config.yaml")
    parser.add_argument("--output", "-o", default=None, help="Output CSV file path")
    parser.add_argument("--workers", "-w", type=int, default=None, help="Parallel workers")
    parser.add_argument(
        "--non-interactive", action="store_true",
        help="Use defaults from config without prompting",
    )
    args = parser.parse_args()

    config = load_config(args.config)

    if args.non_interactive:
        params = {
            "limit_group": config["defaults"]["limit_group"],
            "agg_limit_group": config["defaults"]["agg_limit_group"],
            "starting_revenue": config["defaults"]["starting_revenue"],
            "ending_revenue": config["defaults"]["ending_revenue"],
            "increment": config["defaults"]["increment"],
        }
    else:
        params = prompt_parameters(config)

    run(config, params, max_workers=args.workers, output_path=args.output)


if __name__ == "__main__":
    main()
