"""Parse Greenhouse / Lever / Ashby URLs → board slug → pull full remote board."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import unquote

from .model import NormalizedJob
from .sources.ashby import AshbySource
from .sources.greenhouse import GreenhouseSource
from .sources.lever import LeverSource

_ATS_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "greenhouse",
        re.compile(
            r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/"
            r"(?:embed/job_board\?for=)?([A-Za-z0-9_-]+)",
            re.I,
        ),
    ),
    (
        "lever",
        re.compile(r"jobs\.(?:eu\.)?lever\.co/([A-Za-z0-9_.-]+)", re.I),
    ),
    (
        "ashby",
        re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9_.%-]+)", re.I),
    ),
]

_SKIP_SLUGS = frozenset({"v1", "embed", "jobs", "job", "api", "posting-api"})


def parse_ats_url(url: str) -> tuple[str, str] | None:
    """Return (ats, slug) or None."""
    for ats, rx in _ATS_PATTERNS:
        m = rx.search(url or "")
        if not m:
            continue
        slug = unquote(m.group(1)).strip()
        if not slug or slug.casefold() in _SKIP_SLUGS:
            continue
        return ats, slug
    return None


def boards_from_urls(
    urls: list[str],
    *,
    max_boards: int = 12,
) -> dict[str, list[dict[str, str]]]:
    """Group unique ATS boards discovered from listing/company URLs."""
    out: dict[str, list[dict[str, str]]] = {
        "greenhouse": [],
        "lever": [],
        "ashby": [],
    }
    seen: set[tuple[str, str]] = set()
    for url in urls:
        if sum(len(v) for v in out.values()) >= max_boards:
            break
        hit = parse_ats_url(url)
        if not hit:
            continue
        ats, slug = hit
        key = (ats, slug.casefold())
        if key in seen:
            continue
        seen.add(key)
        out[ats].append({"token": slug, "company": slug})
    return out


def expand_ats_urls(
    urls: list[str],
    *,
    role_filter: bool = True,
    max_jobs: int = 80,
    max_per_board: int = 10,
) -> tuple[list[NormalizedJob], list[str], dict[str, Any]]:
    """Pull remote-ish roles from every distinct ATS board found in URLs."""
    boards = boards_from_urls(urls)
    jobs: list[NormalizedJob] = []
    errors: list[str] = []
    meta: dict[str, Any] = {
        "boards": {k: [b["token"] for b in v] for k, v in boards.items() if v},
        "url_count": len(urls),
    }

    adapters = {
        "greenhouse": GreenhouseSource(),
        "lever": LeverSource(),
        "ashby": AshbySource(),
    }
    for ats, adapter in adapters.items():
        board_list = boards.get(ats) or []
        if not board_list:
            continue
        remaining = max(0, max_jobs - len(jobs))
        if remaining <= 0:
            break
        result = adapter.fetch(
            boards=board_list,
            role_filter=role_filter,
            max_jobs=remaining,
            max_per_board=max_per_board,
        )
        jobs.extend(result.jobs)
        errors.extend(result.errors)
        meta[f"{ats}_count"] = len(result.jobs)

    return jobs, errors, meta
