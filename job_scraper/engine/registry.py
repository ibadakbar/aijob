"""Employer-registry sweep: read a rotating slice of ~31k employer boards per cycle.

Ported idea: career-ops ``scan`` over its employer registry (data CC BY 4.0,
see job_scraper/data/employers/README.md). The registry is a list of
employer → ATS → board pointers with no countries, so every board is read live
from the employer's own ATS API and the normal gates decide what survives.

Each cycle:

1. Walk the combined list (curated ``boards.json`` first, then the registry,
   interleaved across ATS so every cycle touches every ATS) from a saved cursor.
2. Skip boards known to be dead (404) or empty for our roles, until their
   recheck window passes.
3. Read ``boards_per_cycle`` due boards in a thread pool, with at most
   ``per_ats`` requests in flight per ATS API host and a small gap between
   starts, so no single host is hammered.
4. Keep titles that pass the adapter's role filter and the optional
   ``title_ok`` callable (the profile's title filter), then the Path A/B/PK
   verdict.

State (cursor plus per-board memory) is a small JSON file whose path the
caller passes in.
"""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Optional

from .model import NormalizedJob
from .path_filter import filter_path_ab
from .sources import LIVE_SOURCES

DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "employers"
ATS_KEYS = (
    "greenhouse",
    "ashby",
    "lever",
    "workable",
    "smartrecruiters",
    "personio",
    "recruitee",
    "teamtailor",
    "pinpoint",
    "homerun",
)


@dataclass(frozen=True)
class Board:
    ats: str
    token: str
    company: str

    @property
    def key(self) -> str:
        return f"{self.ats}:{self.token.lower()}"


def load_registry(curated: Optional[dict[str, list[dict[str, str]]]] = None) -> list[Board]:
    """Curated boards first, then the vendored registry, round-robin across ATS."""
    per_ats: dict[str, list[Board]] = {k: [] for k in ATS_KEYS}
    seen: set[str] = set()

    def add(ats: str, token: str, company: str) -> None:
        token = (token or "").strip()
        if not token or token.startswith("//") or (company or "").upper() == "SKIP":
            return
        b = Board(ats, token, (company or token).strip())
        if b.key in seen:
            return
        seen.add(b.key)
        per_ats[ats].append(b)

    for ats in ATS_KEYS:
        for row in (curated or {}).get(ats) or []:
            add(ats, row.get("token", ""), row.get("company", ""))
        path = DATA_DIR / f"{ats}.ndjson"
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            add(ats, str(row.get("t") or ""), str(row.get("c") or ""))

    out: list[Board] = []
    lists = [per_ats[k] for k in ATS_KEYS]
    for i in range(max((len(x) for x in lists), default=0)):
        for lst in lists:
            if i < len(lst):
                out.append(lst[i])
    return out


def _load_state(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("cursor", 0)
            data.setdefault("boards", {})
            return data
    except (OSError, ValueError):
        pass
    return {"cursor": 0, "boards": {}}


class _Pacer:
    """At most ``per_ats`` in-flight requests per ATS, ``gap`` seconds between starts."""

    def __init__(self, per_ats: int, gap: float) -> None:
        self._sems = {k: threading.Semaphore(max(1, per_ats)) for k in ATS_KEYS}
        self._locks = {k: threading.Lock() for k in ATS_KEYS}
        self._last = {k: 0.0 for k in ATS_KEYS}
        self._gap = gap

    def run(self, ats: str, fn: Callable[[], Any]) -> Any:
        with self._sems[ats]:
            # personio / teamtailor / recruitee boards sit on their own hosts,
            # but the gap still spreads load on shared CDNs
            with self._locks[ats]:
                wait = self._last[ats] + self._gap - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                self._last[ats] = time.monotonic()
            return fn()


def _classify(result: Any) -> str:
    """dead | empty | hit | error for one board's FetchResult."""
    errs = " ".join(result.errors or [])
    if result.jobs:
        return "hit"
    if "404" in errs or "410" in errs or "Not Found" in errs:
        return "dead"
    if errs:
        return "error"
    return "empty"


def sweep(
    *,
    state_path: Path,
    boards_per_cycle: int = 250,
    workers: int = 8,
    per_ats: int = 2,
    gap: float = 0.15,
    dead_recheck_days: int = 30,
    empty_recheck_days: int = 7,
    max_per_board: int = 8,
    title_ok: Optional[Callable[[str], bool]] = None,
    curated: Optional[dict[str, list[dict[str, str]]]] = None,
    path_ab_only: bool = True,
) -> dict[str, Any]:
    boards = load_registry(curated)
    if not boards:
        return {"jobs": [], "meta": {"boards_total": 0}}
    state = _load_state(state_path)
    memory: dict[str, dict[str, str]] = state["boards"]
    now = datetime.now()

    def due(b: Board) -> bool:
        m = memory.get(b.key)
        if not m:
            return True
        days = {"dead": dead_recheck_days, "empty": empty_recheck_days}.get(m.get("s", ""), 0)
        if not days:
            return True
        try:
            return datetime.fromisoformat(m.get("at", "")) < now - timedelta(days=days)
        except ValueError:
            return True

    n = len(boards)
    cursor = int(state.get("cursor") or 0) % n
    batch: list[Board] = []
    steps = 0
    while len(batch) < boards_per_cycle and steps < n:
        b = boards[(cursor + steps) % n]
        steps += 1
        if due(b):
            batch.append(b)
    new_cursor = (cursor + steps) % n

    pacer = _Pacer(per_ats, gap)

    def read(b: Board) -> tuple[Board, Any]:
        adapter = LIVE_SOURCES[b.ats]()
        kwargs: dict[str, Any] = {
            "boards": [{"token": b.token, "company": b.company}],
            "role_filter": True,
            "max_jobs": max_per_board,
            "max_per_board": max_per_board,
        }
        try:
            return b, pacer.run(b.ats, lambda: adapter.fetch(**kwargs))
        except Exception as exc:  # noqa: BLE001 - one bad board never stops the sweep
            from .sources.base import FetchResult

            return b, FetchResult(jobs=[], errors=[f"{b.ats}/{b.token}: {exc}"], meta={})

    t0 = time.monotonic()
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        results = list(pool.map(read, batch))

    jobs: list[NormalizedJob] = []
    counts = {"hit": 0, "empty": 0, "dead": 0, "error": 0}
    stamp = now.isoformat(timespec="seconds")
    title_dropped = 0
    for b, res in results:
        kind = _classify(res)
        counts[kind] += 1
        if kind in ("dead", "empty", "hit"):
            memory[b.key] = {"s": kind, "at": stamp}
        for j in res.jobs:
            if title_ok is not None and not title_ok(j.title or ""):
                title_dropped += 1
                continue
            j.raw = {**(j.raw or {}), "registry": b.key}
            jobs.append(j)

    near: list[dict[str, str]] = []
    if path_ab_only:
        jobs, near = filter_path_ab(jobs)

    hits: list[dict[str, Any]] = []
    for j in jobs:
        hit = j.to_scrape_hit()
        hit["description"] = (j.description or "")[:6000] or None
        hit["portal"] = f"registry-{j.source}"
        if j.raw.get("path"):
            hit["path"] = j.raw["path"]
        hits.append(hit)

    # Mostly errors = the network or an API was down, not the boards. Keep the
    # cursor so the same boards are read next cycle instead of being skipped
    # for a whole rotation.
    stalled = bool(batch) and counts["error"] >= max(3, len(batch) // 2)
    state["cursor"] = cursor if stalled else new_cursor
    state["boards"] = memory
    state["last_run"] = stamp
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, separators=(",", ":")), encoding="utf-8")

    return {
        "jobs": hits,
        "meta": {
            "boards_total": n,
            "boards_read": len(batch),
            "cursor": state["cursor"],
            "stalled": stalled,
            "seconds": round(time.monotonic() - t0, 1),
            "title_dropped": title_dropped,
            "path_near_misses": len(near),
            **counts,
        },
    }
