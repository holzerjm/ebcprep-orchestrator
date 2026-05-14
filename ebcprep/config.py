from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv


class ConfigError(Exception):
    pass


PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Collaborator:
    """Someone who should be invited to every notebook the orchestrator manages."""
    email: str
    role: str = "editor"  # "editor" or "viewer"


@dataclass(frozen=True)
class DefaultSource:
    """A source URL added to every notebook (e.g. corporate context docs)."""
    url: str
    title: str | None = None  # display title; defaults to whatever the doc reports


@dataclass(frozen=True)
class PortalResource:
    """One link card shown in the portal's 'Resources' row.

    `icon` selects a built-in SVG: stats | calendar | chat | mail | link | doc.
    Unrecognized values fall back to 'link'.
    `icon_bg` (CSS color string) and `icon_fg` (CSS color string) optionally
    override the default accent colors — useful if you want one resource to
    visually pop.
    """
    label: str
    url: str
    sublabel: str | None = None
    display_url: str | None = None  # what to render below the link (e.g. "example.com/foo")
    icon: str = "link"
    icon_bg: str | None = None
    icon_fg: str | None = None


@dataclass(frozen=True)
class PortalConfig:
    """Text and resource cards rendered by the static portal."""
    title_prefix: str = "Executive"
    title_highlight: str = "Prep"     # rendered in brand accent color
    title_suffix: str = "Portal"
    hero_badge: str | None = None     # short pill above the title; omit to hide
    hero_description: str | None = None
    footer_classification: str | None = None  # e.g. "Internal"
    footer_org: str | None = None             # e.g. "Acme Corp"
    resources: tuple[PortalResource, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class Settings:
    service_account_json: Path
    sheet_id: str
    sheet_tab: str | None
    nlm_profile: str
    db_path: Path
    notebook_title_template: str
    source_title_template: str
    share_role: str
    skip_exec_invite: bool
    always_collaborators: tuple[Collaborator, ...] = field(default_factory=tuple)
    default_sources: tuple[DefaultSource, ...] = field(default_factory=tuple)
    portal: PortalConfig = field(default_factory=PortalConfig)
    defaults_path: Path | None = None  # for diagnostics


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def _env_bool(name: str, default: bool = False) -> bool:
    raw = _env(name, "true" if default else "false").lower()
    if raw in {"true", "1", "yes", "on"}:
        return True
    if raw in {"false", "0", "no", "off", ""}:
        return False
    raise ConfigError(f"{name} must be true/false (got {raw!r})")


_ALLOWED_PORTAL_ICONS = frozenset({"stats", "calendar", "chat", "mail", "link", "doc"})


def _parse_portal_section(data: dict, path: Path) -> PortalConfig:
    """Parse the optional `[portal]` table and `[[portal.resource]]` array
    inside defaults.toml. Missing section → all defaults."""
    portal = data.get("portal") or {}
    if not isinstance(portal, dict):
        raise ConfigError(f"{path}: [portal] must be a table")

    def _opt_str(key: str) -> str | None:
        v = portal.get(key)
        if v is None:
            return None
        s = str(v).strip()
        return s or None

    title_prefix = _opt_str("title_prefix") or "Executive"
    title_highlight = _opt_str("title_highlight") or "Prep"
    title_suffix = _opt_str("title_suffix") or "Portal"

    resources_raw = portal.get("resource", []) or []
    if not isinstance(resources_raw, list):
        raise ConfigError(f"{path}: [[portal.resource]] must be an array of tables")

    resources: list[PortalResource] = []
    for entry in resources_raw:
        if not isinstance(entry, dict):
            raise ConfigError(f"{path}: each [[portal.resource]] must be a table")
        url = str(entry.get("url", "")).strip()
        label = str(entry.get("label", "")).strip()
        if not url:
            raise ConfigError(f"{path}: [[portal.resource]] entry missing 'url'")
        if not label:
            raise ConfigError(f"{path}: [[portal.resource]] entry missing 'label'")
        if not (url.startswith("http://") or url.startswith("https://")
                or url.startswith("mailto:") or url.startswith("/")):
            raise ConfigError(
                f"{path}: portal.resource url must be http(s), mailto:, or absolute path: {url!r}"
            )
        icon = str(entry.get("icon", "link")).strip().lower() or "link"
        if icon not in _ALLOWED_PORTAL_ICONS:
            raise ConfigError(
                f"{path}: portal.resource icon '{icon}' not recognized. "
                f"Choose one of: {sorted(_ALLOWED_PORTAL_ICONS)}"
            )
        sublabel = str(entry.get("sublabel", "")).strip() or None
        display_url = str(entry.get("display_url", "")).strip() or None
        icon_bg = str(entry.get("icon_bg", "")).strip() or None
        icon_fg = str(entry.get("icon_fg", "")).strip() or None
        resources.append(PortalResource(
            label=label, url=url, sublabel=sublabel, display_url=display_url,
            icon=icon, icon_bg=icon_bg, icon_fg=icon_fg,
        ))

    return PortalConfig(
        title_prefix=title_prefix,
        title_highlight=title_highlight,
        title_suffix=title_suffix,
        hero_badge=_opt_str("hero_badge"),
        hero_description=_opt_str("hero_description"),
        footer_classification=_opt_str("footer_classification"),
        footer_org=_opt_str("footer_org"),
        resources=tuple(resources),
    )


def _load_defaults_toml(
    path: Path,
) -> tuple[tuple[Collaborator, ...], tuple[DefaultSource, ...], PortalConfig]:
    """Parse the optional defaults.toml. Missing file → no defaults (not an error)."""
    if not path.is_file():
        return (), (), PortalConfig()
    try:
        with path.open("rb") as f:
            data = tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"Failed to parse {path}: {e}") from e

    collabs: list[Collaborator] = []
    for entry in data.get("always_collaborator", []) or []:
        if not isinstance(entry, dict):
            raise ConfigError(f"{path}: each [[always_collaborator]] must be a table")
        email = str(entry.get("email", "")).strip()
        if not email:
            raise ConfigError(f"{path}: [[always_collaborator]] entry missing 'email'")
        if "@" not in email:
            raise ConfigError(f"{path}: invalid email '{email}'")
        role = str(entry.get("role", "editor")).strip().lower()
        if role not in {"editor", "viewer"}:
            raise ConfigError(
                f"{path}: invalid role '{role}' for {email} (must be editor or viewer)"
            )
        collabs.append(Collaborator(email=email, role=role))

    sources: list[DefaultSource] = []
    for entry in data.get("default_source", []) or []:
        if not isinstance(entry, dict):
            raise ConfigError(f"{path}: each [[default_source]] must be a table")
        url = str(entry.get("url", "")).strip()
        if not url:
            raise ConfigError(f"{path}: [[default_source]] entry missing 'url'")
        if not (url.startswith("http://") or url.startswith("https://")):
            raise ConfigError(f"{path}: default_source url must be http(s): {url!r}")
        title = str(entry.get("title", "")).strip() or None
        sources.append(DefaultSource(url=url, title=title))

    portal_cfg = _parse_portal_section(data, path)

    return tuple(collabs), tuple(sources), portal_cfg


def _resolve_db_path(env_path: Path | None) -> Path:
    """Find the SQLite state DB. Search order:

    1. EBCPREP_DB_PATH env var (explicit override).
    2. <env_path.parent>/data/ebcprep.db — when --env-file is passed.
    3. <cwd>/data/ebcprep.db — typical when running from the project dir.
    4. PROJECT_ROOT/data/ebcprep.db — last resort. Avoid: when running via
       `uv tool install`, this lands inside the tool's site-packages dir,
       where the DB risks being clobbered by a `--reinstall`.

    Returns the first existing DB if any of the candidates already has one
    (so a long-lived DB at a non-default path is preserved). Otherwise
    returns the highest-priority candidate (env-file parent → cwd → PROJECT_ROOT).
    """
    explicit = _env("EBCPREP_DB_PATH")
    if explicit:
        return Path(explicit).expanduser()

    candidates: list[Path] = []
    if env_path is not None:
        candidates.append(env_path.expanduser().resolve().parent / "data" / "ebcprep.db")
    candidates.append(Path.cwd() / "data" / "ebcprep.db")
    candidates.append(PROJECT_ROOT / "data" / "ebcprep.db")

    # Dedupe while preserving order (cwd may equal env-file parent).
    seen: set[Path] = set()
    unique: list[Path] = []
    for c in candidates:
        rc = c.resolve()
        if rc not in seen:
            seen.add(rc)
            unique.append(c)

    # Prefer an existing DB to avoid silently starting a new empty one.
    for c in unique:
        if c.is_file():
            return c
    # No DB yet — use the highest-priority candidate as the new home.
    return unique[0]


def _resolve_defaults_path(env_path: Path | None) -> Path:
    """Find defaults.toml. Search order:

    1. EBCPREP_DEFAULTS_FILE env var (explicit override).
    2. <cwd>/defaults.toml — typical when running from the project dir.
    3. <env_path.parent>/defaults.toml — when --env-file is passed, look beside it.
    4. PROJECT_ROOT/defaults.toml — works for editable venv installs where
       PROJECT_ROOT lands in the actual project; meaningless for `uv tool install`
       where it points into the tool's site-packages dir.

    Returns the first existing path, or the last candidate (for diagnostics)
    if nothing is found. `_load_defaults_toml` treats a missing file as
    "no defaults" rather than an error.
    """
    explicit = _env("EBCPREP_DEFAULTS_FILE")
    if explicit:
        return Path(explicit).expanduser()

    candidates: list[Path] = [Path.cwd() / "defaults.toml"]
    if env_path is not None:
        candidates.append(env_path.expanduser().resolve().parent / "defaults.toml")
    candidates.append(PROJECT_ROOT / "defaults.toml")

    for c in candidates:
        if c.is_file():
            return c
    return candidates[-1]


def load_settings(env_path: Path | None = None) -> Settings:
    """Load settings from .env file (if present) and process environment."""
    if env_path is not None:
        if not env_path.is_file():
            raise ConfigError(f"--env-file not found: {env_path}")
        load_dotenv(env_path, override=True)
    else:
        # Look for .env in cwd, then in project root
        for candidate in (Path.cwd() / ".env", PROJECT_ROOT / ".env"):
            if candidate.is_file():
                load_dotenv(candidate, override=False)
                break

    sa_json = _env("EBCPREP_SERVICE_ACCOUNT_JSON")
    if not sa_json:
        raise ConfigError(
            "EBCPREP_SERVICE_ACCOUNT_JSON is not set. Copy .env.example to .env and fill it in."
        )
    sa_path = Path(sa_json).expanduser()
    if not sa_path.is_file():
        raise ConfigError(f"Service account JSON not found: {sa_path}")

    sheet_id = _env("EBCPREP_SHEET_ID")
    if not sheet_id:
        raise ConfigError("EBCPREP_SHEET_ID is not set.")

    db_path = _resolve_db_path(env_path)

    share_role = _env("EBCPREP_SHARE_ROLE", "editor").lower()
    if share_role not in {"editor", "viewer"}:
        raise ConfigError(f"EBCPREP_SHARE_ROLE must be 'editor' or 'viewer' (got '{share_role}')")

    skip_exec_invite = _env_bool("EBCPREP_SKIP_EXEC_INVITE", default=False)

    defaults_path = _resolve_defaults_path(env_path)
    always_collabs, default_sources, portal_cfg = _load_defaults_toml(defaults_path)

    return Settings(
        service_account_json=sa_path,
        sheet_id=sheet_id,
        sheet_tab=_env("EBCPREP_SHEET_TAB") or None,
        nlm_profile=_env("EBCPREP_NLM_PROFILE", "ebcprep"),
        db_path=db_path,
        notebook_title_template=_env(
            "EBCPREP_NOTEBOOK_TITLE_TEMPLATE", "Executive Prep — {exec}"
        ),
        source_title_template=_env(
            "EBCPREP_SOURCE_TITLE_TEMPLATE", "{company} — {date} {start}–{end}"
        ),
        share_role=share_role,
        skip_exec_invite=skip_exec_invite,
        always_collaborators=always_collabs,
        default_sources=default_sources,
        portal=portal_cfg,
        defaults_path=defaults_path if defaults_path.is_file() else None,
    )
