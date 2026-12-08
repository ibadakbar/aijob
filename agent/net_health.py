"""Network health: an online check and per-source circuit breakers.

- ``online()``: a cheap check (DNS + TCP to two well-known hosts) at the start
  of a cycle. When the PC is offline the cycle is skipped instead of burning
  minutes on timeouts and marking every board as failed.
- ``breaker``: after ``threshold`` failures in a row a source is paused for a
  cool-down that doubles each time (30 min → 1 h → 2 h ..., capped at 6 h).
  One success closes it again. State is a small JSON file in the workspace, so
  pauses survive an agent restart.
"""

from __future__ import annotations

import json
import socket
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional, TypeVar

T = TypeVar("T")

_PROBES = (("api.github.com", 443), ("www.cloudflare.com", 443), ("dns.google", 443))
_online_cache: tuple[float, bool] = (0.0, True)


def online(*, timeout: float = 4.0, cache_seconds: float = 60.0) -> bool:
    """True when at least one probe host resolves and accepts a TCP connection."""
    global _online_cache
    at, val = _online_cache
    if time.monotonic() - at < cache_seconds:
        return val
    ok = False
    for host, port in _PROBES:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                ok = True
                break
        except OSError:
            continue
    _online_cache = (time.monotonic(), ok)
    return ok


def looks_like_network_error(exc: BaseException | str) -> bool:
    s = str(exc).lower()
    return any(
        k in s
        for k in (
            "dns", "getaddrinfo", "name or service not known", "temporary failure in name resolution",
            "nodename nor servname", "connecterror", "connection refused", "network is unreachable",
            "timed out", "timeout", "no route to host", "connection reset", "11001",
        )
    )


class Breaker:
    def __init__(self, path: Optional[Path] = None, *, threshold: int = 3, base_minutes: int = 30, cap_minutes: int = 360):
        self._path = path
        self.threshold = threshold
        self.base = base_minutes * 60
        self.cap = cap_minutes * 60
        self._lock = threading.Lock()
        self._state: Optional[dict[str, dict[str, Any]]] = None

    # -- storage ---------------------------------------------------------
    def _file(self) -> Path:
        if self._path is not None:
            return self._path
        try:
            from agent.profile.workspace import workspace_dir

            return workspace_dir() / "tmp" / "source_health.json"
        except Exception:  # noqa: BLE001
            return Path(__file__).resolve().parents[1] / "logs" / "source_health.json"

    def _load(self) -> dict[str, dict[str, Any]]:
        if self._state is None:
            try:
                self._state = dict(json.loads(self._file().read_text(encoding="utf-8")))
            except (OSError, ValueError):
                self._state = {}
        return self._state

    def _save(self) -> None:
        p = self._file()
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(self._state or {}, indent=1), encoding="utf-8")
        except OSError:
            pass

    # -- API ---------------------------------------------------------------
    def allow(self, name: str) -> bool:
        with self._lock:
            s = self._load().get(name) or {}
            return float(s.get("paused_until") or 0) <= time.time()

    def ok(self, name: str) -> None:
        with self._lock:
            st = self._load()
            s = st.get(name) or {}
            if s.get("fails") or s.get("paused_until"):
                st[name] = {"fails": 0, "trips": 0, "last_ok": _now()}
                self._save()
            elif "last_ok" not in s:
                st[name] = {"fails": 0, "trips": 0, "last_ok": _now()}
                self._save()

    def fail(self, name: str, err: Any = "") -> None:
        with self._lock:
            st = self._load()
            s = st.setdefault(name, {"fails": 0, "trips": 0})
            s["fails"] = int(s.get("fails") or 0) + 1
            s["last_error"] = str(err)[:200]
            s["last_fail"] = _now()
            if s["fails"] >= self.threshold:
                trips = int(s.get("trips") or 0)
                pause = min(self.cap, self.base * (2**trips))
                s["paused_until"] = time.time() + pause
                s["paused_until_human"] = datetime.fromtimestamp(s["paused_until"]).isoformat(timespec="minutes")
                s["trips"] = trips + 1
                s["fails"] = 0
            self._save()

    def status(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            now = time.time()
            return {
                k: {**v, "paused": float(v.get("paused_until") or 0) > now}
                for k, v in sorted(self._load().items())
            }

    def guard(self, name: str, fn: Callable[[], T], *, default: T) -> T:
        """Run ``fn`` unless paused; record the outcome. Exceptions propagate after recording."""
        if not self.allow(name):
            return default
        try:
            out = fn()
        except Exception as exc:
            self.fail(name, exc)
            raise
        self.ok(name)
        return out


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


breaker = Breaker()
