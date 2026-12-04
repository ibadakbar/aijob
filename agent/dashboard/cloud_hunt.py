"""Keep searching on hosts that can't run a separate agent process (Streamlit Cloud).

Start launches a background thread inside the web app for that user. It repeats
jobs -> client leads -> emails & phones every few minutes until Stop, or until
the app goes to sleep. Rounds run one at a time so a small free server isn't
overloaded when several users press Start.

The registry lives on ``sys`` because the dashboard reloads ``agent.*`` modules
on every page run; a module-level dict would be lost.
"""

from __future__ import annotations

import sys
import threading
import time
from typing import Any

ROUND_GAP_MINUTES = 15
MAX_HOURS = 12


def _registry() -> dict[str, Any]:
    reg = getattr(sys, "_ujfa_cloud_hunts", None)
    if reg is None:
        reg = {"threads": {}, "stops": {}, "round_lock": threading.Lock(), "info": {}}
        sys._ujfa_cloud_hunts = reg  # type: ignore[attr-defined]
    return reg


def is_running(slug: str) -> bool:
    t = _registry()["threads"].get(slug)
    return bool(t and t.is_alive())


def running_slugs() -> list[str]:
    return [s for s, t in _registry()["threads"].items() if t.is_alive()]


def info(slug: str) -> dict[str, Any]:
    return dict(_registry()["info"].get(slug) or {})


def _loop(slug: str, stop: threading.Event, gap_s: float) -> None:
    reg = _registry()
    deadline = time.time() + MAX_HOURS * 3600
    rounds = 0
    while not stop.is_set() and time.time() < deadline:
        reg["info"][slug] = {"state": "waiting_turn", "rounds": rounds}
        with reg["round_lock"]:
            if stop.is_set():
                break
            reg["info"][slug] = {"state": "searching", "rounds": rounds, "since": time.time()}
            try:
                from agent.dashboard.discover import run_inline_discovery

                out = run_inline_discovery(engine="all", slug=slug)
                reg["info"][slug]["last_added"] = int(out.get("added") or 0)
            except Exception as exc:  # noqa: BLE001 — keep looping
                reg["info"][slug]["error"] = str(exc)[:200]
        rounds += 1
        reg["info"][slug] = {**reg["info"][slug], "state": "resting", "rounds": rounds,
                             "next_at": time.time() + gap_s}
        stop.wait(gap_s)
    reg["info"][slug] = {**reg["info"].get(slug, {}), "state": "stopped"}


def start(slug: str, *, gap_minutes: float | None = None) -> dict[str, Any]:
    reg = _registry()
    if gap_minutes is None:
        gap_minutes = ROUND_GAP_MINUTES
    if is_running(slug):
        return {"ok": True, "already_running": True}
    stop = threading.Event()
    t = threading.Thread(
        target=_loop, args=(slug, stop, gap_minutes * 60), name=f"hunt-{slug}", daemon=True
    )
    reg["stops"][slug] = stop
    reg["threads"][slug] = t
    t.start()
    return {"ok": True, "already_running": False, "started": True}


def stop(slug: str) -> dict[str, Any]:
    reg = _registry()
    ev = reg["stops"].get(slug)
    if ev:
        ev.set()
    return {"ok": True, "stopped": True, "was_running": bool(ev)}
