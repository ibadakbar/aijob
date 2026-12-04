"""Turn the agent activity log into a plain step-by-step list for the dashboard.

The background agent writes every search method it runs to
``logs/agent_activity.log``. This reads the newest round for one user and says,
for each method, whether it is waiting, running or done (and how many it found).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

# Engine key in the log -> what the user sees
ENGINE_LABELS: dict[str, str] = {
    "jobs": "1. Jobs",
    "clients": "2. Client leads",
    "enrichment": "3. Emails & phones",
}
ENGINE_ORDER = ["jobs", "clients", "enrichment"]

# Method name in the log -> plain name
_METHOD_NAMES: list[tuple[str, str]] = [
    ("freehire:", "Job board search"),
    ("jobspy", "Indeed / LinkedIn / Glassdoor"),
    ("google_dork", "Google search for job posts"),
    ("hackernews_freelancer", "Hacker News freelancer threads"),
    ("reddit_forhire", "Reddit hiring posts"),
    ("freelancer_com", "Freelancer.com projects"),
    ("web_posts", "Web posts (X, LinkedIn, forums)"),
    ("craigslist", "Craigslist gigs"),
    ("remoteok", "RemoteOK"),
    ("remotive", "Remotive"),
    ("contact_chain", "Company sites for emails & phones"),
]

_JOB_METHODS = {"Job board search", "Indeed / LinkedIn / Glassdoor", "Google search for job posts"}

_LINE = re.compile(r"^\[(\d\d:\d\d:\d\d)\] (.*)$")
_START = re.compile(r"▶ ENGINE START: (\w+)")
_DONE = re.compile(r"✔ ENGINE DONE: (\w+)(?: \| (.*))?")
_S_START = re.compile(r"SCRAPE ▶ ([^|]+?)\s*(?:\||$)")
_S_DONE = re.compile(r"SCRAPE ✔ (.+?) → (\d+) hits")
_S_FAIL = re.compile(r"SCRAPE ✖ (.+?) failed")
_USER = re.compile(r"USER ▶ (\S+)")
_SAVE = re.compile(r"SAVE\s+✔ added=(\d+)")


def method_label(raw: str) -> str:
    low = raw.lower()
    for key, name in _METHOD_NAMES:
        if key in low:
            return name
    return raw.split(":")[-1].replace("_", " ").strip() or raw


def read_tail(path: Path, max_bytes: int = 120_000) -> list[str]:
    if not path.is_file():
        return []
    with path.open("rb") as fh:
        size = path.stat().st_size
        fh.seek(max(0, size - max_bytes))
        lines = fh.read().decode("utf-8", errors="replace").splitlines()
    return lines[1:] if size > max_bytes else lines


def parse_round(lines: list[str], slug: str) -> dict[str, Any]:
    """Newest round (from the last jobs start) for ``slug``.

    Lines after a ``USER ▶ other`` marker belong to someone else and are skipped.
    Logs written before markers existed count for everyone.
    """
    events: list[tuple[str, str]] = []
    current: str | None = None
    for raw in lines:
        m = _LINE.match(raw.rstrip())
        if not m:
            continue
        ts, body = m.group(1), m.group(2)
        um = _USER.search(body)
        if um:
            current = um.group(1)
            continue
        if current is not None and current != slug:
            continue
        events.append((ts, body))

    # Start of the newest round = last jobs engine start (else any engine start)
    begin = None
    for i in range(len(events) - 1, -1, -1):
        sm = _START.search(events[i][1])
        if sm and sm.group(1) == "jobs":
            begin = i
            break
    if begin is None:
        for i in range(len(events) - 1, -1, -1):
            if _START.search(events[i][1]):
                begin = i
                break
    if begin is None:
        return {"started_at": "", "engines": {}, "last_time": ""}

    engines: dict[str, dict[str, Any]] = {}
    cur: str | None = None
    for ts, body in events[begin:]:
        sm = _START.search(body)
        if sm:
            cur = sm.group(1)
            engines[cur] = {"status": "running", "methods": {}, "summary": "", "added": None}
            continue
        if cur is None:
            continue
        eng = engines[cur]
        # Job-board methods always belong under Jobs (two passes can overlap)
        rawname = (_S_FAIL.search(body) or _S_DONE.search(body) or _S_START.search(body))
        if rawname and "jobs" in engines and method_label(rawname.group(1)) in _JOB_METHODS:
            eng = engines["jobs"]
        dm = _DONE.search(body)
        if dm and dm.group(1) == cur:
            eng["status"] = "done"
            eng["summary"] = dm.group(2) or ""
            am = re.search(r"added=(\d+)", eng["summary"])
            if am:
                eng["added"] = int(am.group(1))
            continue
        sv = _SAVE.search(body)
        if sv:
            eng["added"] = int(sv.group(1))
            continue
        fm = _S_FAIL.search(body)
        if fm:
            _bump(eng, fm.group(1), status="failed")
            continue
        dn = _S_DONE.search(body)
        if dn:
            _bump(eng, dn.group(1), status="done", hits=int(dn.group(2)))
            continue
        st = _S_START.search(body)
        if st:
            _bump(eng, st.group(1), status="running")
    return {"started_at": events[begin][0], "engines": engines, "last_time": events[-1][0]}


def _bump(eng: dict[str, Any], raw: str, *, status: str, hits: int = 0) -> None:
    label = method_label(raw.strip())
    m = eng["methods"].setdefault(label, {"status": status, "hits": 0, "runs": 0})
    if status == "running":
        m["status"] = "running"
        return
    m["runs"] += 1
    m["hits"] += hits
    # A method with several searches: running while any is open, else last result
    m["status"] = status if status == "failed" and m["hits"] == 0 else "done"


def render_markdown(round_info: dict[str, Any], *, agent_alive: bool) -> str:
    engines = round_info.get("engines") or {}
    if not engines:
        return "⏳ Getting ready… the first search step will show here in a moment."
    out: list[str] = [f"Round started at **{round_info.get('started_at')}** "
                      f"(last activity {round_info.get('last_time')})"]
    for key in ENGINE_ORDER:
        label = ENGINE_LABELS[key]
        eng = engines.get(key)
        if not eng:
            out.append(f"- ⬜ **{label}** — waiting its turn")
            continue
        if eng["status"] == "done":
            added = eng.get("added")
            tail = f" — done, **{added} new saved**" if added is not None else " — done"
            out.append(f"- ✅ **{label}**{tail}")
        else:
            icon = "🔄" if agent_alive else "⏸️"
            out.append(f"- {icon} **{label}** — searching now…")
        for name, m in eng["methods"].items():
            if m["status"] == "running":
                out.append(f"    - 🔄 {name} — searching…")
            elif m["status"] == "failed":
                out.append(f"    - ⚠️ {name} — site didn't answer, skipped")
            else:
                out.append(f"    - ✔️ {name} — {m['hits']} found")
    return "\n".join(out)
