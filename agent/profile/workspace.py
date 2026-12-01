"""Nickname workspaces — soft isolation, no passwords/auth."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"
WORKSPACES = DATA / "workspaces"
ACTIVE_FILE = DATA / "active_workspace.json"

_SLUG_RE = re.compile(r"[^a-z0-9_-]+")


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


def get_active_slug() -> str:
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
