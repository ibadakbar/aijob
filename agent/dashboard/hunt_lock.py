"""Per-workspace hunt lock — prevents concurrent tabs clobbering the same Excel."""

from __future__ import annotations

import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from agent.profile.workspace import slugify, workspace_dir


def lock_path(slug: str) -> Path:
    return workspace_dir(slugify(slug)) / ".hunt.lock"


def is_locked(slug: str, *, max_age_sec: float = 600) -> tuple[bool, str]:
    path = lock_path(slug)
    if not path.exists():
        return False, ""
    try:
        raw = path.read_text(encoding="utf-8").strip()
        pid_s, started_s, *_ = (raw.split("|") + ["", "", ""])[:3]
        started = float(started_s or 0)
        if started and (time.time() - started) > max_age_sec:
            path.unlink(missing_ok=True)
            return False, "stale"
        return True, f"pid={pid_s or '?'} started={started_s or '?'}"
    except Exception:  # noqa: BLE001
        return True, "unknown"


@contextmanager
def hunt_lock(slug: str, *, max_age_sec: float = 600) -> Iterator[dict]:
    """Acquire exclusive hunt lock for this workspace slug."""
    target = slugify(slug)
    path = lock_path(target)
    path.parent.mkdir(parents=True, exist_ok=True)
    locked, info = is_locked(target, max_age_sec=max_age_sec)
    if locked:
        yield {"ok": False, "busy": True, "info": info, "slug": target}
        return
    payload = f"{os.getpid()}|{time.time():.0f}|hunt"
    path.write_text(payload, encoding="utf-8")
    try:
        yield {"ok": True, "busy": False, "slug": target, "path": str(path)}
    finally:
        try:
            if path.exists():
                cur = path.read_text(encoding="utf-8").strip()
                if cur.startswith(f"{os.getpid()}|"):
                    path.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass
