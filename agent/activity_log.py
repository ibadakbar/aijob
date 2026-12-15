"""Human-readable live activity log — what the agent is reading / scraping.

Writes to:
  - logs/agent_activity.log  (clean, watch with: Get-Content logs\\agent_activity.log -Wait)
  - opportunity_agent logger (also lands in logs/agent.log + console)
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parents[1]
ACTIVITY_PATH = ROOT / "logs" / "agent_activity.log"
_lock = threading.Lock()
_log = logging.getLogger("opportunity_agent")
_activity_handler_ready = False


def _ensure_activity_handler() -> None:
    global _activity_handler_ready
    if _activity_handler_ready:
        return
    ACTIVITY_PATH.parent.mkdir(parents=True, exist_ok=True)
    # Dedicated handler so activity lines are easy to tail even if other noise grows
    for h in _log.handlers:
        if getattr(h, "_agent_activity", False):
            _activity_handler_ready = True
            return
    fh = logging.FileHandler(ACTIVITY_PATH, encoding="utf-8")
    fh.setLevel(logging.INFO)
    fh.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    fh._agent_activity = True  # type: ignore[attr-defined]
    _log.addHandler(fh)
    _activity_handler_ready = True


def _write(line: str) -> None:
    _ensure_activity_handler()
    stamp = datetime.now().strftime("%H:%M:%S")
    text = f"[{stamp}] {line}"
    with _lock:
        try:
            with ACTIVITY_PATH.open("a", encoding="utf-8") as fh:
                fh.write(text + "\n")
                fh.flush()
        except OSError:
            pass
    _log.info("%s", line)


def banner(title: str) -> None:
    _write("=" * 64)
    _write(f"▶ {title}")
    _write("=" * 64)


def engine_start(name: str, detail: str = "") -> None:
    extra = f" — {detail}" if detail else ""
    banner(f"ENGINE START: {name}{extra}")


def engine_done(name: str, summary: str = "") -> None:
    extra = f" | {summary}" if summary else ""
    _write(f"✔ ENGINE DONE: {name}{extra}")
    _write("-" * 64)


def scrape_start(source: str, *, query: str = "", url: str = "", note: str = "") -> None:
    bits = [f"SCRAPE ▶ {source}"]
    if query:
        bits.append(f"query={query[:160]}")
    if url:
        bits.append(f"url={url[:160]}")
    if note:
        bits.append(note)
    _write(" | ".join(bits))


def scrape_done(
    source: str,
    *,
    hits: int = 0,
    samples: Iterable[Any] | None = None,
    error: str = "",
    errors: Iterable[str] | None = None,
) -> None:
    """Log a finished scrape. ``errors``: problems a source reported without raising
    (e.g. HTTP 403 on every request) — counted as a failure when nothing came back."""
    soft = [str(e) for e in (errors or []) if e]
    if not error and soft and not hits:
        error = "; ".join(soft[:3])
    try:
        from agent.quality.source_health import record_run

        record_run(source, hits=hits, error=error)
    except Exception:  # noqa: BLE001
        pass
    if error:
        _write(f"SCRAPE ✖ {source} failed: {error[:240]}")
        return
    _write(f"SCRAPE ✔ {source} → {hits} hits" + (f" ({len(soft)} warnings: {soft[0][:120]})" if soft else ""))
    for i, sample in enumerate(list(samples or [])[:5], 1):
        _write(f"   {i}. {_fmt_sample(sample)}")


def reading(url: str, *, company: str = "", page: str = "") -> None:
    who = f"{company} " if company else ""
    kind = f" ({page})" if page else ""
    _write(f"READ  ▶ {who}{url[:180]}{kind}")


def found_contact(*, company: str, email: str = "", phone: str = "", whatsapp: str = "") -> None:
    parts = []
    if email:
        parts.append(f"email={email}")
    if phone:
        parts.append(f"phone={phone}")
    if whatsapp:
        parts.append(f"wa={whatsapp}")
    if not parts:
        return
    _write(f"FOUND ✔ {company or '?'} | {' | '.join(parts)}")


def save_summary(*, added: int = 0, updated: int = 0, kept: int = 0, dropped: int = 0) -> None:
    _write(
        f"SAVE  ✔ added={added} updated={updated} kept={kept} dropped={dropped}"
    )


def note(msg: str) -> None:
    _write(f"INFO  · {msg}")


def _fmt_sample(sample: Any) -> str:
    if isinstance(sample, dict):
        company = str(sample.get("company") or sample.get("Company") or "?")[:28]
        title = str(
            sample.get("title")
            or sample.get("role_or_title")
            or sample.get("Role / Project Title")
            or "?"
        )[:55]
        return f"{company} — {title}"
    company = str(getattr(sample, "company", "") or "?")[:28]
    title = str(
        getattr(sample, "role_or_title", "")
        or getattr(sample, "title", "")
        or "?"
    )[:55]
    return f"{company} — {title}"
