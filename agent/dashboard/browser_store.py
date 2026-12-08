"""Browser localStorage backup for workspace nickname, profile, and uploaded docs.

Survives page refresh on the open Streamlit site (per browser). Server disk is
still the working copy; localStorage is the restore source after reload.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import streamlit as st

LS_KEY_PREFIX = "ujfa_ws_"
LS_KEY_LEGACY = "ujfa_workspace_v1"
LS_CURRENT = "ujfa_current_ws"  # pointer: which workspace this browser uses
_MAX_FILE_BYTES = 900_000  # ~0.9 MB each (base64 fits typical 5 MB quota)
_MAX_TOTAL_BYTES = 3_200_000


def _ls_key(slug: str | None = None) -> str:
    from agent.profile.workspace import get_active_slug, slugify

    return f"{LS_KEY_PREFIX}{slugify(slug or get_active_slug())}"


def _js_eval_available() -> bool:
    try:
        import streamlit_js_eval  # noqa: F401

        return True
    except ImportError:
        return False


def _ls_get(*, component_key: str, slug: str | None = None) -> Any:
    if not _js_eval_available():
        return None
    from streamlit_js_eval import streamlit_js_eval

    if slug:
        expr = f"localStorage.getItem({json.dumps(_ls_key(slug))})"
    else:
        # This browser's own last workspace (never another user's / the shared default)
        expr = (
            f"(function(){{var c=localStorage.getItem({json.dumps(LS_CURRENT)});"
            f"return c ? localStorage.getItem({json.dumps(LS_KEY_PREFIX)}+c) : null;}})()"
        )
    return streamlit_js_eval(js_expressions=expr, key=component_key)


def _ls_set(payload: dict[str, Any], *, component_key: str) -> Any:
    if not _js_eval_available():
        return None
    from streamlit_js_eval import streamlit_js_eval

    key = _ls_key(payload.get("slug") if isinstance(payload.get("slug"), str) else None)
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return streamlit_js_eval(
        js_expressions=(
            f"localStorage.setItem({json.dumps(key)}, {json.dumps(raw)}); "
            f"localStorage.setItem({json.dumps(LS_CURRENT)}, {json.dumps(key[len(LS_KEY_PREFIX):])}); "
            f"localStorage.removeItem({json.dumps(LS_KEY_LEGACY)}); "
            f"{json.dumps('ok')}"
        ),
        key=component_key,
    )


def build_pack(*, slug: str | None = None) -> dict[str, Any]:
    """Snapshot active workspace for browser storage."""
    from agent.profile.documents import DOC_CATEGORIES, category_dir, list_category_files
    from agent.profile.loader import export_profile_json
    from agent.profile.workspace import get_active_slug, workspace_dir

    if not slug:
        try:
            from agent.dashboard.session_workspace import get_session_slug

            slug = get_session_slug()
        except Exception:  # noqa: BLE001
            slug = get_active_slug()
    slug = slug or get_active_slug()
    docs: list[dict[str, Any]] = []
    total = 0
    skipped: list[str] = []

    for cat, _label, _help in DOC_CATEGORIES:
        for meta in list_category_files(cat, slug=slug):
            path = Path(meta["path"])
            try:
                size = int(meta.get("size") or path.stat().st_size)
            except OSError:
                continue
            if size <= 0 or size > _MAX_FILE_BYTES:
                skipped.append(meta["name"])
                continue
            if total + size > _MAX_TOTAL_BYTES:
                skipped.append(meta["name"])
                continue
            try:
                raw = path.read_bytes()
            except OSError:
                continue
            docs.append(
                {
                    "category": cat,
                    "name": path.name,
                    "rel": meta.get("rel") or f"documents/{cat}/{path.name}",
                    "b64": base64.b64encode(raw).decode("ascii"),
                    "size": size,
                }
            )
            total += size

    return {
        "v": 1,
        "slug": slug,
        "profile": export_profile_json(slug),
        "documents": docs,
        "skipped": skipped,
    }


def restore_pack(pack: dict[str, Any]) -> dict[str, Any]:
    """Write localStorage pack onto disk workspace. Returns summary."""
    from agent.profile.documents import DOC_CATEGORY_IDS, category_dir
    from agent.profile.loader import import_profile_json, switch_workspace
    from agent.profile.workspace import workspace_dir

    if not isinstance(pack, dict):
        return {"ok": False, "error": "invalid pack"}

    from agent.profile.workspace import bind_request_workspace

    slug_raw = str(pack.get("slug") or "default").strip() or "default"
    bind_request_workspace(slug_raw)
    switch_workspace(slug_raw)

    profile = pack.get("profile")
    if isinstance(profile, dict) and profile:
        import_profile_json(profile, merge=False)

    restored = 0
    for item in pack.get("documents") or []:
        if not isinstance(item, dict):
            continue
        cat = str(item.get("category") or "").strip().lower()
        name = str(item.get("name") or "").strip()
        b64 = item.get("b64")
        if cat not in DOC_CATEGORY_IDS or not name or not isinstance(b64, str):
            continue
        # Path traversal guard
        safe_name = Path(name).name
        if not safe_name or safe_name != name.replace("\\", "/").split("/")[-1]:
            continue
        try:
            data = base64.b64decode(b64, validate=False)
        except Exception:  # noqa: BLE001
            continue
        if not data or len(data) > _MAX_FILE_BYTES:
            continue
        dest = category_dir(cat) / safe_name
        if dest.is_file() and dest.stat().st_size == len(data):
            restored += 1
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        restored += 1

    workspace_dir()  # ensure folders
    return {
        "ok": True,
        "slug": slug_raw,
        "docs": restored,
        "has_profile": bool(isinstance(profile, dict) and profile),
    }


def persist_to_browser(*, reason: str = "save") -> None:
    """Push current workspace pack into browser localStorage."""
    pack = build_pack()
    # Also back the workspace up to Supabase (uploads / removed documents)
    try:
        from agent.storage.supabase_sync import schedule_push

        schedule_push(str(pack.get("slug") or ""))
    except Exception:  # noqa: BLE001
        pass
    # Unique-ish key so Streamlit re-runs the write after each change
    n = int(st.session_state.get("_ujfa_ls_write_n", 0)) + 1
    st.session_state["_ujfa_ls_write_n"] = n
    _ls_set(pack, component_key=f"ujfa_ls_write_{reason}_{n}")
    st.session_state["_ujfa_ls_last_pack_meta"] = {
        "slug": pack.get("slug"),
        "docs": len(pack.get("documents") or []),
        "skipped": list(pack.get("skipped") or []),
    }


def hydrate_from_browser() -> None:
    """Once per browser session: restore workspace from localStorage if present."""
    if st.session_state.get("_ujfa_ls_done"):
        return

    if not _js_eval_available():
        st.session_state["_ujfa_ls_done"] = True
        st.warning(
            "Install `streamlit-js-eval` in the dashboard venv for browser localStorage "
            "(run: `.venv\\Scripts\\python.exe -m pip install -r requirements-agent.txt`). "
            "Server files still persist without it."
        )
        return

    raw = _ls_get(component_key="ujfa_ls_read")

    # Component returns None until the iframe finishes — retry once
    if raw is None and not st.session_state.get("_ujfa_ls_waited"):
        st.session_state["_ujfa_ls_waited"] = True
        st.rerun()

    st.session_state["_ujfa_ls_done"] = True

    if not raw:
        # Nothing in browser yet — seed from disk so the next refresh is safe
        persist_to_browser(reason="seed")
        return

    try:
        pack = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, json.JSONDecodeError):
        persist_to_browser(reason="seed_bad")
        return

    if not isinstance(pack, dict) or pack.get("v") != 1:
        persist_to_browser(reason="seed_ver")
        return

    summary = restore_pack(pack)
    st.session_state["_ujfa_ls_restored"] = summary
    if summary.get("ok") and summary.get("slug"):
        try:
            from agent.dashboard.session_workspace import set_session_slug

            set_session_slug(str(summary["slug"]), sync_disk_active=True)
        except Exception:  # noqa: BLE001
            pass
    # Drop widget caches so nickname / form show restored values
    for k in list(st.session_state.keys()):
        if str(k).startswith("setup_"):
            del st.session_state[k]
    # Re-write so quota / skipped list stays accurate
    persist_to_browser(reason="resync")
    st.rerun()
