"""Reset agent to clean empty default — no profile data, empty Excel workspace.

Usage:
  python tools/reset_agent_clean.py
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent.profile.schema import empty_profile
from agent.profile.workspace import WORKSPACES, ACTIVE_FILE, set_active_slug, workspace_dir
from agent.storage.excel_store import ExcelStore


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


def main() -> int:
    _wipe_personal_library()

    # Remove all workspaces
    if WORKSPACES.is_dir():
        shutil.rmtree(WORKSPACES)
    WORKSPACES.mkdir(parents=True, exist_ok=True)

    # Fresh default workspace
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

    store = ExcelStore(
        path=ws / "opportunities.xlsx",
        lock_path=ws / "opportunities.lock",
    )
    store.ensure_workbook()

    # Clear agent runtime state (keep log files but reset search streak)
    logs = ROOT / "logs"
    for name in (
        "agent_search_state.json",
        "agent_state.json",
        "agent_control.json",
        "agent.pid",
    ):
        p = logs / name
        if p.is_file():
            p.unlink(missing_ok=True)

    ACTIVE_FILE.write_text(
        json.dumps({"slug": "default", "nickname": "default"}, indent=2),
        encoding="utf-8",
    )

    print("Clean reset OK")
    print(f"  workspace: {ws}")
    print(f"  profile: empty (fill My Agent Setup)")
    print(f"  workbook: {store.path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
