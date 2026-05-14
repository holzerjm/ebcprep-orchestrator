"""Thin facade over `notebooklm_tools.services.*`.

We import the library directly (rather than subprocessing the `nlm` CLI) for
two reasons:
  1) several CLI commands don't expose `--json`, so stdout parsing would be fragile.
  2) the `services/` layer is the project's documented internal contract.

The facade also adds a few orchestrator-friendly conveniences:
  - `find_notebook_by_title` for idempotent create-or-reuse.
  - `ensure_collaborator` that no-ops if the email is already a collaborator.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from notebooklm_tools.core.auth import AuthManager
from notebooklm_tools.core.client import NotebookLMClient
from notebooklm_tools.services import notebooks as nb_svc
from notebooklm_tools.services import sharing as share_svc
from notebooklm_tools.services import sources as src_svc
from notebooklm_tools.services import studio as studio_svc
from notebooklm_tools.services.errors import (
    NotFoundError,
    ServiceError,
    ValidationError,
)


class NlmFacadeError(RuntimeError):
    """Raised when we can't construct an authenticated client (missing profile, etc.)."""


@contextmanager
def session(profile: str) -> Iterator["Nlm"]:
    """Authenticate using a saved nlm profile and yield a facade."""
    manager = AuthManager(profile)
    if not manager.profile_exists():
        raise NlmFacadeError(
            f"nlm profile '{profile}' not found. Run: nlm login --profile {profile}"
        )
    p = manager.load_profile()
    client = NotebookLMClient(
        cookies=p.cookies,
        csrf_token=p.csrf_token or "",
        session_id=p.session_id or "",
        build_label=p.build_label or "",
    )
    with client as c:
        yield Nlm(c)


class Nlm:
    """Methods correspond 1:1 to operations the orchestrator needs."""

    def __init__(self, client: NotebookLMClient):
        self.client = client

    # ---- notebooks ----------------------------------------------------------

    def list_notebooks(self) -> list[dict]:
        result = nb_svc.list_notebooks(self.client, max_results=500)
        return list(result.get("notebooks", []))

    def find_notebook_by_title(self, title: str) -> dict | None:
        wanted = title.strip()
        for nb in self.list_notebooks():
            if (nb.get("title") or "").strip() == wanted:
                return nb
        return None

    def create_notebook(self, title: str) -> dict:
        return nb_svc.create_notebook(self.client, title)

    # ---- sources ------------------------------------------------------------

    def add_url_source(
        self,
        notebook_id: str,
        url: str,
        *,
        title: str | None = None,
        wait: bool = True,
        wait_timeout: float = 300.0,
    ) -> dict:
        return src_svc.add_source(
            self.client,
            notebook_id,
            "url",
            url=url,
            title=title or None,
            wait=wait,
            wait_timeout=wait_timeout,
        )

    def rename_source(self, notebook_id: str, source_id: str, new_title: str) -> dict:
        return src_svc.rename_source(self.client, notebook_id, source_id, new_title)

    # ---- sharing ------------------------------------------------------------

    def share_status(self, notebook_id: str) -> dict:
        return share_svc.get_share_status(self.client, notebook_id)

    def is_collaborator(self, notebook_id: str, email: str) -> bool:
        try:
            status = self.share_status(notebook_id)
        except ServiceError:
            return False
        target = email.strip().lower()
        for c in status.get("collaborators", []):
            if (c.get("email") or "").strip().lower() == target:
                return True
        return False

    def ensure_collaborator(
        self, notebook_id: str, email: str, role: str = "editor"
    ) -> tuple[bool, str]:
        """Invite `email` if not already a collaborator.

        Returns (invited, message). `invited` is False if no-op.
        """
        if self.is_collaborator(notebook_id, email):
            return False, f"{email} is already a collaborator"
        result = share_svc.invite_collaborator(self.client, notebook_id, email, role)
        return True, result.get("message") or f"Invited {email} as {role}"

    # ---- studio / mind maps -------------------------------------------------

    def list_mind_maps(self, notebook_id: str) -> list[dict]:
        """Return existing mind-map artifacts on a notebook (empty list if none)."""
        try:
            status = studio_svc.get_studio_status(self.client, notebook_id)
        except ServiceError:
            return []
        return [
            a for a in status.get("artifacts", []) if a.get("type") == "mind_map"
        ]

    def create_mind_map(
        self, notebook_id: str, *, title: str = "Mind Map"
    ) -> dict:
        """Generate and save a mind map for the notebook (synchronous).

        Uses all sources in the notebook. Returns the MindMapResult dict
        which includes `artifact_id` and `title`.
        """
        return studio_svc.create_artifact(
            self.client, notebook_id, "mind_map", title=title,
        )

    def delete_artifact(self, notebook_id: str, artifact_id: str) -> None:
        """Delete a studio artifact (mind map, audio, etc.) by its id."""
        studio_svc.delete_artifact(self.client, artifact_id, notebook_id)


# Re-export error types so callers don't have to import from notebooklm_tools.
__all__ = [
    "Nlm",
    "NlmFacadeError",
    "NotFoundError",
    "ServiceError",
    "ValidationError",
    "session",
]
