"""Load / save active user profile for the current workspace."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from agent.profile.schema import (
    UserProfile,
    empty_profile,
    migrate_from_legacy_yaml_and_candidate,
)
from agent.profile.workspace import (
    get_active_slug,
    profile_path,
    set_active_slug,
    workspace_dir,
)

ROOT = Path(__file__).resolve().parents[2]
_CACHE: dict[str, UserProfile] = {}
_CACHE_MTIME: dict[str, float] = {}


def _legacy_candidate() -> dict[str, Any]:
    # No hardcoded person — dashboard / workspace profile is the only source.
    return {}


def _legacy_yaml_profile() -> dict[str, Any]:
    cfg = ROOT / "agent" / "config" / "default.yaml"
    if not cfg.is_file():
        return {}
    try:
        import yaml

        data = yaml.safe_load(cfg.read_text(encoding="utf-8")) or {}
        return dict(data.get("profile") or {})
    except Exception:  # noqa: BLE001
        return {}


def ensure_profile(slug: str | None = None) -> UserProfile:
    """Load profile; brand-new workspaces get an empty profile (no seeded personal data)."""
    slug = slug or get_active_slug()
    path = profile_path(slug)
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            prof = UserProfile.from_dict(data if isinstance(data, dict) else {})
            _CACHE[slug] = prof
            return prof
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            pass

    seeded = empty_profile()
    # Sensible empty defaults so forms are usable
    seeded.work_modes = ["remote"]
    seeded.markets = []
    seeded.exclude_markets = ["India"]
    seeded.mobility = "flexible"
    save_profile(seeded, slug=slug)
    return seeded


def get_profile(slug: str | None = None, *, refresh: bool = False) -> UserProfile:
    """Load profile for a workspace slug (defaults to disk active)."""
    slug = slug or get_active_slug()
    path = profile_path(slug)
    try:
        mtime = path.stat().st_mtime if path.is_file() else 0.0
    except OSError:
        mtime = 0.0
    if (
        not refresh
        and slug in _CACHE
        and _CACHE_MTIME.get(slug) == mtime
    ):
        return _CACHE[slug]
    prof = ensure_profile(slug)
    _CACHE_MTIME[slug] = mtime
    return prof


def get_active_profile(*, refresh: bool = False) -> UserProfile:
    """Load profile for active workspace.

    Re-reads from disk when ``user_profile.json`` changes so a long-running
    agent process picks up My Agent Setup / CV uploads without restart.
    """
    return get_profile(get_active_slug(), refresh=refresh)


def save_profile(profile: UserProfile, *, slug: str | None = None) -> Path:
    slug = slug or get_active_slug()
    workspace_dir(slug)
    path = profile_path(slug)
    path.write_text(json.dumps(profile.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
    _CACHE[slug] = profile
    try:
        _CACHE_MTIME[slug] = path.stat().st_mtime
    except OSError:
        _CACHE_MTIME[slug] = 0.0
    try:
        from agent.storage.supabase_sync import schedule_push

        schedule_push(slug)
    except Exception:  # noqa: BLE001 — cloud backup must never break a save
        pass
    return path


def import_profile_json(data: dict[str, Any], *, merge: bool = True, slug: str | None = None) -> UserProfile:
    """Validate/import JSON profile. Never executes code from payload."""
    slug = slug or get_active_slug()
    incoming = UserProfile.from_dict(data)
    if merge:
        current = ensure_profile(slug)
        base = current.to_dict()
        for k, v in incoming.to_dict().items():
            if k == "schema_version":
                continue
            if isinstance(v, str) and v.strip():
                base[k] = v
            elif isinstance(v, list) and v:
                # merge unique lists
                old = list(base.get(k) or [])
                seen = {str(x).casefold() for x in old}
                for item in v:
                    key = str(item).casefold()
                    if key not in seen:
                        old.append(item)
                        seen.add(key)
                base[k] = old
            elif isinstance(v, bool):
                base[k] = v
        prof = UserProfile.from_dict(base)
    else:
        prof = incoming
    save_profile(prof, slug=slug)
    return prof


def export_profile_json(slug: str | None = None) -> dict[str, Any]:
    return ensure_profile(slug).to_dict()


def switch_workspace(nickname: str) -> UserProfile:
    set_active_slug(nickname)
    _CACHE.clear()
    _CACHE_MTIME.clear()
    return ensure_profile()


def store_for_slug(slug: str | None = None):
    """ExcelStore bound to a workspace workbook."""
    from agent.profile.workspace import lock_path, slugify, workbook_path
    from agent.storage.excel_store import ExcelStore

    s = slugify(slug or get_active_slug())
    return ExcelStore(
        path=workbook_path(s),
        lock_path=lock_path(s),
    )


def store_for_active():
    """ExcelStore bound to active workspace workbook."""
    return store_for_slug(get_active_slug())
