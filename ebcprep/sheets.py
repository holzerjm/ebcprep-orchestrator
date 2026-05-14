from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import gspread
from google.oauth2.service_account import Credentials


# Read-only scope is sufficient — we never write back.
_SCOPES = ["https://www.googleapis.com/auth/spreadsheets.readonly"]


# A doc URL is "valid" for our purposes if it's an http(s) URL pointing to a
# specific Google Doc/Sheet/Slide/Drive file. We deliberately reject:
#   - Placeholder strings: NA, N/A, TBD, TBA, none, tbd, etc. (case-insensitive)
#   - URLs to the Docs/Slides homepage (no doc id)
#   - Cells that contain two URLs concatenated together (copy-paste error)
_DOC_ID_PATTERNS = (
    re.compile(r"docs\.google\.com/(?:document|spreadsheets|presentation)/d/[A-Za-z0-9_-]+"),
    re.compile(r"docs\.google\.com/open\?id=[A-Za-z0-9_-]+"),
    re.compile(r"drive\.google\.com/file/d/[A-Za-z0-9_-]+"),
)

# Common placeholders meaning "no doc yet". Compared after lower-casing and stripping.
_PLACEHOLDER_TOKENS = frozenset({"na", "n/a", "tbd", "tba", "none", "-", "—"})


def _is_placeholder(value: str) -> bool:
    return value.strip().lower() in _PLACEHOLDER_TOKENS


def _is_valid_doc_url(url: str) -> bool:
    if not url or _is_placeholder(url):
        return False
    if not (url.startswith("http://") or url.startswith("https://")):
        return False
    # Reject cells where two URLs got pasted together (e.g. ".../edit?tab=t.0https://...").
    if (url.count("https://") + url.count("http://")) > 1:
        return False
    if "docs.google.com" in url or "drive.google.com" in url:
        return any(p.search(url) for p in _DOC_ID_PATTERNS)
    # Non-Google URL — accept (rare; let NotebookLM decide).
    return True


def _is_valid_email(email: str) -> bool:
    if not email or "@" not in email:
        return False
    local, _, domain = email.partition("@")
    return bool(local) and "." in domain


def _maybe_email(raw: str) -> str | None:
    """Return the trimmed email if it looks valid, else None.

    Used for OPTIONAL email columns (EA, COS) where placeholders ("N/A",
    "TBD", VLOOKUP fallbacks like "No match found") should be silently
    treated as "not present" rather than as invalid required data.
    """
    s = (raw or "").strip()
    if not s or _is_placeholder(s):
        return None
    return s if _is_valid_email(s) else None


@dataclass(frozen=True)
class MeetingRow:
    row_index: int       # 1-based row number in the sheet (header is row 1)
    company: str         # column B
    meeting_date: str    # column D (raw string as displayed)
    start_time: str      # column E
    end_time: str        # column F
    exec_name: str       # column H
    doc_url: str         # column I
    exec_email: str      # column L
    ea_email: str | None   # column M — Executive Assistant; optional
    cos_email: str | None  # column N — Chief of Staff; optional

    def is_complete(self) -> bool:
        """True if the row has all the fields we need AND they look syntactically valid."""
        return bool(
            self.exec_name
            and _is_valid_doc_url(self.doc_url)
            and _is_valid_email(self.exec_email)
        )

    def missing_fields(self) -> list[str]:
        miss = []
        if not self.exec_name:
            miss.append("exec (col H) is empty")
        if not self.doc_url:
            miss.append("doc URL (col I) is empty")
        elif _is_placeholder(self.doc_url):
            miss.append(f"doc URL (col I) is a placeholder ({self.doc_url!r}) — no doc yet")
        elif not _is_valid_doc_url(self.doc_url):
            preview = self.doc_url if len(self.doc_url) <= 80 else self.doc_url[:77] + "…"
            miss.append(f"doc URL (col I) is invalid: {preview!r}")
        if not self.exec_email:
            miss.append("exec_email (col L) is empty")
        elif not _is_valid_email(self.exec_email):
            miss.append(f"exec_email (col L) is invalid: {self.exec_email!r}")
        return miss


def _open_sheet(service_account_json: Path, sheet_id: str, tab: str | None):
    creds = Credentials.from_service_account_file(str(service_account_json), scopes=_SCOPES)
    gc = gspread.authorize(creds)
    sh = gc.open_by_key(sheet_id)
    return sh.worksheet(tab) if tab else sh.sheet1


def read_meeting_rows(
    service_account_json: Path,
    sheet_id: str,
    tab: str | None = None,
) -> list[MeetingRow]:
    """Read columns A through N of every data row. The header row (1) is skipped."""
    ws = _open_sheet(service_account_json, sheet_id, tab)
    # value_render_option=FORMATTED_VALUE returns dates/times as the user sees them.
    values = ws.get("A1:N", value_render_option="FORMATTED_VALUE")
    if not values:
        return []

    rows: list[MeetingRow] = []
    for i, raw in enumerate(values[1:], start=2):
        # Pad to 14 columns (A–N) so positional access is safe on short rows.
        cells = [str(c).strip() for c in raw] + [""] * (14 - len(raw))
        rows.append(
            MeetingRow(
                row_index=i,
                company=cells[1],                  # B
                meeting_date=cells[3],             # D
                start_time=cells[4],               # E
                end_time=cells[5],                 # F
                exec_name=cells[7],                # H
                doc_url=cells[8],                  # I
                exec_email=cells[11],              # L
                ea_email=_maybe_email(cells[12]),  # M
                cos_email=_maybe_email(cells[13]), # N
            )
        )
    return rows
