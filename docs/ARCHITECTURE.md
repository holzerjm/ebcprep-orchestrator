# ebcprep — Architecture

This document describes how **ebcprep** is built: its components, data flow, key design decisions, and the rationale behind them. The intended audience is a developer who needs to extend, debug, or take ownership of the codebase.

For end-user documentation, see [USER_GUIDE.md](./USER_GUIDE.md).

---

## 1. One-paragraph summary

ebcprep is a Python CLI that reconciles a Google Sheet (the "feeder") with a set of NotebookLM notebooks owned by a single Google account. For every meeting row in the sheet it ensures (a) a notebook exists for that meeting's executive, (b) the meeting's prep doc is added as a Drive source, and (c) the executive plus any always-collaborators are invited. State is kept in a local SQLite database so the operation is idempotent — re-running after sheet edits only acts on new or changed rows.

It is a **downstream consumer** of the [`notebooklm-mcp-cli`](https://github.com/jacob-bd/notebooklm-mcp-cli) project, importing its `notebooklm_tools.services.*` API directly rather than subprocessing the `nlm` CLI.

---

## 2. System diagram

```
┌──────────────────────────┐                                   ┌────────────────────────┐
│   Google Sheets (feeder) │                                   │   Google NotebookLM    │
│   - one row per meeting  │                                   │   - one notebook per   │
│   - cols B,D,E,F,H,I,L   │                                   │     executive          │
└───────────┬──────────────┘                                   └────────────▲───────────┘
            │ READ (gspread, service account)                               │
            │                                                               │
            ▼                                                               │
┌──────────────────────────────────────────────────────────────────────────┐│
│                            ebcprep (Python CLI)                          ││
│                                                                          ││
│  ┌──────────┐   ┌─────────┐   ┌─────────────┐   ┌──────────┐             ││
│  │ sheets.py│──▶│ config  │──▶│orchestrator │──▶│  nlm.py  │─────────────┘│
│  │ gspread  │   │ Settings│   │ sync(...)   │   │ facade   │   notebooklm_
│  └──────────┘   └─────────┘   └──────┬──────┘   └──────────┘   tools.services
│                                      │                                    │
│                                      ▼                                    │
│                              ┌──────────────┐                             │
│                              │  state.py    │                             │
│                              │  SQLite DB   │                             │
│                              └──────────────┘                             │
└──────────────────────────────────────────────────────────────────────────┘
```

---

## 3. Key design decisions

### 3.1 Library import, not subprocess

`notebooklm-mcp-cli` exposes both a `nlm` CLI and a Python `notebooklm_tools.services.*` package. We chose to import the latter directly.

- **Why:** several CLI commands (`notebook create`, `source add`, `share invite`) don't expose `--json`, so subprocessing would have meant parsing rich-formatted stdout. The services API returns native typed dicts and raises typed exceptions.
- **Trade-off:** ebcprep is now coupled to the internal API surface of `notebooklm_tools`. If that surface changes (it has stabilized at v0.6.x but is not formally versioned), ebcprep may need updates.
- **Mitigation:** the coupling is isolated to a single facade module ([nlm.py](../ebcprep/nlm.py)). All other ebcprep code talks to the facade.

### 3.2 SQLite state, content-hash deduplication

Every meeting row is identified by `row_id = sha256(exec_name_lowercased | normalized_doc_url)[:16]`. This is the primary key in the `meetings` table.

- **Why content hash, not sheet row index:** rows in the sheet are reordered, inserted, and deleted regularly. A hash over content survives row movement.
- **Why include exec name:** the same Google Doc might be the prep doc for two execs in the same meeting (rare but real); we want it added to *each* exec's notebook, not deduped.
- **URL normalization:** we strip query strings and fragments, fold `/document/d/<id>/edit?...` and `/document/d/<id>/edit#...` to a canonical form. See `normalize_doc_url()` in [state.py](../ebcprep/state.py).

### 3.3 Single-account ownership + sharing

All notebooks are owned by one Google account (the "operator"); executives are added as collaborators via NotebookLM's `share invite`.

- **Why:** removes the need for the operator to be authenticated as each executive in turn. Bulk operations stay simple.
- **Trade-off:** all data sits in one account's NotebookLM. If that account is suspended, every notebook becomes inaccessible.
- **Alternative considered:** a profile-per-exec model where the orchestrator runs as each exec in turn. Rejected: requires every exec to do an SSO login flow inside the script's controlled Chrome, which is operationally fragile.

### 3.4 Two layers of authentication

| Layer       | Purpose                       | Mechanism                          |
|-------------|-------------------------------|------------------------------------|
| Sheets API  | Read-only access to feeder    | GCP service account JSON key       |
| NotebookLM  | Create/edit/share notebooks   | Personal account cookies via `nlm` |

NotebookLM doesn't accept GCP service accounts, hence the split. The Sheets side is unattended (cookies don't expire). The NotebookLM cookies expire every 2–4 weeks and require an interactive `nlm login`.

### 3.5 Idempotent everywhere

Every write operation can be safely re-run:

- **Notebook creation:** before creating, we check the local DB for the exec; if missing, we list NotebookLM and look for a notebook with the matching title. Only create if neither found.
- **Source addition:** before adding, we check `meetings.row_id`; if present, skip.
- **Default source addition:** before adding, we check `default_sources` (notebook_id, normalized_url) primary key.
- **Collaborator invite:** before inviting, we call `share_status` and check if the email is already present.

This means a partial run (network failure, user Ctrl-C, OS sleep) is safe — re-running picks up where it left off.

---

## 4. Project layout

```
ebcprep-orchestrator/
├── pyproject.toml          # uv-managed Python project (Python 3.11+)
├── .env.example            # template for runtime config
├── defaults.toml.example   # template for always_collaborator / default_source
├── README.md               # quickstart + index
├── docs/
│   ├── USER_GUIDE.md       # this directory's user-facing doc
│   └── ARCHITECTURE.md     # this file
├── ebcprep/
│   ├── __init__.py         # __version__
│   ├── __main__.py         # `python -m ebcprep` entry point
│   ├── cli.py              # Click commands: sync, status, execs, meetings, doctor
│   ├── config.py           # Settings dataclass, .env + defaults.toml loader
│   ├── nlm.py              # Facade over notebooklm_tools.services
│   ├── orchestrator.py     # The sync algorithm
│   ├── sheets.py           # gspread reader, MeetingRow, validators
│   └── state.py            # SQLite schema + helpers
└── data/                   # runtime state (SQLite, logs); gitignored
    └── ebcprep.db
```

---

## 5. Module responsibilities

### [config.py](../ebcprep/config.py)

Loads configuration from two places:

1. **`.env`** — runtime settings (paths, IDs, profile name, share role, skip-flag). Read with `python-dotenv`.
2. **`defaults.toml`** — `always_collaborator` and `default_source` lists. Read with `tomllib` (stdlib, Python 3.11+). Optional; missing file = empty.

Returns a frozen `Settings` dataclass. Validates: service-account file exists, share role ∈ {editor, viewer}, default-source URLs are http(s), collaborator emails contain `@`, roles are valid.

Three immutable value types:
- `Settings` — top-level config bag.
- `Collaborator` — `(email, role)`.
- `DefaultSource` — `(url, title?)`.

### [sheets.py](../ebcprep/sheets.py)

Reads cells `A1:N` from the configured worksheet using `gspread` + a service-account-scoped credential. Returns one `MeetingRow` per data row.

Validation lives here, not in the orchestrator:
- `_is_valid_doc_url`: must be http(s), must contain a Google doc/sheet/slide ID, must not contain a second http(s) (catches accidental URL concatenation), must not be a placeholder string.
- `_is_valid_email`: contains `@`, has a TLD-like part after it.
- `_is_placeholder`: case-insensitive match against `{NA, N/A, TBD, TBA, none, -, —}`.
- `_maybe_email`: returns the email if valid, else None — used for *optional* email columns (EA, COS) so placeholders and VLOOKUP fallbacks become "absent" without raising.

`MeetingRow.is_complete()` returns True only if all three of (exec name, valid doc URL, valid email) pass. EA and COS emails are *not* part of the completeness check — their absence does not block a row. `MeetingRow.missing_fields()` returns human-readable reasons for verbose logging.

Columns mapped: B → company, D → meeting_date, E → start_time, F → end_time, H → exec_name, I → doc_url, L → exec_email, M → ea_email (optional), N → cos_email (optional).

Read-only scope (`spreadsheets.readonly`) is requested — we never write back to the sheet.

### [state.py](../ebcprep/state.py)

Owns the SQLite schema and provides typed helpers. No business logic — just persistence.

Schema:

```sql
executives        (name PK, email, ea_email, cos_email, notebook_id, notebook_title,
                   created_at, shared_at, last_seen_at,
                   mind_map_artifact_id, mind_map_generated_at)
meetings          (row_id PK, exec_name, company, doc_url, meeting_date, start_time, end_time,
                   notebook_id, source_id, source_title, added_at)
sync_runs         (id PK AUTOINCREMENT, started_at, finished_at, rows_processed, sources_added,
                   notebooks_created, invites_sent, errors_count, notes)
default_sources   (notebook_id, norm_doc_url) composite PK,
                   doc_url, source_id, source_title, added_at
```

`mind_map_artifact_id` is populated by `ebcprep mindmaps`; nullable for execs that haven't had a mind map generated yet. The columns are added by an `ALTER TABLE` migration in `_init_schema`, which checks `PRAGMA table_info(executives)` first so it's idempotent across re-runs and pre-existing DBs.

`ea_email` and `cos_email` are populated from sheet columns M and N respectively during sync. Both are optional — execs without an EA or COS just have nulls there. The same `ALTER TABLE` migration pattern adds them to pre-existing DBs.

Indexes on `meetings(exec_name)` and `meetings(meeting_date)` for the `meetings <exec>` CLI command.

Connection-per-call pattern (no shared connection); we don't expect concurrent access, and SQLite's auto-locking handles the rare case of an old run still wrapping up while a new one starts.

### [nlm.py](../ebcprep/nlm.py)

The only module that imports from `notebooklm_tools`. Provides:

- A `session(profile)` context manager that builds an authenticated `NotebookLMClient` from a saved `nlm` profile and yields an `Nlm` facade.
- An `Nlm` class with one method per operation we need: `list_notebooks`, `find_notebook_by_title`, `create_notebook`, `add_url_source`, `rename_source`, `share_status`, `is_collaborator`, `ensure_collaborator`, `list_mind_maps`, `create_mind_map`, `delete_artifact`.

`ensure_collaborator(notebook_id, email, role)` is the idempotency wrapper around the invite API: it short-circuits to a no-op if the email is already a collaborator, and returns `(invited: bool, message: str)` so the caller can decide whether to update state.

`list_mind_maps(notebook_id)` calls `studio.get_studio_status` and filters for `type == "mind_map"`. Used to detect existing artifacts before creating new ones.

`create_mind_map(notebook_id, title)` wraps `studio.create_artifact(... "mind_map" ...)`. The underlying call is **synchronous** and internally does a generate→save sequence; it blocks for the duration of NotebookLM's mind-map computation (typically 30s–2min). No polling required from us.

Re-exports `ServiceError`, `ValidationError`, `NotFoundError` so callers don't need to import from `notebooklm_tools` themselves.

### [orchestrator.py](../ebcprep/orchestrator.py)

The sync algorithm and mind-map runner. Pure orchestration — no I/O of its own; it composes the `sheets`, `nlm`, and `state` modules.

Public entry points:

- `sync(settings, state, nlm, *, dry_run, only_exec, progress) -> SyncStats` — main per-meeting reconciliation pipeline.
- `generate_mind_maps(state, nlm, *, dry_run, only_exec, regenerate, title, progress) -> MindMapStats` — derived-artifact generation. Iterates execs in the state DB rather than the sheet (sheet → DB happens during `sync`).

`SyncStats` collects counts (rows processed, notebooks created, sources added, invites sent) plus a list of `(row_index, error_message)` tuples. `MindMapStats` collects (execs_total, skipped, deleted, created, regenerated) plus `(exec_name, error_message)` tuples. The CLI uses these for the end-of-run summary.

Internal structure (top-down):

```
sync()
├── read sheet, group rows by exec_name (preserving sheet order)
├── pre-fetch all existing notebooks (one API call) for title-based matching
└── for each exec:
    _process_exec()
    ├── aggregate primary_email / ea_email / cos_email across rows (first non-empty)
    ├── _resolve_notebook()   ← cache → existing-by-title → create
    ├── upsert_executive()    ← persist exec + ea + cos
    ├── _ensure_share()       ← invite exec (unless skipped), EA, COS, always-collaborators
    ├── _ensure_default_sources()  ← add default sources if not already present
    └── for each row:
        _process_row()
        └── if row_id not in DB → add source, rename, persist
```

`_ensure_share` deduplicates invites by case-folded email — useful when, say, the EA is also listed as an always-collaborator, or the exec themself is in the always-list. EA and COS invites are NOT subject to `skip_exec_invite`; that flag is specifically about the operator opting out of inviting *the executive*, not their support staff.

Errors mid-loop are caught per-row and recorded in `stats.errors`; processing continues with the next row. A failure on one exec does not block the others.

### [cli.py](../ebcprep/cli.py)

Click-based command dispatcher. Seven commands: `sync`, `mindmaps`, `status`, `execs`, `meetings`, `doctor`, `export`. All share a `--env-file` option for pointing at non-default `.env` paths.

`sync` accepts `--dry-run`, `--only-exec`, `--no-invite-execs`. The last one uses `dataclasses.replace` to override the `Settings.skip_exec_invite` field at runtime.

`mindmaps` accepts `--dry-run`, `--only-exec`, `--regenerate`, `--title`. It composes naturally with `sync` (`ebcprep sync && ebcprep mindmaps`) but is a separate command because mind-map generation is slow (~30s–2min per notebook), failure-prone in ways that shouldn't block source ingestion, and only needs to run after sources change — not on every sync.

`doctor` performs three checks: nlm authentication, list-notebooks call, sheet read. Also dumps the loaded `defaults.toml` content so the operator can verify what would be applied.

`status` includes a Mind-map column (✓ / —) so operators can see at a glance which execs still need a mind map.

`execs --json` emits a JSON array of executives with their notebook URLs and meta — handy for piping to `jq` or another tool.

`export` writes `portal/data.js` (or `.json`) — see "The static portal" section below.

All output uses `rich` for color and tables.

---

## 6. The sync algorithm in detail

This is the heart of the tool. Pseudocode:

```python
rows = read_sheet()                                   # list[MeetingRow]
groups = group_by(rows, key=exec_name, where=is_complete)
notebooks_by_title = nlm.list_notebooks() → {title: nb}

for exec_name, exec_rows in groups:
    # 1. Resolve notebook
    notebook_id = state.get(exec_name).notebook_id
                  or notebooks_by_title.get(notebook_title).id
                  or nlm.create_notebook(notebook_title).notebook_id
    state.upsert_executive(exec_name, ..., notebook_id)

    # 2. Ensure access
    if email and not skip_exec_invite:
        nlm.ensure_collaborator(notebook_id, email, role=share_role)
    for c in always_collaborators:
        nlm.ensure_collaborator(notebook_id, c.email, role=c.role)

    # 3. Ensure default sources
    for ds in default_sources:
        if not state.has_default_source(notebook_id, ds.url):
            nlm.add_url_source(notebook_id, ds.url, title=ds.title)
            state.insert_default_source(notebook_id, ds.url, ...)

    # 4. Per-meeting sources
    for row in exec_rows:
        row_id = sha256(exec_name | normalized_url)
        if state.has_meeting(row_id):
            continue  # already synced
        result = nlm.add_url_source(notebook_id, row.doc_url, title=source_title, wait=True)
        nlm.rename_source(notebook_id, result.source_id, source_title)
        state.insert_meeting(row_id, ..., source_id=result.source_id)
```

A few subtleties:

- **`wait=True` on add_url_source.** Drive sources require NotebookLM to fetch and process the doc; the call won't return source metadata until processing completes. Without `wait`, the rename would race the processing and silently fail. This is what makes the full sync slow (~30s per source).

- **Rename after add.** `add_url_source` accepts `title=`, but in practice NotebookLM frequently overrides it with the doc's own title once processing completes. The follow-up `rename_source` ensures the title we want sticks.

- **`only_exec` filter.** Implemented by case-insensitive comparison after grouping, so passing a partial or wrong name simply yields zero matches (no error).

- **`dry_run`.** Threaded through to every subprocess via a flag rather than a stub `nlm`. Side effects (state writes, NotebookLM writes) are skipped; the stats are still updated as if the writes had happened so the summary is accurate.

---

## 7. Data flow: a single meeting row

```
Sheet row (e.g. row 7)
  ↓ gspread.get('A1:L', value_render_option='FORMATTED_VALUE')
MeetingRow(row_index=7, exec_name='Chris Wright', doc_url='https://docs.google.com/...', ...)
  ↓ MeetingRow.is_complete() == True
  ↓ compute_row_id(exec_name, normalize_doc_url(doc_url)) == 'a1b2c3d4...'
  ↓ state.has_meeting('a1b2c3d4...') == False  → process
  ↓ render source_title from template
  ↓ nlm.add_url_source(notebook_id, doc_url, title=source_title, wait=True)
notebooklm_tools.services.sources.add_source
  ↓ NotebookLMClient.add_url_source (HTTP RPC)
  ↓ NotebookLM processes the Drive doc (~30s)
AddSourceResult{source_type='url', source_id='src-uuid', title='...'}
  ↓ nlm.rename_source(notebook_id, 'src-uuid', source_title)
RenameResult{source_id='src-uuid', title='Acme — 05/12/2026 9:00 AM–9:30 AM'}
  ↓ state.insert_meeting(row_id, ..., source_id='src-uuid', ...)
SQLite row in `meetings` with row_id = 'a1b2c3d4...'
```

The next sync starts at `state.has_meeting(row_id) == True` and short-circuits.

---

## 8. Authentication model

### 8.1 NotebookLM (the operator's account)

ebcprep does not implement any NotebookLM auth itself. It calls `AuthManager(profile).load_profile()` from `notebooklm_tools.core.auth`, which reads cached credentials from `~/.notebooklm-mcp-cli/profiles/<profile>/auth.json`. Those credentials are populated by an interactive `nlm login --profile <name>` run (Chrome-DevTools-Protocol cookie capture).

If the profile doesn't exist or the cookies are expired, every operation will fail with a `ServiceError` from the NotebookLM API. Recovery is to re-run `nlm login`.

### 8.2 Sheets API (service account)

The service account JSON key path is in `EBCPREP_SERVICE_ACCOUNT_JSON`. We use it once per sync to instantiate a `gspread.Client`:

```python
creds = Credentials.from_service_account_file(path, scopes=["...spreadsheets.readonly"])
gc = gspread.authorize(creds)
```

The service account must be granted Viewer access on the spreadsheet via the standard "Share" dialog using its `client_email` (visible in the JSON file).

### 8.3 No secrets in process arguments

The service-account path is passed via env var (`.env`), the NotebookLM cookies live on disk under `~/.notebooklm-mcp-cli/`, and the sheet ID is non-secret. Process listings (`ps`) reveal nothing sensitive.

---

## 9. Configuration model

Configuration has three layers, each overriding the one above:

| Layer    | Mechanism                  | Examples                                           |
|----------|----------------------------|----------------------------------------------------|
| Defaults | Hard-coded in `config.py`  | Notebook title template, share role default        |
| File     | `.env` and `defaults.toml` | Service account path, sheet ID, always-collabs     |
| Runtime  | CLI flags                  | `--dry-run`, `--only-exec`, `--no-invite-execs`    |

Frozen dataclass design means runtime overrides happen via `dataclasses.replace(settings, ...)` rather than mutating the existing instance. This keeps the `Settings` value immutable for the duration of one operation.

---

## 10. Error handling philosophy

**Three classes of failure:**

1. **Setup failures** (config invalid, profile missing, sheet unreadable) — fail fast, exit non-zero, surface a clear message. These block the entire run because there's nothing useful to do without them.

2. **Per-row failures** (one source's add_url_source fails, one invite fails) — caught at the row level, recorded in `stats.errors`, processing continues. The CLI prints these at the end and exits non-zero so cron / nohup runs can detect partial failure.

3. **Idempotent collisions** (notebook already exists, collaborator already invited) — not failures at all; treated as no-ops with a "(no-op)" log line. The local state DB is updated to reflect reality.

**Error types caught:** all `ServiceError` and `ValidationError` from the `notebooklm_tools` services layer, plus the local `NlmFacadeError` for missing profiles. Other exceptions (programming errors) propagate so they're visible in logs.

---

## 11. Idempotency in detail

Every sync answers two questions for each meeting row:

1. **Is this row already in our DB?** If yes, skip.
2. **Does this row's notebook already exist?** Check (a) the DB, (b) NotebookLM by title.

The DB is the source of truth for "what we've done." NotebookLM is queried on every run as a sanity check in case the DB and remote state drift (e.g. someone deletes a notebook manually).

What happens if the DB is deleted? The next sync:
- finds 0 cached executives,
- pre-fetches all notebooks from NotebookLM,
- for each exec, matches the existing notebook by title,
- for each meeting, **considers the row "new"** because the DB has no record of it,
- attempts to add the source — NotebookLM does not deduplicate sources, so this would result in duplicates.

**Implication:** the DB matters. If you genuinely need to re-sync from scratch, also delete the sources in NotebookLM (via the web UI or `nlm`).

What happens if a meeting row in the sheet is **edited** (e.g. doc URL changes)?
- The new doc URL produces a new `row_id` (different hash).
- The orchestrator treats it as a new row and adds the new doc as a source.
- The old source is **not removed** — meeting history is preserved.

This is by design: an executive may want to look back at "what was the prep doc when we first scheduled this meeting" vs. "what is it now."

---

## 12. Performance

**First run, ~170 sources:**
- Sheet read: 1 second
- Per source: ~30s (NotebookLM processing time, mostly network-bound)
- Notebook creates: 26 × ~2s = ~1 min
- Invites: 26 × ~1s = ~30s
- **Total: ~1.5–2.5 hours**

**Subsequent runs (no new rows):**
- Sheet read: 1 second
- Notebook list: 1 second
- Per row: SQLite lookup, ~0 time
- **Total: ~3 seconds**

**Subsequent runs (5 new rows):**
- ~3 seconds + 5 × 30s = ~3 minutes

The sequential per-source wait is the dominant cost. We don't parallelize because:
- NotebookLM rate-limits aggressively on concurrent source-add requests.
- The CSRF token rotates per-request and concurrent calls increase the risk of token-replay errors.

---

## 13. Extension points

### Adding a new feature to a notebook

E.g. "also generate a Studio briefing doc when a new meeting is added."

1. Add a method to [nlm.py](../ebcprep/nlm.py) that calls `notebooklm_tools.services.studio.create_artifact(...)`.
2. Decide whether the operation is per-row (call from `_process_row()`), per-exec (call from `_process_exec()`), or a separate post-pass (new top-level function like `generate_mind_maps`, plus a new CLI command). The mind-map feature is a good template — it's a separate post-pass because it's slow and only needs to run after sources change.
3. Track artifact IDs in a new column on `executives` (one-per-exec) or a new `meeting_artifacts` table (one-per-row) so re-runs don't regenerate. Use the `ALTER TABLE … ADD COLUMN` migration pattern in `_init_schema` (see how `mind_map_artifact_id` is added).

### Adding a new validation rule

Edit [sheets.py](../ebcprep/sheets.py): add to `_is_placeholder` set or to `_is_valid_doc_url` logic. The orchestrator picks it up automatically via `MeetingRow.is_complete()`.

### Adding a new CLI command

Add a function decorated with `@cli.command()` in [cli.py](../ebcprep/cli.py). Use `_load_settings_or_exit(ctx.obj["env_file"])` to get a `Settings`. Most commands won't need an `nlm` session — only sync does.

### The static portal (built)

A small static portal lives in [`portal/`](../portal/). It's a single HTML file (Tailwind via CDN, no build step) that consumes a generated `portal/data.js` containing every executive's notebook URL, meeting list, and the default-sources list.

**Pieces:**
- [`portal/index.html`](../portal/index.html) — page markup + render JS. Hardcoded resource links (Briefing Center stats, room schedule, EBC team Slack, EBC team email) live in this file; edit there to change them.
- `portal/data.js` — generated by `ebcprep export`. Defines `window.EBCPREP_DATA = { generated_at, default_sources, executives }`. Gitignored.

**Why `data.js` instead of `data.json`:** the portal needs to work when opened directly via `file://` (operator double-clicks `index.html`). Browsers block `fetch()` to local JSON files from `file://` for CORS reasons, but `<script src="data.js">` is fine. The wrapper turns the same JSON payload into a JS assignment that's load-time executable.

**Export logic** (`_build_export_payload` in [cli.py](../ebcprep/cli.py)):
- Iterates `state.list_executives()`, skipping any without a `notebook_id`.
- For each, joins meetings via `state.list_meetings_for_exec`.
- Adds `notebook_url` derived from `notebook_id`.
- Includes the `default_sources` list straight from `Settings`.

**Sharing:** the portal can be a zip mailed around, dropped on an S3 bucket, served by `python -m http.server`, or hosted on a private GitHub Pages — it's three files (`index.html`, `data.js`, plus the Tailwind CDN script that's loaded on first open).

### Phase 2: live FastAPI portal

The `[portal]` extra in `pyproject.toml` reserves `fastapi`, `uvicorn`, and `jinja2` for a future live version. That'd add: a "Sync now" button that calls `orchestrator.sync()` directly, Google-OAuth gating with an email allow-list, and live data without manual `ebcprep export` runs. Bind to `127.0.0.1` for laptop hosting, or behind a Tailscale node for shared access. The static portal's JS rendering can be reused largely unchanged — the data shape is identical.

---

## 14. Known limitations and trade-offs

| Limitation                                              | Why                                                              | Workaround / Mitigation                          |
|---------------------------------------------------------|------------------------------------------------------------------|--------------------------------------------------|
| Cookies expire every 2–4 weeks                          | NotebookLM has no API; cookies are the only way in              | Re-run `nlm login` when sync starts erroring     |
| Sources are never removed when sheet rows are deleted   | History preservation                                            | Delete manually in NotebookLM if needed          |
| Source titles aren't updated when sheet metadata changes| Title is set once on add, dedup is by URL not title             | Edit titles manually in NotebookLM               |
| One Google account owns everything                      | Multi-account is operationally complex                          | Document who that account is; have a backup plan |
| Sequential, slow first run                              | NotebookLM rate-limits concurrent source-add                    | Use `nohup` and walk away                        |
| Tool-install snapshot becomes stale after code edits   | `uv tool install` copies the source at install time             | Re-run `uv tool install --force --reinstall`     |
| Mind maps don't auto-update when new sources are added  | API has no incremental update; full regen is the only option   | `ebcprep mindmaps --regenerate` on demand        |

---

## 15. Dependencies

| Package                | Why                                                               |
|------------------------|-------------------------------------------------------------------|
| `click`                | CLI argument parsing — chosen over Typer for simpler error model |
| `rich`                 | Pretty terminal output (tables, colors, progress)                |
| `python-dotenv`        | `.env` file loading                                              |
| `gspread`              | Google Sheets API client                                         |
| `google-auth`          | Service-account credential loading                               |
| `notebooklm-mcp-cli`   | NotebookLM client library                                        |
| `tomllib` (stdlib)     | `defaults.toml` parsing — Python 3.11+                           |
| `sqlite3` (stdlib)     | State persistence                                                |

Optional extras:
- `[portal]`: `fastapi`, `uvicorn`, `jinja2` for the future web portal.
- `[dev]`: `pytest` for any future test suite.

Python version pinned at `>=3.11` for `tomllib`.

---

## 16. Glossary (developer-oriented)

- **Executive (exec):** a Red Hat employee who attends customer briefings; identified by name (col H) and email (col L) in the sheet.
- **Meeting row:** one row in the feeder sheet, representing one (exec × customer × date) tuple.
- **Notebook:** a NotebookLM project. One per exec.
- **Source:** a document attached to a notebook. Drive URLs become Drive sources (NotebookLM tracks them and can refresh on Drive changes).
- **Profile (`nlm` sense):** a saved set of NotebookLM credentials in `~/.notebooklm-mcp-cli/profiles/<name>/`.
- **Operator account:** the Google account that owns all the notebooks (configured via the `nlm` profile name).
- **Always-collaborator:** an email always invited to every notebook, defined in `defaults.toml`.
- **Default source:** a URL always added to every notebook, defined in `defaults.toml`.
- **`row_id`:** the 16-char content hash that's the primary key for `meetings` rows. Stable across sheet reorderings.
