from __future__ import annotations

import json
import logging
import sys
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import click
from rich.console import Console
from rich.table import Table

from ebcprep import __version__
from ebcprep.config import ConfigError, Settings, load_settings
from ebcprep.nlm import Nlm, NlmFacadeError, ServiceError, session as nlm_session
from ebcprep.orchestrator import generate_mind_maps, sync as run_sync
from ebcprep.state import State

console = Console()


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.WARNING,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def _load_settings_or_exit(env_file: Path | None) -> Settings:
    try:
        return load_settings(env_file)
    except ConfigError as e:
        console.print(f"[red]Config error:[/red] {e}")
        sys.exit(2)


def _notebook_url(notebook_id: str) -> str:
    return f"https://notebooklm.google.com/notebook/{notebook_id}"


@click.group()
@click.version_option(__version__, prog_name="ebcprep")
@click.option("--verbose", "-v", is_flag=True, help="Verbose logging.")
@click.option(
    "--env-file",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Path to .env file (default: ./.env, then <project>/.env).",
)
@click.pass_context
def cli(ctx: click.Context, verbose: bool, env_file: Path | None) -> None:
    """ebcprep — orchestrate executive NotebookLMs from a feeder spreadsheet."""
    ctx.ensure_object(dict)
    ctx.obj["env_file"] = env_file
    _setup_logging(verbose)


@cli.command()
@click.option("--dry-run", is_flag=True, help="Don't write anything; show what would happen.")
@click.option("--only-exec", default=None, help="Process only this executive (case-insensitive).")
@click.option(
    "--no-invite-execs",
    is_flag=True,
    default=False,
    help="Skip inviting executives themselves (always_collaborators are still invited). "
         "Overrides EBCPREP_SKIP_EXEC_INVITE.",
)
@click.pass_context
def sync(
    ctx: click.Context,
    dry_run: bool,
    only_exec: str | None,
    no_invite_execs: bool,
) -> None:
    """Read the feeder sheet and create/update notebooks idempotently."""
    settings = _load_settings_or_exit(ctx.obj["env_file"])
    if no_invite_execs:
        settings = replace(settings, skip_exec_invite=True)
    state = State(settings.db_path)

    run_id = None if dry_run else state.start_run()

    def progress(msg: str) -> None:
        console.print(msg)

    try:
        with nlm_session(settings.nlm_profile) as nlm:
            stats = run_sync(
                settings, state, nlm,
                dry_run=dry_run, only_exec=only_exec, progress=progress,
            )
    except NlmFacadeError as e:
        console.print(f"[red]Auth error:[/red] {e}")
        if run_id is not None:
            state.finish_run(
                run_id, rows_processed=0, sources_added=0, notebooks_created=0,
                invites_sent=0, errors_count=1, notes=str(e),
            )
        sys.exit(1)
    except ServiceError as e:
        console.print(f"[red]NotebookLM error:[/red] {e}")
        if run_id is not None:
            state.finish_run(
                run_id, rows_processed=0, sources_added=0, notebooks_created=0,
                invites_sent=0, errors_count=1, notes=str(e),
            )
        sys.exit(1)

    if run_id is not None:
        state.finish_run(
            run_id,
            rows_processed=stats.rows_processed,
            sources_added=stats.sources_added,
            notebooks_created=stats.notebooks_created,
            invites_sent=stats.invites_sent,
            errors_count=len(stats.errors),
        )

    console.print()
    headline = "[bold green]Sync complete[/]"
    if dry_run:
        headline += " [yellow](dry-run — nothing written)[/]"
    console.print(headline)
    console.print(f"  rows in sheet:        {stats.rows_total}")
    console.print(f"  rows skipped (incomplete): {stats.rows_skipped}")
    console.print(f"  rows already synced:  {stats.rows_already_synced}")
    console.print(f"  notebooks created:    {stats.notebooks_created}")
    console.print(f"  sources added:        {stats.sources_added}")
    console.print(f"  invites sent:         {stats.invites_sent}")
    console.print(f"  errors:               {len(stats.errors)}")
    if stats.errors:
        console.print()
        console.print("[yellow]Errors:[/yellow]")
        for row_idx, err in stats.errors:
            loc = f"row {row_idx}" if row_idx else "(global)"
            console.print(f"  · {loc}: {err}")
    if len(stats.errors) > 0:
        sys.exit(1)


@cli.command()
@click.pass_context
def status(ctx: click.Context) -> None:
    """Show last sync run and per-exec totals from the local state DB."""
    settings = _load_settings_or_exit(ctx.obj["env_file"])
    state = State(settings.db_path)

    last = state.latest_run()
    if last is None:
        console.print("[yellow]No sync runs yet. Run `ebcprep sync`.[/yellow]")
    else:
        console.print(f"[bold]Last sync:[/bold] {last['started_at']} → {last.get('finished_at') or 'in progress'}")
        console.print(f"  rows processed:    {last['rows_processed']}")
        console.print(f"  notebooks created: {last['notebooks_created']}")
        console.print(f"  sources added:     {last['sources_added']}")
        console.print(f"  invites sent:      {last['invites_sent']}")
        console.print(f"  errors:            {last['errors_count']}")
        if last.get("notes"):
            console.print(f"  notes: {last['notes']}")

    execs = state.list_executives()
    if not execs:
        return
    console.print()
    table = Table(title="Executives (from state DB)")
    table.add_column("Name", no_wrap=True)
    table.add_column("Email")
    table.add_column("EA")
    table.add_column("COS")
    table.add_column("Notebook ID", no_wrap=True)
    table.add_column("Meetings", justify="right")
    table.add_column("Mind map", justify="center")
    for e in execs:
        mm = "✓" if e.get("mind_map_artifact_id") else "—"
        table.add_row(
            e["name"],
            e.get("email") or "—",
            e.get("ea_email") or "—",
            e.get("cos_email") or "—",
            (e.get("notebook_id") or "—"),
            str(state.count_meetings_for_exec(e["name"])),
            mm,
        )
    console.print(table)


@cli.command()
@click.option(
    "--json", "json_output", is_flag=True,
    help="Emit a JSON array to stdout instead of a table (for scripting / piping).",
)
@click.pass_context
def execs(ctx: click.Context, json_output: bool) -> None:
    """List executives and their notebook URLs."""
    settings = _load_settings_or_exit(ctx.obj["env_file"])
    state = State(settings.db_path)
    rows = state.list_executives()

    if json_output:
        out = []
        for r in rows:
            nb_id = r.get("notebook_id") or ""
            out.append({
                "name": r["name"],
                "email": r.get("email"),
                "ea_email": r.get("ea_email"),
                "cos_email": r.get("cos_email"),
                "notebook_id": nb_id or None,
                "notebook_title": r.get("notebook_title"),
                "notebook_url": _notebook_url(nb_id) if nb_id else None,
                "has_mind_map": bool(r.get("mind_map_artifact_id")),
                "mind_map_generated_at": r.get("mind_map_generated_at"),
            })
        click.echo(json.dumps(out, indent=2))
        return

    if not rows:
        console.print("[yellow]No executives synced yet. Run `ebcprep sync`.[/yellow]")
        return
    table = Table(title="Executive Notebooks")
    table.add_column("Name", no_wrap=True)
    table.add_column("Email")
    table.add_column("Notebook URL")
    for r in rows:
        nb_id = r.get("notebook_id") or ""
        url = _notebook_url(nb_id) if nb_id else "—"
        table.add_row(r["name"], r.get("email") or "—", url)
    console.print(table)


def _build_export_payload(settings, state: State) -> dict:
    """Assemble executives + meetings + default sources into a portal-friendly dict."""
    execs_out: list[dict] = []
    for e in state.list_executives():
        nb_id = e.get("notebook_id")
        if not nb_id:
            continue  # exec exists in DB but has no live notebook — skip
        meetings = state.list_meetings_for_exec(e["name"])
        execs_out.append({
            "name": e["name"],
            "email": e.get("email"),
            "ea_email": e.get("ea_email"),
            "cos_email": e.get("cos_email"),
            "notebook_id": nb_id,
            "notebook_title": e.get("notebook_title"),
            "notebook_url": _notebook_url(nb_id),
            "has_mind_map": bool(e.get("mind_map_artifact_id")),
            "mind_map_generated_at": e.get("mind_map_generated_at"),
            "meeting_count": len(meetings),
            "meetings": [
                {
                    "date": m.get("meeting_date"),
                    "start": m.get("start_time"),
                    "end": m.get("end_time"),
                    "company": m.get("company"),
                    "source_title": m.get("source_title"),
                    "doc_url": m.get("doc_url"),
                }
                for m in meetings
            ],
        })
    p = settings.portal
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "portal": {
            "title_prefix":         p.title_prefix,
            "title_highlight":      p.title_highlight,
            "title_suffix":         p.title_suffix,
            "hero_badge":           p.hero_badge,
            "hero_description":     p.hero_description,
            "footer_classification": p.footer_classification,
            "footer_org":           p.footer_org,
            "resources": [
                {
                    "label":       r.label,
                    "url":         r.url,
                    "sublabel":    r.sublabel,
                    "display_url": r.display_url,
                    "icon":        r.icon,
                    "icon_bg":     r.icon_bg,
                    "icon_fg":     r.icon_fg,
                }
                for r in p.resources
            ],
        },
        "default_sources": [
            {"title": ds.title, "url": ds.url} for ds in settings.default_sources
        ],
        "executives": execs_out,
    }


@cli.command()
@click.option(
    "--out",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Output file. Default: <env-file parent or cwd>/portal/data.js",
)
@click.option(
    "--format", "fmt",
    type=click.Choice(["js", "json"]),
    default=None,
    help="Output format. Inferred from --out extension when possible (default: js).",
)
@click.pass_context
def export(ctx: click.Context, out: Path | None, fmt: str | None) -> None:
    """Export executives, meetings, and default sources to a portal data file.

    The default output is a `data.js` that defines `window.EBCPREP_DATA` —
    consumable by the static portal (portal/index.html) without needing an
    HTTP server. Pass `--format json` (or use a `.json` extension) for plain
    JSON suitable for any other consumer.
    """
    settings = _load_settings_or_exit(ctx.obj["env_file"])
    state = State(settings.db_path)

    if out is None:
        env_path = ctx.obj["env_file"]
        base = (
            env_path.expanduser().resolve().parent
            if env_path is not None
            else Path.cwd()
        )
        out = base / "portal" / "data.js"
    if fmt is None:
        fmt = "json" if out.suffix.lower() == ".json" else "js"

    payload = _build_export_payload(settings, state)
    out.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(payload, indent=2, ensure_ascii=False)
    if fmt == "js":
        out.write_text(f"window.EBCPREP_DATA = {body};\n", encoding="utf-8")
    else:
        out.write_text(body + "\n", encoding="utf-8")

    console.print(
        f"[green]✓[/green] wrote {out} "
        f"({len(payload['executives'])} execs, "
        f"{sum(len(e['meetings']) for e in payload['executives'])} meetings, "
        f"{len(payload['default_sources'])} default sources)"
    )


@cli.command()
@click.argument("exec_name")
@click.pass_context
def meetings(ctx: click.Context, exec_name: str) -> None:
    """List meetings synced for one executive."""
    settings = _load_settings_or_exit(ctx.obj["env_file"])
    state = State(settings.db_path)
    rows = state.list_meetings_for_exec(exec_name)
    if not rows:
        console.print(f"[yellow]No meetings tracked for '{exec_name}'.[/yellow]")
        return
    table = Table(title=f"Meetings — {exec_name}")
    table.add_column("Date")
    table.add_column("Start–End")
    table.add_column("Company")
    table.add_column("Source title")
    table.add_column("Doc URL")
    for r in rows:
        table.add_row(
            r.get("meeting_date") or "—",
            f"{r.get('start_time') or ''}–{r.get('end_time') or ''}",
            r.get("company") or "—",
            r.get("source_title") or "—",
            r.get("doc_url") or "—",
        )
    console.print(table)


@cli.command()
@click.option(
    "--only-exec", default=None,
    help="Generate the mind map for one executive only (case-insensitive).",
)
@click.option(
    "--regenerate", is_flag=True,
    help="Delete the existing mind map (if any) and create a fresh one.",
)
@click.option(
    "--dry-run", is_flag=True,
    help="Print what would happen without calling NotebookLM.",
)
@click.option(
    "--title", default="Mind Map", show_default=True,
    help="Title for the mind-map artifact in NotebookLM.",
)
@click.pass_context
def mindmaps(
    ctx: click.Context,
    only_exec: str | None,
    regenerate: bool,
    dry_run: bool,
    title: str,
) -> None:
    """Generate (or regenerate) a mind map for each executive's notebook.

    Idempotent: notebooks that already have a mind map are skipped unless
    --regenerate is passed. Each call takes 30s–2 minutes per notebook because
    NotebookLM has to read every source.

    Run after `ebcprep sync` so the notebooks have content to summarize.
    """
    settings = _load_settings_or_exit(ctx.obj["env_file"])
    state = State(settings.db_path)

    def progress(msg: str) -> None:
        console.print(msg)

    try:
        with nlm_session(settings.nlm_profile) as nlm:
            stats = generate_mind_maps(
                state, nlm,
                dry_run=dry_run,
                only_exec=only_exec,
                regenerate=regenerate,
                title=title,
                progress=progress,
            )
    except NlmFacadeError as e:
        console.print(f"[red]Auth error:[/red] {e}")
        sys.exit(1)
    except ServiceError as e:
        console.print(f"[red]NotebookLM error:[/red] {e}")
        sys.exit(1)

    console.print()
    headline = "[bold green]Mind-map run complete[/]"
    if dry_run:
        headline += " [yellow](dry-run — nothing written)[/]"
    console.print(headline)
    console.print(f"  execs considered:    {stats.execs_total}")
    console.print(f"  skipped (had one):   {stats.skipped}")
    console.print(f"  created:             {stats.created}")
    console.print(f"  regenerated:         {stats.regenerated}")
    console.print(f"  old mind maps deleted: {stats.deleted}")
    console.print(f"  errors:              {len(stats.errors)}")
    if stats.errors:
        console.print()
        console.print("[yellow]Errors:[/yellow]")
        for exec_name, err in stats.errors:
            console.print(f"  · {exec_name}: {err}")
        sys.exit(1)


@cli.command()
@click.pass_context
def doctor(ctx: click.Context) -> None:
    """Verify environment, sheet access, and nlm authentication."""
    settings = _load_settings_or_exit(ctx.obj["env_file"])

    console.print("[bold]ebcprep doctor[/bold]")
    console.print()
    console.print(f"  Python:               {sys.version.split()[0]}")
    console.print(f"  ebcprep version:      {__version__}")
    console.print(f"  Sheet ID:             {settings.sheet_id}")
    console.print(f"  Sheet tab:            {settings.sheet_tab or '(first sheet)'}")
    console.print(f"  Service account JSON: {settings.service_account_json}")
    console.print(f"  nlm profile:          {settings.nlm_profile}")
    console.print(f"  state DB:             {settings.db_path}")
    console.print(f"  Skip exec invite:     {settings.skip_exec_invite}")
    if settings.defaults_path:
        console.print(f"  defaults.toml:        {settings.defaults_path}")
    else:
        console.print("  defaults.toml:        (none — no always_collaborators or default_sources)")
    if settings.always_collaborators:
        console.print("  always_collaborators:")
        for c in settings.always_collaborators:
            console.print(f"    · {c.email} ({c.role})")
    if settings.default_sources:
        console.print("  default_sources:")
        for ds in settings.default_sources:
            label = ds.title or "(use doc title)"
            console.print(f"    · {label} ← {ds.url}")
    console.print()

    ok = True

    # 1) nlm auth
    try:
        with nlm_session(settings.nlm_profile) as nlm:
            try:
                nbs = nlm.list_notebooks()
                console.print(f"[green]✓[/green] nlm profile '{settings.nlm_profile}' authenticated → {len(nbs)} notebooks visible")
            except ServiceError as e:
                console.print(f"[red]✗[/red] nlm authenticated but list_notebooks failed: {e}")
                ok = False
    except NlmFacadeError as e:
        console.print(f"[red]✗[/red] {e}")
        ok = False

    # 2) Sheet access
    try:
        from ebcprep.sheets import read_meeting_rows
        rows = read_meeting_rows(settings.service_account_json, settings.sheet_id, settings.sheet_tab)
        complete = sum(1 for r in rows if r.is_complete())
        console.print(f"[green]✓[/green] Sheet readable: {len(rows)} data rows ({complete} complete)")
        if len(rows) and complete == 0:
            console.print(f"[yellow]  ⚠ no rows have all of (exec H, doc URL I, exec_email L) populated[/yellow]")
    except Exception as e:
        console.print(f"[red]✗[/red] Could not read sheet: {e}")
        console.print("    → make sure the spreadsheet is shared with the service account's email "
                      "(check the JSON's 'client_email' field).")
        ok = False

    console.print()
    if ok:
        console.print("[bold green]All checks passed.[/bold green]")
    else:
        console.print("[bold red]Some checks failed — fix the issues above before running `ebcprep sync`.[/bold red]")
        sys.exit(1)


def main() -> None:  # pragma: no cover
    cli()


if __name__ == "__main__":  # pragma: no cover
    main()
