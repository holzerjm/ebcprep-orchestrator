from __future__ import annotations

import logging
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Callable

from ebcprep.config import Settings
from ebcprep.nlm import Nlm, NlmFacadeError, ServiceError, ValidationError
from ebcprep.sheets import MeetingRow, read_meeting_rows
from ebcprep.state import State, compute_row_id, now_iso

log = logging.getLogger("ebcprep.orchestrator")

ProgressFn = Callable[[str], None]


@dataclass
class SyncStats:
    rows_total: int = 0
    rows_processed: int = 0          # complete rows we acted on (incl. skipped-because-already-synced)
    rows_skipped: int = 0            # incomplete rows
    rows_already_synced: int = 0     # complete rows that were already in state DB
    sources_added: int = 0
    notebooks_created: int = 0
    invites_sent: int = 0
    errors: list[tuple[int, str]] = field(default_factory=list)  # (row_index, message)


@dataclass
class MindMapStats:
    execs_total: int = 0       # execs considered (after only_exec filter)
    skipped: int = 0           # already had a mind map and not regenerating
    deleted: int = 0           # old mind maps deleted prior to regeneration
    created: int = 0           # new mind maps created (not counting regenerations)
    regenerated: int = 0       # delete + create as a single regeneration
    errors: list[tuple[str, str]] = field(default_factory=list)  # (exec_name, message)


def _render(template: str, **kwargs: str) -> str:
    try:
        return template.format(**kwargs)
    except (KeyError, IndexError) as e:
        log.warning("Template missing key %s; using raw template '%s'", e, template)
        return template


def _first_present(values) -> str | None:
    """Return the first truthy string from an iterable, or None if all are empty."""
    for v in values:
        if v:
            return v
    return None


def sync(
    settings: Settings,
    state: State,
    nlm: Nlm,
    *,
    dry_run: bool = False,
    only_exec: str | None = None,
    progress: ProgressFn | None = None,
) -> SyncStats:
    """Read the feeder sheet, ensure a notebook per executive, add new sources idempotently."""

    def emit(msg: str) -> None:
        log.info(msg)
        if progress:
            progress(msg)

    stats = SyncStats()

    emit("Reading feeder sheet…")
    rows = read_meeting_rows(settings.service_account_json, settings.sheet_id, settings.sheet_tab)
    stats.rows_total = len(rows)
    emit(f"Read {len(rows)} data rows.")

    # Group by exec, preserving sheet order so logs read top-to-bottom.
    by_exec: "OrderedDict[str, list[MeetingRow]]" = OrderedDict()
    for r in rows:
        if not r.is_complete():
            stats.rows_skipped += 1
            log.debug("row %d skipped (missing %s)", r.row_index, ", ".join(r.missing_fields()))
            continue
        if only_exec and r.exec_name.strip().lower() != only_exec.strip().lower():
            continue
        by_exec.setdefault(r.exec_name, []).append(r)

    if not by_exec:
        emit("Nothing to do — no complete rows match the filter.")
        return stats

    # Pre-fetch the notebook list once so we can match existing notebooks by title.
    if not dry_run:
        emit("Fetching existing notebooks from NotebookLM…")
        try:
            existing_notebooks = nlm.list_notebooks()
        except (ServiceError, NlmFacadeError) as e:
            stats.errors.append((0, f"list_notebooks failed: {e}"))
            return stats
        notebooks_by_title = {
            (nb.get("title") or "").strip(): nb for nb in existing_notebooks
        }
    else:
        notebooks_by_title = {}

    for exec_name, exec_rows in by_exec.items():
        _process_exec(
            exec_name=exec_name,
            exec_rows=exec_rows,
            notebooks_by_title=notebooks_by_title,
            settings=settings,
            state=state,
            nlm=nlm,
            stats=stats,
            dry_run=dry_run,
            emit=emit,
        )

    return stats


def _process_exec(
    *,
    exec_name: str,
    exec_rows: list[MeetingRow],
    notebooks_by_title: dict[str, dict],
    settings: Settings,
    state: State,
    nlm: Nlm,
    stats: SyncStats,
    dry_run: bool,
    emit: ProgressFn,
) -> None:
    # Resolve email; warn if multiple appear for the same exec name.
    emails = {r.exec_email for r in exec_rows if r.exec_email}
    primary_email = next(iter(emails)) if emails else None
    if len(emails) > 1:
        stats.errors.append((
            exec_rows[0].row_index,
            f"Exec '{exec_name}' has multiple emails in the sheet "
            f"({sorted(emails)}); using {primary_email}",
        ))

    # EA / COS emails — optional, take first non-empty across the exec's rows.
    ea_email = _first_present(r.ea_email for r in exec_rows)
    cos_email = _first_present(r.cos_email for r in exec_rows)

    notebook_title = _render(settings.notebook_title_template, exec=exec_name)
    emit("")
    emit(
        f"[{exec_name}] notebook='{notebook_title}' email={primary_email}"
        + (f" ea={ea_email}" if ea_email else "")
        + (f" cos={cos_email}" if cos_email else "")
    )

    notebook_id = _resolve_notebook(
        exec_name=exec_name,
        notebook_title=notebook_title,
        notebooks_by_title=notebooks_by_title,
        state=state,
        nlm=nlm,
        stats=stats,
        dry_run=dry_run,
        emit=emit,
    )
    if not notebook_id:
        return

    # Persist exec record so subsequent runs can short-circuit the lookup.
    if not dry_run:
        state.upsert_executive(
            name=exec_name,
            email=primary_email,
            ea_email=ea_email,
            cos_email=cos_email,
            notebook_id=notebook_id,
            notebook_title=notebook_title,
        )

    _ensure_share(
        notebook_id=notebook_id,
        exec_name=exec_name,
        email=primary_email,
        ea_email=ea_email,
        cos_email=cos_email,
        settings=settings,
        state=state,
        nlm=nlm,
        stats=stats,
        dry_run=dry_run,
        emit=emit,
    )

    _ensure_default_sources(
        notebook_id=notebook_id,
        settings=settings,
        state=state,
        nlm=nlm,
        stats=stats,
        dry_run=dry_run,
        emit=emit,
    )

    for r in exec_rows:
        _process_row(
            row=r,
            notebook_id=notebook_id,
            settings=settings,
            state=state,
            nlm=nlm,
            stats=stats,
            dry_run=dry_run,
            emit=emit,
        )


def _resolve_notebook(
    *,
    exec_name: str,
    notebook_title: str,
    notebooks_by_title: dict[str, dict],
    state: State,
    nlm: Nlm,
    stats: SyncStats,
    dry_run: bool,
    emit: ProgressFn,
) -> str | None:
    # Cached in our state DB?
    cached = state.get_executive(exec_name)
    if cached and cached.get("notebook_id"):
        emit(f"  · using cached notebook {cached['notebook_id']}")
        return cached["notebook_id"]

    # Already exists in NotebookLM (created out-of-band, or by a prior run before the DB existed)?
    nb = notebooks_by_title.get(notebook_title.strip())
    if nb:
        nb_id = nb.get("id") or nb.get("notebook_id")
        emit(f"  · matched existing notebook by title → {nb_id}")
        return nb_id

    if dry_run:
        emit(f"  · would create notebook '{notebook_title}'")
        stats.notebooks_created += 1
        return "<dry-run-id>"

    emit(f"  · creating notebook '{notebook_title}'…")
    try:
        created = nlm.create_notebook(notebook_title)
    except (ServiceError, ValidationError) as e:
        stats.errors.append((0, f"create_notebook('{notebook_title}') failed: {e}"))
        return None
    nb_id = created.get("notebook_id") or created.get("id")
    if not nb_id:
        stats.errors.append((0, f"create_notebook returned no id: {created}"))
        return None
    stats.notebooks_created += 1
    emit(f"  · created notebook {nb_id}")
    notebooks_by_title[notebook_title.strip()] = {"id": nb_id, "title": notebook_title}
    return nb_id


def _ensure_share(
    *,
    notebook_id: str,
    exec_name: str,
    email: str | None,
    ea_email: str | None,
    cos_email: str | None,
    settings: Settings,
    state: State,
    nlm: Nlm,
    stats: SyncStats,
    dry_run: bool,
    emit: ProgressFn,
) -> None:
    """Invite the executive (unless skipped), EA, COS, plus every always-collaborator.

    EA and COS invites are NOT subject to `--no-invite-execs`/`EBCPREP_SKIP_EXEC_INVITE` —
    that flag is about the operator opting out of inviting the exec themself
    (e.g. when access is managed via a shared mailing list in always_collaborators).
    EA and COS, when present in the sheet, are always invited.
    """

    # Build the invite list. Each entry is (email, role, label) where label is
    # "exec" / "ea" / "cos" / "always" — used for log clarity and exec bookkeeping.
    invitees: list[tuple[str, str, str]] = []
    seen: set[str] = set()  # case-folded emails already queued; prevent dup queueing.

    def _enqueue(addr: str | None, role: str, label: str) -> None:
        if not addr:
            return
        key = addr.strip().lower()
        if key in seen:
            return
        seen.add(key)
        invitees.append((addr, role, label))

    if email and not settings.skip_exec_invite:
        _enqueue(email, settings.share_role, "exec")
    elif email and settings.skip_exec_invite:
        emit(f"  · skipping exec invite for {email} (EBCPREP_SKIP_EXEC_INVITE=true)")
        seen.add(email.strip().lower())  # still suppress duplicates further down

    # EA and COS — invited if present, regardless of skip_exec_invite. Same role as exec.
    _enqueue(ea_email, settings.share_role, "ea")
    _enqueue(cos_email, settings.share_role, "cos")

    for c in settings.always_collaborators:
        _enqueue(c.email, c.role, "always")

    if not invitees:
        return

    for inv_email, inv_role, label in invitees:
        if dry_run:
            emit(f"  · would invite {inv_email} as {inv_role} ({label})")
            continue
        try:
            invited, msg = nlm.ensure_collaborator(notebook_id, inv_email, role=inv_role)
        except (ServiceError, ValidationError) as e:
            stats.errors.append((0, f"share_invite('{inv_email}') failed: {e}"))
            continue
        if invited:
            stats.invites_sent += 1
            if label == "exec":
                state.upsert_executive(name=exec_name, shared_at=now_iso())
            emit(f"  · {msg}")
        else:
            emit(f"  · {msg} (no-op)")


def _ensure_default_sources(
    *,
    notebook_id: str,
    settings: Settings,
    state: State,
    nlm: Nlm,
    stats: SyncStats,
    dry_run: bool,
    emit: ProgressFn,
) -> None:
    """Add every default source to this notebook if not already present."""
    for ds in settings.default_sources:
        if state.has_default_source(notebook_id, ds.url):
            continue
        title = ds.title or "Default Source"
        if dry_run:
            emit(f"  · would add default source [{title}]  ←  {ds.url}")
            stats.sources_added += 1
            continue
        emit(f"  · adding default source [{title}]…")
        try:
            result = nlm.add_url_source(
                notebook_id, ds.url, title=title, wait=True, wait_timeout=300.0,
            )
        except (ServiceError, ValidationError) as e:
            stats.errors.append((0, f"add_default_source({ds.url}) failed: {e}"))
            continue
        source_id = result.get("source_id") or result.get("id")
        if source_id and ds.title:
            try:
                nlm.rename_source(notebook_id, source_id, ds.title)
            except (ServiceError, ValidationError) as e:
                log.warning("rename of default source failed: %s", e)
        state.insert_default_source(
            notebook_id=notebook_id,
            doc_url=ds.url,
            source_id=source_id,
            source_title=title,
        )
        stats.sources_added += 1


def _process_row(
    *,
    row: MeetingRow,
    notebook_id: str,
    settings: Settings,
    state: State,
    nlm: Nlm,
    stats: SyncStats,
    dry_run: bool,
    emit: ProgressFn,
) -> None:
    stats.rows_processed += 1
    row_id = compute_row_id(row.exec_name, row.doc_url)

    if state.has_meeting(row_id):
        stats.rows_already_synced += 1
        return

    source_title = _render(
        settings.source_title_template,
        company=row.company or "(no company)",
        date=row.meeting_date,
        start=row.start_time,
        end=row.end_time,
    )

    if dry_run:
        emit(f"  · would add source [{source_title}]  ←  {row.doc_url}")
        stats.sources_added += 1
        return

    emit(f"  · adding source [{source_title}]…")
    try:
        result = nlm.add_url_source(
            notebook_id, row.doc_url, title=source_title, wait=True, wait_timeout=300.0,
        )
    except (ServiceError, ValidationError) as e:
        stats.errors.append((row.row_index, f"add_source({row.doc_url}) failed: {e}"))
        return

    source_id = result.get("source_id") or result.get("id")
    if source_id:
        # `add_source` accepts a title, but NotebookLM sometimes overrides it with
        # the doc's own title. Force-rename to keep titles consistent in the UI.
        try:
            nlm.rename_source(notebook_id, source_id, source_title)
        except (ServiceError, ValidationError) as e:
            log.warning("rename_source failed (kept default title): %s", e)

    state.insert_meeting(
        row_id=row_id,
        exec_name=row.exec_name,
        company=row.company,
        doc_url=row.doc_url,
        meeting_date=row.meeting_date,
        start_time=row.start_time,
        end_time=row.end_time,
        notebook_id=notebook_id,
        source_id=source_id,
        source_title=source_title,
    )
    stats.sources_added += 1


# ============================================================================
# Mind-map generation
# ============================================================================


def generate_mind_maps(
    state: State,
    nlm: Nlm,
    *,
    dry_run: bool = False,
    only_exec: str | None = None,
    regenerate: bool = False,
    title: str = "Mind Map",
    progress: ProgressFn | None = None,
) -> MindMapStats:
    """Generate (or regenerate) a mind map for each executive notebook.

    By default, execs that already have a mind map (per state DB) are skipped.
    With `regenerate=True`, every existing mind map is deleted and recreated.

    Mind-map creation is synchronous in the underlying API: the call returns
    only after the mind map is saved (typically 30s–2min depending on source
    count). We therefore process execs sequentially.
    """

    def emit(msg: str) -> None:
        log.info(msg)
        if progress:
            progress(msg)

    stats = MindMapStats()

    execs = state.list_executives()
    if only_exec:
        wanted = only_exec.strip().lower()
        execs = [e for e in execs if e["name"].strip().lower() == wanted]

    stats.execs_total = len(execs)
    if not execs:
        emit("No executives in the state DB. Run `ebcprep sync` first.")
        return stats

    for e in execs:
        _process_mind_map(
            executive=e,
            state=state,
            nlm=nlm,
            stats=stats,
            dry_run=dry_run,
            regenerate=regenerate,
            title=title,
            emit=emit,
        )

    return stats


def _process_mind_map(
    *,
    executive: dict,
    state: State,
    nlm: Nlm,
    stats: MindMapStats,
    dry_run: bool,
    regenerate: bool,
    title: str,
    emit: ProgressFn,
) -> None:
    name = executive["name"]
    notebook_id = executive.get("notebook_id")
    cached_mm_id = executive.get("mind_map_artifact_id")

    if not notebook_id:
        stats.errors.append((name, "no notebook_id in state — sync first"))
        return

    emit("")
    emit(f"[{name}] notebook={notebook_id}")

    # Find current mind maps on the notebook (source of truth — DB might be
    # stale if the user deleted the artifact in NotebookLM directly).
    try:
        existing = nlm.list_mind_maps(notebook_id)
    except (ServiceError, NlmFacadeError) as ex:
        stats.errors.append((name, f"list_mind_maps failed: {ex}"))
        return

    has_existing = bool(existing)
    if has_existing and not regenerate:
        # Sync DB with reality if it was unaware of the existing mind map.
        if existing[0].get("artifact_id") and not cached_mm_id and not dry_run:
            state.set_mind_map(name, existing[0]["artifact_id"])
        emit(f"  · already has mind map ({len(existing)}); skipping (use --regenerate to rebuild)")
        stats.skipped += 1
        return

    # Delete any existing mind maps before regenerating.
    if has_existing and regenerate:
        for mm in existing:
            mm_id = mm.get("artifact_id")
            if not mm_id:
                continue
            if dry_run:
                emit(f"  · would delete existing mind map {mm_id}")
                stats.deleted += 1
                continue
            try:
                nlm.delete_artifact(notebook_id, mm_id)
                stats.deleted += 1
                emit(f"  · deleted old mind map {mm_id}")
            except (ServiceError, ValidationError) as ex:
                stats.errors.append((name, f"delete_artifact({mm_id}) failed: {ex}"))
                # Continue — failing to delete shouldn't block creation; old
                # one will just sit alongside the new.

    # Create the new mind map.
    if dry_run:
        emit(f"  · would create mind map titled '{title}'")
        if has_existing and regenerate:
            stats.regenerated += 1
        else:
            stats.created += 1
        return

    emit(f"  · generating mind map (this can take 30s–2min)…")
    try:
        result = nlm.create_mind_map(notebook_id, title=title)
    except (ServiceError, ValidationError) as ex:
        stats.errors.append((name, f"create_mind_map failed: {ex}"))
        # Best-effort: clear any stale DB pointer since the NotebookLM state
        # may now be inconsistent.
        if regenerate and cached_mm_id:
            state.set_mind_map(name, None)
        return

    artifact_id = result.get("artifact_id")
    if not artifact_id:
        stats.errors.append((name, f"create_mind_map returned no artifact_id: {result}"))
        return

    state.set_mind_map(name, artifact_id)
    if has_existing and regenerate:
        stats.regenerated += 1
        emit(f"  · regenerated mind map → {artifact_id}")
    else:
        stats.created += 1
        children = result.get("children_count")
        suffix = f" ({children} top-level branches)" if children else ""
        emit(f"  · created mind map → {artifact_id}{suffix}")
