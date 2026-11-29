from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from flagspec.client.flagsmith_api import FlagsmithAdminClient
from flagspec.config import Settings
from flagspec.linter import FlagsmithManifest, lint_paths
from flagspec.placebo import PlaceboRunner

app = typer.Typer(
    name="flagspec",
    help="AST wiring linter & Jepsen-style chaos proof engine for Self-Hosted Flagsmith.",
    no_args_is_help=True,
)
console = Console()


@app.command()
def bootstrap(
    wait_seconds: int = typer.Option(300, help="Max seconds to wait for Flagsmith health."),
    manifest_out: Path = typer.Option(
        Path("flagsmith-manifest.json"), help="Where to export Flagsmith metadata snapshot."
    ),
) -> None:
    """Bootstrap self-hosted Flagsmith org, project, environment, and built-in Postgres warehouse."""
    cfg = Settings.load()
    admin = FlagsmithAdminClient(cfg.api_url, cfg.admin_token)
    info = admin.bootstrap_local()
    cfg.admin_token = info["token"]
    cfg.organisation_id = info["organisation_id"]
    cfg.project_id = info["project_id"]
    cfg.env_key = info["env_key"]
    cfg.save()
    admin.export_manifest(cfg.project_id, cfg.env_key, manifest_out)
    console.print(
        Panel.fit(
            f"[green]Self-Hosted Flagsmith Bootstrapped[/green]\n"
            f"API URL: {cfg.api_url}\n"
            f"Project ID: {cfg.project_id}\n"
            f"Env Key: {cfg.env_key}\n"
            f"Experimentation Enabled: {info['experimentation_enabled']}",
            title="FlagSpec Bootstrap",
        )
    )


@app.command()
def lint(
    paths: list[Path] = typer.Argument(..., help="Files or directories to scan."),
    manifest_path: Optional[Path] = typer.Option(
        None, "--manifest", help="Optional offline flagsmith-manifest.json path."
    ),
    format: str = typer.Option("table", "--format", help="table | json | github | markdown"),
    fail_on_error: bool = typer.Option(True, help="Exit non-zero when errors exist."),
) -> None:
    """Statically verify Python & TypeScript Flagsmith Experimentation wiring (FS001-FS005)."""
    cfg = Settings.load()
    raw_manifest: dict = {}

    if manifest_path and manifest_path.exists():
        raw_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    elif cfg.admin_token and cfg.project_id and cfg.env_key:
        try:
            admin = FlagsmithAdminClient(cfg.api_url, cfg.admin_token)
            raw_manifest = admin.export_manifest(
                cfg.project_id, cfg.env_key, Path("flagsmith-manifest.json")
            )
        except Exception as exc:  # noqa: BLE001
            console.print(f"[yellow]Warning: could not fetch live Flagsmith manifest ({exc})[/yellow]")

    manifest = FlagsmithManifest.from_raw(raw_manifest)
    report = lint_paths(paths, manifest)

    if format == "json":
        typer.echo(report.model_dump_json(indent=2))
    elif format == "github":
        ann = report.to_github_annotations()
        if ann:
            typer.echo(ann)
    elif format == "markdown":
        typer.echo(report.to_markdown())
    else:
        table = Table(title=f"FlagSpec AST Lint ({report.files_scanned} files scanned)")
        table.add_column("Rule", style="bold cyan")
        table.add_column("Location")
        table.add_column("Problem")
        table.add_column("Fix Hint", style="green")
        for f in report.findings:
            table.add_row(f.rule_id, f"{f.file}:{f.line}", f.message, f.fix_hint)
        if report.findings:
            console.print(table)
        else:
            console.print("[bold green]✅ No Flagsmith experimentation wiring issues found.[/bold green]")

    if fail_on_error and report.has_errors:
        raise typer.Exit(code=1)


@app.command()
def prove(
    rule: Optional[str] = typer.Option(None, help="Lint rule to prove via fault replay (FS002-FS005)."),
    suite: Optional[str] = typer.Option(None, help="Run `chaos` Jepsen suite."),
    users: int = typer.Option(300, help="Synthetic users per experiment."),
    markdown_out: Optional[Path] = typer.Option(None, help="Optional Markdown receipt output path."),
) -> None:
    """Prove wiring bug impact or run Placebo Jepsen chaos suite on Self-Hosted Flagsmith."""
    cfg = Settings.load()
    if not (cfg.admin_token and cfg.project_id and cfg.env_key):
        console.print("[red]Missing Flagsmith credentials. Run `flagspec bootstrap` first.[/red]")
        raise typer.Exit(code=2)

    admin = FlagsmithAdminClient(cfg.api_url, cfg.admin_token)
    runner = PlaceboRunner(admin, cfg.project_id, cfg.env_key, cfg.sdk_api_url)

    if rule:
        console.print(f"▶ Running Placebo Proof Receipt for [bold]{rule}[/bold] ({users} synthetic users)...")
        broken, fixed = runner.prove_rule(rule, users=users)
        table = Table(title=f"Placebo Proof Receipt — {rule} (Planted Lift: +{broken.planted_lift_pct}%)")
        table.add_column("Run")
        table.add_column("Sent Exp / Conv")
        table.add_column("Stored Exp / Conv")
        table.add_column("Conservation")
        table.add_column("SRM p-val (Ours vs Flagsmith)")
        table.add_column("Verdict")
        for label, r in [(f"Faulty ({broken.fault_injected})", broken), ("Fixed (Clean SDK)", fixed)]:
            table.add_row(
                label,
                f"{r.conservation.sent_exposures} / {r.conservation.sent_conversions}",
                f"{r.conservation.stored_exposures} / {r.conservation.stored_conversions}",
                f"{r.conservation.exposure_conservation_pct}% / {r.conservation.conversion_conservation_pct}%",
                f"{r.srm.p_value:.4g} / {r.srm.flagsmith_reported_srm}",
                "[green]PASS[/green]" if r.verdict_ok else "[red]DISTORTED[/red]",
            )
        console.print(table)
        if markdown_out:
            md = (
                f"### 🧪 Placebo Proof Receipt (`{rule}`)\n\n"
                f"- **Broken (`{broken.fault_injected}`)**: Stored `{broken.conservation.stored_exposures}` exposures, "
                f"`{broken.conservation.stored_conversions}` conversions "
                f"(`{broken.conservation.conversion_conservation_pct}%` conversion conservation).\n"
                f"- **Fixed**: Stored `{fixed.conservation.stored_exposures}` exposures, "
                f"`{fixed.conservation.stored_conversions}` conversions "
                f"(`{fixed.conservation.conversion_conservation_pct}%` conversion conservation).\n"
            )
            markdown_out.write_text(md, encoding="utf-8")
        return

    if suite == "chaos":
        console.print(f"▶ Running Placebo Jepsen Chaos Suite ({users} synthetic users/scenario)...")
        results = runner.run_chaos_suite(users=users)
        table = Table(title="Placebo Jepsen Chaos Scorecard")
        table.add_column("Scenario")
        table.add_column("Planted Lift")
        table.add_column("Exp / Conv Cons %")
        table.add_column("Indep. SRM p-val")
        table.add_column("Flagsmith SRM")
        table.add_column("Oracle")
        for r in results:
            table.add_row(
                r.name,
                f"{r.planted_lift_pct}%",
                f"{r.conservation.exposure_conservation_pct}% / {r.conservation.conversion_conservation_pct}%",
                f"{r.srm.p_value:.4g} {'🚨' if r.srm.flagged else '✅'}",
                str(r.srm.flagsmith_reported_srm),
                "[green]HEALTHY[/green]" if r.verdict_ok else "[red]FAULT DETECTED[/red]",
            )
        console.print(table)
        return

    console.print("[yellow]Specify either `--rule FS002` or `--suite chaos`.[/yellow]")
    raise typer.Exit(code=2)


@app.command()
def canary(
    users: int = typer.Option(200, help="Synthetic A/A users per probe."),
    interval_seconds: int = typer.Option(0, help="If >0, loop continuously on interval."),
) -> None:
    """Run synthetic 0%-lift A/A canary to verify live Flagsmith pipeline integrity."""
    cfg = Settings.load()
    admin = FlagsmithAdminClient(cfg.api_url, cfg.admin_token)
    runner = PlaceboRunner(admin, cfg.project_id, cfg.env_key, cfg.sdk_api_url)

    while True:
        res = runner.run_canary(users=users)
        status = "HEALTHY" if res.verdict_ok else "ALERT: PIPELINE DISTORTION"
        console.print(f"[{ 'green' if res.verdict_ok else 'red' }]{status}[/] -> {res.summary}")
        if not res.verdict_ok and interval_seconds <= 0:
            raise typer.Exit(code=1)
        if interval_seconds <= 0:
            break
        time.sleep(interval_seconds)

@app.command()
def ui(
    port: int = typer.Option(8501, help="Port to serve the FlagSpec Control Room UI."),
    default_path: str = typer.Option(
        "examples/checkout-demo", help="Default directory shown in the UI."
    ),
) -> None:
    """Launch the local FlagSpec + Placebo Control Room UI."""
    import uvicorn
    from flagspec.ui import create_app

    console.print(f"▶ Control Room UI running at [bold cyan]http://localhost:{port}[/bold cyan]")
    uvicorn.run(create_app(default_path=default_path), host="127.0.0.1", port=port)

if __name__ == "__main__":
    sys.exit(app())