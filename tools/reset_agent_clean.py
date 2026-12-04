"""Reset agent to clean empty default — no profile data, empty Excel workspace.

Usage:
  python tools/reset_agent_clean.py
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _wipe_personal_library() -> None:
    """Clear repo documents/ + tailored cv/cover_letters (keep templates)."""
    docs = ROOT / "documents"
    keep = {".gitkeep", "README.md"}
    if docs.is_dir():
        for p in docs.rglob("*"):
            if p.is_file() and p.name not in keep:
                p.unlink(missing_ok=True)
        apps = docs / "applications"
        if apps.is_dir():
            for d in apps.iterdir():
                if d.is_dir():
                    shutil.rmtree(d, ignore_errors=True)

    cv_dir = ROOT / "cv"
    if cv_dir.is_dir():
        for p in cv_dir.iterdir():
            if p.is_file() and p.name != "main_example.tex":
                p.unlink(missing_ok=True)

    cover = ROOT / "cover_letters"
    if cover.is_dir():
        keep_cover = {"cover.cls", "cover_example.tex"}
        for p in cover.iterdir():
            if p.is_file() and p.name not in keep_cover:
                p.unlink(missing_ok=True)


def reset_workspace(slug: str) -> dict[str, Any]:
    """Wipe ONE user's workspace (profile, uploads, Excel). Other users are untouched.

    Used by the dashboard Clean button on a hosted site, where a visitor must never
    be able to delete everyone's data.
    """
    from agent.profile.schema import empty_profile
    from agent.profile.workspace import WORKSPACES, slugify, workspace_dir
    from agent.storage.excel_store import ExcelStore

    s = slugify(slug)
    stopped = None
    try:
        from agent.dashboard.discover import stop_continuous_hunt

        stopped = stop_continuous_hunt(s)
    except Exception as exc:  # noqa: BLE001
        stopped = {"ok": False, "error": str(exc)}
    target = WORKSPACES / s
    if target.is_dir():
        shutil.rmtree(target)
    ws = workspace_dir(s)
    prof = empty_profile()
    prof.work_modes = ["remote"]
    prof.mobility = "flexible"
    (ws / "user_profile.json").write_text(
        json.dumps(prof.to_dict(), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    try:
        from agent.profile import loader as _loader

        _loader._CACHE.pop(s, None)
        _loader._CACHE_MTIME.pop(s, None)
    except Exception:  # noqa: BLE001
        pass
    store = ExcelStore(path=ws / "opportunities.xlsx", lock_path=ws / "opportunities.lock")
    store.ensure_workbook()
    return {"ok": True, "workspace": str(ws), "agent_stopped": stopped, "profile": "empty"}


def reset_to_clean(*, wipe_library: bool = True, stop_agent: bool = True) -> dict[str, Any]:
    """Wipe workspaces, Excel, profile, agent state → empty default workspace.

    Safe to call from the dashboard Clean button.
    """
    from agent.profile.schema import empty_profile
    from agent.profile.workspace import ACTIVE_FILE, WORKSPACES, set_active_slug, workspace_dir
    from agent.storage.excel_store import ExcelStore

    stopped = None
    if stop_agent:
        try:
            from agent.scheduler.runner import request_stop_agent

            stopped = request_stop_agent(force=True)
        except Exception as exc:  # noqa: BLE001
            stopped = {"ok": False, "error": str(exc)}

    if wipe_library:
        _wipe_personal_library()

    # Legacy root Excel (pre-workspace)
    legacy_xlsx = ROOT / "data" / "opportunities.xlsx"
    legacy_lock = ROOT / "data" / "opportunities.lock"
    for p in (legacy_xlsx, legacy_lock):
        if p.is_file():
            p.unlink(missing_ok=True)

    if WORKSPACES.is_dir():
        shutil.rmtree(WORKSPACES)
    WORKSPACES.mkdir(parents=True, exist_ok=True)

    set_active_slug("default")
    ws = workspace_dir("default")
    prof = empty_profile()
    prof.work_modes = ["remote"]
    prof.exclude_markets = ["India"]
    prof.mobility = "flexible"
    (ws / "user_profile.json").write_text(
        json.dumps(prof.to_dict(), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    # Clear in-process profile cache if loaded
    try:
        from agent.profile import loader as _loader

        _loader._CACHE.clear()
        _loader._CACHE_MTIME.clear()
    except Exception:  # noqa: BLE001
        pass

    store = ExcelStore(
        path=ws / "opportunities.xlsx",
        lock_path=ws / "opportunities.lock",
    )
    store.ensure_workbook()

    logs = ROOT / "logs"
    cleared_logs: list[str] = []
    for name in (
        "agent_search_state.json",
        "agent_state.json",
        "agent_control.json",
        "agent.pid",
    ):
        p = logs / name
        if p.is_file():
            p.unlink(missing_ok=True)
            cleared_logs.append(name)

    ACTIVE_FILE.write_text(
        json.dumps({"slug": "default", "nickname": "default"}, indent=2),
        encoding="utf-8",
    )

    return {
        "ok": True,
        "workspace": str(ws),
        "workbook": str(store.path),
        "agent_stopped": stopped,
        "cleared_logs": cleared_logs,
        "profile": "empty",
    }


def main() -> int:
    summary = reset_to_clean()
    print("Clean reset OK")
    print(f"  workspace: {summary['workspace']}")
    print(f"  profile: empty (fill My Agent Setup)")
    print(f"  workbook: {summary['workbook']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
