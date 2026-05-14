# ebcprep — User Guide

This guide walks you through using **ebcprep** to automatically build a NotebookLM notebook for each executive in your organization, populated with all of the prep documents for their upcoming customer and partner meetings.

It assumes no prior Python or command-line experience. If a step says "run a command," you can just copy and paste it into the **Terminal** app on macOS.

---

## What this tool does

You maintain one Google Sheet listing executive meetings. Each row has:
- the executive's name and email,
- the meeting's company, date, start time, end time,
- and a link to a Google Doc that contains the prep material.

**ebcprep** reads that sheet and, for each executive:

1. Creates one NotebookLM notebook called `Executive Prep — <Name>` (or finds the existing one).
2. Adds every prep doc from their meeting rows as a source in that notebook.
3. Renames each source to something readable like `Acme Inc. — 05/11/2026 9:00 AM–09:30 AM`.
4. Shares the notebook with the executive (and with anyone you've configured as an "always-included collaborator").

You can run it as often as you like. Already-added rows are skipped on the next run, so re-running after the sheet changes only adds the new rows.

---

## Big picture

```
   Google Sheet  ─────▶  ebcprep on your laptop  ─────▶  NotebookLM
   (one row per             reads sheet,                    one notebook
    meeting)                creates notebooks,              per executive
                            adds sources,
                            shares with execs
```

The notebooks are owned by **your** Google account (the one you log into NotebookLM with). The executives are added as collaborators, so they see the notebook in their own NotebookLM under "Shared with me."

---

## Before you start (one-time setup)

You'll do these five things once. After that, day-to-day use is just one command.

### 1. Install the tool

If you've never used `uv` (a Python package installer), install it first by pasting this into Terminal:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Then quit Terminal and open it again so the new command is found.

Now install **ebcprep** itself as a global tool (so the `ebcprep` command works from anywhere, no path prefix needed):

```bash
uv tool install --from ~/path/to/ebcprep-orchestrator ebcprep --force
```

You should see a list of packages installed and "Installed 1 executable: ebcprep" at the end. Verify with:

```bash
ebcprep --version
```

> **CRITICAL — re-run this command after any code change.** `uv tool install` makes a **frozen snapshot** of the code at install time. If anyone edits files in `ebcprep/`, the change isn't visible to the `ebcprep` command until you re-run the install:
> ```bash
> uv tool install --from ~/path/to/ebcprep-orchestrator ebcprep --force --reinstall
> ```
> Symptoms of a stale install: `ebcprep` ignores recent changes to `defaults.toml`, the totals don't match what you expect, or `ModuleNotFoundError: No module named 'ebcprep'`.

### 2. Sign into NotebookLM

The tool needs to talk to NotebookLM as **you**. Run:

```bash
nlm login --profile ebcprep
```

A Chrome window will open. Sign in with the Google account you want the notebooks owned by, exactly as you would in a normal browser. Once Chrome shows your NotebookLM home page, the command will exit on its own and save your login.

> **If the Chrome window hangs** after you enter your email, see the **Troubleshooting** section at the end.

You can confirm it worked by running:

```bash
nlm notebook list --profile ebcprep
```

You should see your existing notebooks listed.

> **Cookies expire.** Roughly every 2–4 weeks, the saved login will stop working. When that happens, you'll see "Authentication error" messages. Just re-run `nlm login --profile ebcprep` to refresh.

### 3. Get a Google Cloud service account (for reading the sheet)

The tool reads your spreadsheet using a **service account** — a special non-human Google identity. This avoids needing your password to be entered every time.

1. Go to <https://console.cloud.google.com/>.
2. In the project selector at the top, click **New Project** (or pick an existing one). Name it anything, e.g. `ebcprep-sheets`.
3. Once the project loads, search for **APIs & Services → Library** in the top search bar.
4. Search for **Google Sheets API** and click **Enable**.
5. Now go to **APIs & Services → Credentials**.
6. Click **+ Create Credentials → Service account**. Give it any name (e.g. `ebcprep-reader`). Skip the optional steps and click **Done**.
7. In the service-account list, click the row you just created.
8. Go to the **Keys** tab → **Add Key → Create new key → JSON → Create**.
9. A `.json` file will download. **Save it somewhere safe**, e.g. `~/Documents/ebcprep-service-account.json`. Treat this file like a password.
10. **Copy the service account's email** (it ends in `@<project>.iam.gserviceaccount.com`). You can find it on the service account's detail page.

### 4. Share the spreadsheet with the service account

Open your feeder spreadsheet in a browser. Click **Share** in the top right. Paste the service account email you copied. Set its role to **Viewer**. Click **Send**.

You only do this once per spreadsheet.

### 5. Configure the tool

In Terminal, from the project folder, copy the example config:

```bash
cp .env.example .env
```

Open `.env` in any text editor (TextEdit works) and fill in:

```bash
EBCPREP_SERVICE_ACCOUNT_JSON=/absolute/path/to/your-service-account.json
EBCPREP_SHEET_ID=REPLACE_WITH_YOUR_SHEET_ID
EBCPREP_NLM_PROFILE=ebcprep
```

The **sheet ID** is the long random-looking string in the spreadsheet's URL between `/d/` and `/edit`. You can leave the other settings at their defaults for now.

Save the file.

### 6. Verify everything works

Run:

```bash
ebcprep doctor
```

You should see green check marks ✓ next to "nlm profile authenticated" and "Sheet readable". If you see red ✗ marks, scroll down to the **Troubleshooting** section.

You're now ready to use the tool.

---

## How to set up the spreadsheet

The tool reads from columns B, D, E, F, H, I, L, M, and N. Here is what they should contain:

| Column | What it holds          | Required? | Example                                            |
|--------|------------------------|-----------|----------------------------------------------------|
| **B**  | Customer / partner name | Required | `Acme Inc.`                                       |
| **D**  | Meeting date            | Required | `05/11/2026`                                      |
| **E**  | Meeting start time      | Required | `9:00 AM`                                         |
| **F**  | Meeting end time        | Required | `09:30 AM`                                        |
| **H**  | Executive name          | Required | `Jane Doe`                                        |
| **I**  | Prep doc URL            | Required | `https://docs.google.com/document/d/<ID>/edit`    |
| **L**  | Executive email         | Required | `jane.doe@example.com`                            |
| **M**  | EA email *(optional)*   | Optional | `ea-name@example.com`                             |
| **N**  | COS email *(optional)*  | Optional | `cos-name@example.com`                            |

Row 1 is the header row (the tool skips it). Data starts in row 2.

The other columns (A, C, G, J, K) can contain whatever you like — they're ignored.

**About EA and COS columns (M and N):** These are optional. If an executive has an Executive Assistant or a Chief of Staff, put their email in column M and/or N — the tool will share the executive's notebook with them automatically (as editor, same access level as the executive themselves). Leave the cell blank if no EA/COS exists for that executive — those rows will simply be processed without the extra invite.

EA/COS invites are **not** affected by `EBCPREP_SKIP_EXEC_INVITE` or `--no-invite-execs`. Even if you suppress per-exec invites, EA and COS will still be invited when present, because they typically need access to support the executive.

### What gets skipped

The tool will **skip a row** (and tell you why) if any of these are true:

- The executive name (col H) is empty.
- The doc URL (col I) is empty, contains `NA`, `N/A`, `TBD`, `TBA`, `none`, or `-`.
- The doc URL is malformed (e.g. two URLs accidentally pasted together).
- The doc URL points to the Google Docs homepage rather than a specific document.
- The exec email (col L) is empty or doesn't contain an `@` (this catches VLOOKUP "no match" fallbacks).

EA email (col M) and COS email (col N) being empty or invalid does NOT skip the row — those columns are optional. If they're present but malformed (e.g. a VLOOKUP fallback string), the tool silently treats them as absent and continues without the EA/COS invite.

When you fix a row in the sheet and re-run the tool, the previously-skipped row will be picked up automatically.

---

## Optional: include extra collaborators or default documents

If you want **certain people added to every notebook** (e.g. the EBC operations team), or **certain documents added to every notebook** (e.g. a corporate briefing standards doc), create a `defaults.toml` file:

```bash
cp defaults.toml.example defaults.toml
```

Open it in a text editor. The file looks like this:

```toml
[[always_collaborator]]
email = "team-mailbox@example.com"
role = "editor"

[[default_source]]
url = "https://docs.google.com/document/d/REPLACE_WITH_DOC_ID/edit"
title = "Briefing Guidelines"
```

You can have as many `[[always_collaborator]]` and `[[default_source]]` blocks as you like. Save the file.

Re-run `ebcprep doctor` to confirm the entries are picked up — they'll be listed at the bottom of the doctor output.

If you change `defaults.toml` later and re-run `ebcprep sync`, the new collaborators and sources will be added to existing notebooks (without duplicating anything that's already there).

---

## Daily use

### Step 1: Preview what the tool will do (optional but recommended)

```bash
ebcprep sync --dry-run
```

This reads the sheet and prints exactly what it **would** do — no notebooks created, no sources added, no invites sent. Skim the output to make sure it looks right (especially the first time).

If you want a noisier output that explains every row, add `--verbose`:

```bash
ebcprep --verbose sync --dry-run
```

### Step 2: Run it for real

```bash
ebcprep sync
```

The tool will:
- print a section per executive showing what it's doing,
- show a summary at the end with totals.

A typical first full run takes **1.5 to 2.5 hours** because NotebookLM has to download and index each Google Doc, and the tool waits for each one to finish before adding the next. **You can leave it running and walk away.** If your laptop sleeps or the Terminal closes, the run will stop — but it's safe to start it again. Already-completed work is skipped on the next run.

If you want to be sure it survives a Terminal closing, use this instead:

```bash
nohup ebcprep --verbose sync > data/sync.log 2>&1 &
```

That runs it in the background and writes the output to `data/sync.log`. You can check on it with:

```bash
tail -f data/sync.log
```

(Press Ctrl+C to stop watching — that doesn't stop the sync, only stops you watching it.)

### Step 3: Test on one exec first (optional, for the first run)

If you want to see what a single notebook looks like before committing to a full sync, pick an executive with only 2–3 meetings and run:

```bash
ebcprep --verbose sync --only-exec "Brian Stevens"
```

That'll create just that one notebook. Once you're happy with the result, run the full sync.

---

## When new meetings are added to the sheet

Just run `ebcprep sync` again. The tool automatically detects which rows are new and only acts on those. Adding 5 new meetings might take 5 minutes of API time; everything else is instant.

You can run sync as often as you like — there's no harm in running it daily.

---

## Generating mind maps

NotebookLM can produce a "mind map" of a notebook — a visual outline of the topics across all sources, useful for executives who want a quick orientation before a series of meetings. Mind-map generation is a **separate step** from `sync` because it's slow (30 seconds to 2 minutes per notebook) and only needs to happen once per notebook (re-running `sync` doesn't invalidate it).

### First-time generation

After your initial `ebcprep sync` finishes:

```bash
ebcprep mindmaps
```

This will, for every executive in your state DB:
1. Check whether their notebook already has a mind map.
2. If not, generate one and record the artifact ID.

A run for ~28 execs takes roughly 30–60 minutes total, sequentially. Use `nohup` if you want to walk away:

```bash
nohup ebcprep --verbose mindmaps > data/mindmaps.log 2>&1 &
tail -f data/mindmaps.log
```

### Single-exec generation (recommended for testing)

```bash
ebcprep mindmaps --only-exec "Brian Stevens"
```

Open NotebookLM, view the mind map, decide if you like the output before kicking off all 28.

### Regenerating after lots of new meetings

A mind map reflects the sources at the moment it was generated. If many new meetings have been added since, regenerate:

```bash
ebcprep mindmaps --regenerate                          # all execs
ebcprep mindmaps --regenerate --only-exec "Jane Doe"   # one exec
```

`--regenerate` deletes the old mind map and creates a new one from the current sources. There's no "incremental update" — NotebookLM re-reads everything.

### Preview before committing

```bash
ebcprep mindmaps --dry-run
```

Prints which execs would get a new mind map, which would be skipped, etc. — no API calls.

### Renaming the artifact

By default mind maps are titled `Mind Map`. If you'd prefer something else, pass `--title`:

```bash
ebcprep mindmaps --title "Summit 2026 — Briefing Map"
```

### Where to see the mind map

After generation, open the executive's notebook in NotebookLM. The mind map appears in the **Studio** panel on the right side. It's an interactive outline — click a node to expand it.

---

## The portal

`ebcprep` ships with a small static web portal that links every executive's NotebookLM in one place, plus a few resource shortcuts (Briefing Center stats, room schedule, EBC team Slack, EBC team email).

### Refreshing the portal

The portal reads from a generated data file. Whenever you sync, regenerate the data file:

```bash
ebcprep export
```

That writes `portal/data.js` containing every executive's notebook URL, meeting list, and the default-sources list. Run it after every `ebcprep sync` or `ebcprep mindmaps` so the portal stays current.

### Opening the portal locally

```bash
open ~/path/to/ebcprep-orchestrator/portal/index.html
```

That opens the page directly in your default browser — no server required, no internet needed (it loads Tailwind from a CDN, so the first open does need network).

### Sharing the portal with others

The portal is plain static files (`index.html` + `data.js` + a Tailwind CDN script). Three sharing options:

1. **Just send the folder.** Zip the `portal/` directory and email it; recipients open `index.html` in their browser. Works offline once Tailwind is cached.
2. **Internal web share.** Copy `portal/` to any HTTP-accessible location (an S3 bucket, an internal web server, GitHub Pages on a private repo, etc.).
3. **Run a tiny local server, share the URL via Tailscale or office network.**
   ```bash
   cd ~/path/to/ebcprep-orchestrator/portal
   python3 -m http.server 8080
   # Then visit http://<your-ip>:8080 from any machine on the same network.
   ```

### Customizing the portal

The four resource cards at the top (stats / rooms / Slack / email) are hardcoded in `portal/index.html`. To change a link or label, open the file in any text editor and edit the relevant `<a href="…">` block. No build step.

The list of "Briefing docs in every notebook" comes from your `defaults.toml` automatically — edit `defaults.toml`, run `ebcprep export`, reload the page.

The list of executives comes from the state DB. To remove an exec from the portal but keep their data, set `notebook_id` to NULL in their `executives` row (or delete the row); the export skips execs without a live notebook.

### Other export uses

```bash
# Pure JSON (for piping to jq or another tool)
ebcprep export --format json --out /tmp/execs.json

# Just print to stdout (no file)
ebcprep execs --json | jq '.[].notebook_url'
```

### Privacy note

`portal/data.js` contains exec emails (and EA/COS emails when populated). It is gitignored by default. If you put the portal anywhere world-readable, treat it like an internal directory.

---

## Keeping the installation in sync after code or config changes

> **The single most common cause of confusion** is running an out-of-date copy of `ebcprep`. Whenever any of these change, refresh both installs in one command:

```bash
uv tool install --from ~/path/to/ebcprep-orchestrator ebcprep --force --reinstall
```

Run that after:

- **Code edits** under `ebcprep-orchestrator/ebcprep/` (anyone editing the Python source).
- **`defaults.toml` schema doesn't change**, but if it did, edits to the loader would require a reinstall — so reinstall after big config experiments to be safe.
- **A new release of `notebooklm-mcp-cli`** (the underlying NotebookLM client). Pin a version in `pyproject.toml` if you want to lock it.

To check what's currently installed:

```bash
which ebcprep                   # should be /Users/<you>/.local/bin/ebcprep
ls -l $(which ebcprep)          # follow the symlink — date tells you when last refreshed
ebcprep --version               # tool version (currently 0.1.0)
ebcprep doctor                  # config + auth + sheet sanity checks
```

If you see `ModuleNotFoundError: No module named 'ebcprep'` *or* the dry-run results don't match what you expect (e.g. defaults aren't appearing, mind-map command is missing), the fix is always: reinstall.

---

## Checking what's been done

```bash
ebcprep status
```

Shows the last sync run, plus a table listing every executive: their email, notebook ID, how many meetings synced, and whether a mind map has been generated (✓ or —).

```bash
ebcprep execs
```

Lists every executive and gives you a clickable URL to their notebook.

```bash
ebcprep meetings "Chris Wright"
```

Lists every meeting that's been synced for one executive.

---

## Skipping the executive invite

By default, every executive is automatically invited to their notebook. If you'd rather manage notebook access only via your `always_collaborators` list (e.g. via a shared `ebc-team@` group), you can skip the per-exec invite:

- **One run only:** `ebcprep sync --no-invite-execs`
- **Permanently:** in `.env`, set `EBCPREP_SKIP_EXEC_INVITE=true`

The always-collaborators list is **always** invited, regardless of this setting.

---

## Troubleshooting

### "Authentication error" or "401 Unauthorized"

Your saved NotebookLM login has expired (this happens every 2–4 weeks).

**Fix:** Re-run `nlm login --profile ebcprep` and walk through the Chrome flow again.

### `nlm login` Chrome window hangs after you enter your email

This often happens with Google Workspace SSO redirects (anything that bounces through your org's identity provider). Two ways forward:

1. **Just wait longer.** The SSO + MFA dance can take a minute. Give it up to 3 minutes before assuming it's stuck.
2. **Use the manual route.** Press Ctrl+C to cancel. In your **normal** Chrome browser (where you're already signed in to your workspace), open <https://notebooklm.google.com>. Open Developer Tools (Cmd+Option+I), go to the **Network** tab, reload the page, find any request to `notebooklm.google.com`, click the **Headers** section, scroll down to **Request Headers**, find the line starting with `cookie:`, copy its value (everything after `cookie:`), paste it into a text file (e.g. `~/cookies.txt`), then run:

   ```bash
   nlm login --profile ebcprep --manual --file ~/cookies.txt
   ```

### `ModuleNotFoundError: No module named 'ebcprep'` *or* the dry-run output ignores recent changes to the code or to `defaults.toml`

The `ebcprep` command on your PATH is a **frozen snapshot** taken when you ran `uv tool install`. After any edit to files under `ebcprep/`, that snapshot becomes stale. Symptoms include the import error and, more sneakily, totals that don't match what the current code should produce (e.g. default sources missing from a dry-run even though `defaults.toml` is correct).

**Fix:** Re-run the install command:

```bash
uv tool install --from ~/path/to/ebcprep-orchestrator ebcprep --force --reinstall
```

This is always safe to run.

**To check which `ebcprep` you're actually running:**

```bash
which ebcprep
ls -l $(which ebcprep)
```

You should see a symlink that ultimately points to `~/.local/share/uv/tools/ebcprep/bin/ebcprep`. The timestamp on that file tells you when the install was last refreshed — anything older than your most recent code edit is stale.

### "Could not read sheet" / `403 Forbidden` from Sheets

The service account hasn't been granted access to the spreadsheet.

**Fix:** Open the JSON file you downloaded earlier, find the `client_email` field (a long `...iam.gserviceaccount.com` address), copy it, then in the spreadsheet click **Share** and add that email as **Viewer**.

### "Service account JSON not found"

The path in `.env` doesn't point to the actual file.

**Fix:** In Terminal, run `ls -la /path/from/your/.env/file` to confirm the file exists. Use an absolute path (starts with `/Users/...`), not a relative one.

### A specific meeting row keeps being skipped

Run `ebcprep --verbose sync --dry-run | grep "row <number>"` (replace `<number>` with the row in the sheet) to see why. Common causes:
- Doc URL is `NA`, `N/A`, etc. → fix the URL in the sheet.
- Doc URL has another URL accidentally appended → trim it in the sheet.
- Email is the literal string `No match found` → that means the sheet's VLOOKUP didn't find a match for that exec name in your name→email mapping. Either fix the exec name spelling (col H) or add the exec to your mapping.

### A row was added on the wrong notebook

Edit the source's title in NotebookLM to delete the wrong one, then in the local state DB delete the row so it can be re-synced:

```bash
sqlite3 data/ebcprep.db "DELETE FROM meetings WHERE row_id = '<the row_id>';"
```

You can find the `row_id` by running `sqlite3 data/ebcprep.db "SELECT row_id, exec_name, source_title FROM meetings WHERE source_title LIKE '%<part of company name>%';"`.

### Rate limit / quota errors

NotebookLM free tier limits queries to ~50/day. Source-add operations are separate and rarely hit limits, but if you do see rate-limit errors, just wait an hour and run sync again — completed work is skipped.

---

## Glossary

- **Notebook** — a single project in NotebookLM. One per executive in this setup.
- **Source** — a document attached to a notebook. NotebookLM can answer questions across all sources in a notebook.
- **Profile** (in `nlm`) — a saved set of NotebookLM login credentials. Lets you log into multiple Google accounts and switch between them.
- **Service account** — a Google identity that's not a person. The tool uses one to read your sheet without needing your password every time.
- **Idempotent** — fancy word meaning "safe to run more than once." The same row in your sheet will produce the same result whether you run sync 1 time or 100 times.
- **Dry run** — a mode where the tool prints what it would do but doesn't actually do anything.
- **`.env` file** — a plain-text settings file in the project folder. Contains paths and configuration.
- **`defaults.toml` file** — an optional plain-text file listing collaborators and source URLs to apply to every notebook.

---

## When to ask for help

If something fails and the troubleshooting steps above don't fix it, paste the **full output of the failing command** plus the **last 30 lines of `data/sync.log`** (if you have one) into a message to whoever set up the tool for you. That's usually enough context to diagnose the problem.
