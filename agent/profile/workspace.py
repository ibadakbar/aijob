"""Nickname workspaces — soft isolation, no passwords/auth."""

from __future__ import annotations

import contextvars
import json
import re
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"
WORKSPACES = DATA / "workspaces"
ACTIVE_FILE = DATA / "active_workspace.json"

_SLUG_RE = re.compile(r"[^a-z0-9_-]+")

# Per-request workspace (each dashboard user / each agent hunt). Takes priority over
# data/active_workspace.json so concurrent users never switch each other's workspace.
_WS_OVERRIDE: contextvars.ContextVar[str] = contextvars.ContextVar("ujfa_workspace", default="")


def slugify(nickname: str) -> str:
    s = (nickname or "").strip().casefold()
    s = s.replace(" ", "-")
    s = _SLUG_RE.sub("-", s)
    s = re.sub(r"-+", "-", s).strip("-")
    return s[:64] or "default"


def workspace_dir(slug: str | None = None) -> Path:
    slug = slugify(slug or get_active_slug())
    path = WORKSPACES / slug
    path.mkdir(parents=True, exist_ok=True)
    (path / "uploads").mkdir(parents=True, exist_ok=True)
    # Mirror agent documents/ library folders
    docs = path / "documents"
    for cat in (
        "cv",
        "linkedin",
        "diplomas",
        "references",
        "projects",
        "postings",
        "applications",
    ):
        (docs / cat).mkdir(parents=True, exist_ok=True)
    return path


def profile_path(slug: str | None = None) -> Path:
    return workspace_dir(slug) / "user_profile.json"


def uploads_dir(slug: str | None = None) -> Path:
    return workspace_dir(slug) / "uploads"


def workbook_path(slug: str | None = None) -> Path:
    return workspace_dir(slug) / "opportunities.xlsx"


def lock_path(slug: str | None = None) -> Path:
    return workspace_dir(slug) / "opportunities.lock"


def bind_request_workspace(slug: str) -> str:
    """Pin this request/thread (one dashboard visitor's page run) to their workspace,
    so uploads, profile autofill and saves go to THEIR folder, not the global one."""
    s = slugify(slug)
    _WS_OVERRIDE.set(s)
    return s


def get_active_slug() -> str:
    override = _WS_OVERRIDE.get()
    if override:
        return override
    if ACTIVE_FILE.is_file():
        try:
            data = json.loads(ACTIVE_FILE.read_text(encoding="utf-8"))
            slug = slugify(str(data.get("slug") or data.get("nickname") or "default"))
            if slug:
                return slug
        except (OSError, json.JSONDecodeError, TypeError):
            pass
    return "default"


def set_active_slug(nickname: str) -> str:
    slug = slugify(nickname)
    DATA.mkdir(parents=True, exist_ok=True)
    workspace_dir(slug)
    ACTIVE_FILE.write_text(
        json.dumps({"slug": slug, "nickname": nickname.strip() or slug}, indent=2),
        encoding="utf-8",
    )
    return slug


def list_workspaces() -> list[dict[str, Any]]:
    WORKSPACES.mkdir(parents=True, exist_ok=True)
    out: list[dict[str, Any]] = []
    active = get_active_slug()
    for p in sorted(WORKSPACES.iterdir()):
        if not p.is_dir():
            continue
        has_profile = (p / "user_profile.json").is_file()
        out.append(
            {
                "slug": p.name,
                "active": p.name == active,
                "has_profile": has_profile,
                "workbook": (p / "opportunities.xlsx").is_file(),
            }
        )
    return out


def list_workspace_slugs() -> list[str]:
    """All workspace folder names under data/workspaces/."""
    WORKSPACES.mkdir(parents=True, exist_ok=True)
    return sorted(p.name for p in WORKSPACES.iterdir() if p.is_dir())


def list_ready_slugs() -> list[str]:
    """Workspaces with Looking-for or target titles (ready to hunt)."""
    from agent.profile.match import profile_is_ready
    from agent.profile.schema import UserProfile

    ready: list[str] = []
    for slug in list_workspace_slugs():
        path = profile_path(slug)
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            prof = UserProfile.from_dict(data if isinstance(data, dict) else {})
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            continue
        if profile_is_ready(prof):
            ready.append(slug)
    return ready


@contextmanager
def workspace_context(slug: str) -> Iterator[str]:
    """Temporarily set the active workspace (agent multi-tenant rotation).

    Restores the previous active slug on exit so a concurrent dashboard
    session is not permanently stolen — the agent still rotates everyone.
    """
    target = slugify(slug)
    workspace_dir(target)
    # Thread/request-local: does NOT rewrite data/active_workspace.json, so two users
    # hunting at the same time on a hosted site never swap workbooks.
    token = _WS_OVERRIDE.set(target)
    try:
        yield target
    finally:
        _WS_OVERRIDE.reset(token)
