"""Companies that hire remotely worldwide — from the remoteintech/remote-jobs directory.

https://github.com/remoteintech/remote-jobs (remoteintech.company) is a community list of
~900 remote-friendly tech companies, each with a region, website, technologies and a
"How to apply" link. Companies marked **worldwide** whose technologies overlap the
profile become "company" rows (Companies sheet) with their careers link; the contact
chain then looks for a published email on their site.

One 2–3 MB download of the repo archive, at most once a week (cached in the workspace).

Second list: yanirs/established-remote ("established remote companies hiring globally"),
a README table with each company's website, tech stack and jobs page.
"""

from __future__ import annotations

import io
import json
import re
import tarfile
import time
import urllib.request
from pathlib import Path
from typing import Any

from agent.activity_log import note, scrape_done, scrape_start
from agent.models.opportunity import OpportunityRecord, make_opportunity_id, now_discovered
from agent.quality.pipeline import apply_quality_gates
from agent.storage.excel_store import ExcelStore

ARCHIVE_URL = "https://codeload.github.com/remoteintech/remote-jobs/tar.gz/refs/heads/main"
DIRECTORY_URL = "https://remoteintech.company"
REFRESH_DAYS = 7
MAX_NEW_PER_RUN = 40

_FIELD = re.compile(r"(?m)^(\w+):\s*(.*)$")


def parse_company(md: str) -> dict[str, Any] | None:
    """Frontmatter + 'How to apply' / blurb sections of one company file."""
    m = re.match(r"(?s)^---\s*\n(.*?)\n---\s*\n(.*)$", md)
    if not m:
        return None
    front, body = m.group(1), m.group(2)
    data: dict[str, Any] = {k: v.strip().strip('"') for k, v in _FIELD.findall(front)}
    block = re.search(r"(?m)^technologies:\s*\n((?:[ \t]*-[ \t]*.+\n?)+)", front)
    data["technologies"] = _tech_list(block.group(1)) if block else []

    def section(name: str) -> str:
        s = re.search(rf"(?s)##\s*{name}\s*\n(.*?)(?=\n##\s|\Z)", body, re.I)
        return s.group(1).strip() if s else ""

    data["blurb"] = section("Company blurb")[:1200]
    apply = section("How to apply")
    link = re.search(r"https?://[^\s)\]>\"']+", apply)
    data["apply_url"] = link.group(0).rstrip(".,") if link else ""
    tech_text = section("Company technologies")
    if tech_text:
        data["technologies"] += _tech_list(tech_text)
    data["technologies"] = list(dict.fromkeys(data["technologies"]))
    data["title"] = str(data.get("title") or "").strip(" <>*_")
    return data if data.get("title") else None


def _tech_list(text: str) -> list[str]:
    """'- ruby\n- react.js' or 'Ruby, Web' or '* go' -> ['ruby', 'react.js']."""
    out = []
    for t in re.split(r"[,/\n]", text):
        t = re.sub(r"^[\s*\-•]+", "", t).strip().lower()
        if 1 < len(t) <= 30:
            out.append(t)
    return out


def load_directory(cache: Path) -> list[dict[str, Any]]:
    """All companies (cached for REFRESH_DAYS)."""
    try:
        if time.time() - cache.stat().st_mtime < REFRESH_DAYS * 86400:
            return json.loads(cache.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    from job_scraper.engine.http import UA

    req = urllib.request.Request(ARCHIVE_URL, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = resp.read()
    out = []
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
        for m in tf.getmembers():
            if not re.search(r"/src/companies/[^/]+\.md$", m.name):
                continue
            fh = tf.extractfile(m)
            if fh is None:
                continue
            c = parse_company(fh.read().decode("utf-8", "replace"))
            if c:
                out.append(c)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(out), encoding="utf-8")
    return out


ESTABLISHED_URL = "https://raw.githubusercontent.com/yanirs/established-remote/master/README.md"
_MD_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")


def parse_established(md: str) -> list[dict[str, Any]]:
    """Rows of the established-remote table: Company | Business | Tech | Comp | Jobs."""
    out = []
    for line in md.splitlines():
        cells = [c.strip() for c in line.split("|")]
        if len(cells) < 5 or set(cells[1].strip()) <= {"-", " "}:
            continue
        m = _MD_LINK.search(cells[0])
        if not m:
            continue
        jobs = ""
        for label, href in _MD_LINK.findall(cells[4]):
            if label.strip().lower() in ("jobs", "careers", "job page"):
                jobs = href
                break
        name = m.group(1).strip()
        out.append(
            {
                "title": name,
                "slug": re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-"),
                "website": m.group(2).strip(),
                "region": "worldwide",
                "remote_policy": "fully remote (hires globally)",
                "technologies": _tech_list(cells[2]),
                "blurb": cells[1],
                "apply_url": jobs,
                "list": "established-remote",
            }
        )
    return out


def load_established(cache: Path) -> list[dict[str, Any]]:
    try:
        if time.time() - cache.stat().st_mtime < REFRESH_DAYS * 86400:
            return json.loads(cache.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    from job_scraper.engine.http import UA

    req = urllib.request.Request(ESTABLISHED_URL, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as resp:
        out = parse_established(resp.read().decode("utf-8", "replace"))
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(out), encoding="utf-8")
    return out


def _host_key(c: dict[str, Any]) -> str:
    w = str(c.get("website") or "").lower()
    w = re.sub(r"^https?://(www\.)?", "", w).split("/")[0]
    return w or str(c.get("title") or "").lower()


def merge_lists(*lists: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out = []
    for lst in lists:
        for c in lst:
            k = _host_key(c)
            if k in seen:
                continue
            seen.add(k)
            out.append(c)
    return out


def _profile_tech(profile: Any) -> set[str]:
    words: set[str] = set()
    for s in list(getattr(profile, "skills", None) or []) + list(getattr(profile, "keywords", None) or []):
        w = re.sub(r"[^a-z0-9+#]", "", str(s).lower().replace(".js", "").replace("js", ""))
        if len(w) >= 2:
            words.add(w)
    return words


def overlap(company: dict[str, Any], tech: set[str]) -> int:
    """How many of the profile's skills the company lists (0 = no match)."""
    have = {re.sub(r"[^a-z0-9+#]", "", t.replace(".js", "").replace("js", "")) for t in company.get("technologies") or []}
    return len(have & tech)


def matches(company: dict[str, Any], tech: set[str]) -> bool:
    if "worldwide" not in str(company.get("region") or "").lower():
        return False
    return not tech or overlap(company, tech) > 0


def _list_label(c: dict[str, Any]) -> str:
    if c.get("list") == "established-remote":
        return "the established-remote list (github.com/yanirs/established-remote)"
    return f"the Remote In Tech directory ({DIRECTORY_URL})"


def to_record(c: dict[str, Any]) -> OpportunityRecord:
    website = str(c.get("website") or "").rstrip("/")
    apply_url = str(c.get("apply_url") or website or f"{DIRECTORY_URL}/{c.get('slug', '')}")
    techs = ", ".join(dict.fromkeys(c.get("technologies") or []))
    title = f"Hires remotely worldwide — {c.get('remote_policy') or 'remote'}"
    return OpportunityRecord(
        id=make_opportunity_id("company", c["title"], title, apply_url),
        company=str(c["title"])[:120],
        role_or_title=title,
        opportunity_type="company",
        source_url=apply_url,
        source_name="remote_companies",
        company_website=website,
        location="Remote — Worldwide",
        country="Worldwide",
        remote_type="remote",
        required_skills=techs[:300],
        description=(
            f"{c.get('blurb') or ''}\n\nRegion: worldwide. Remote policy: {c.get('remote_policy') or '?'}. "
            f"Size: {c.get('company_size') or '?'}. Technologies: {techs or '?'}.\n"
            f"Source: {_list_label(c)}."
        )[:4000],
        evidence=f"Listed as hiring remotely worldwide in {_list_label(c)}; how to apply: {apply_url}",
        discovered_date=now_discovered(),
        status="new",
    )


def run_remote_companies(store: ExcelStore | None = None, *, force: bool = False) -> dict[str, Any]:
    """Add worldwide-remote companies that use the profile's tech (weekly)."""
    from agent.profile.loader import get_active_profile
    from agent.profile.workspace import workspace_dir

    store = store or ExcelStore()
    tmp = workspace_dir() / "tmp"
    stamp = tmp / ".last_remote_companies"
    try:
        if not force and time.time() - stamp.stat().st_mtime < REFRESH_DAYS * 86400:
            return {"ok": True, "skipped": "not_due"}
    except OSError:
        pass
    scrape_start("remote_companies", note="Remote In Tech + established-remote lists — worldwide companies")
    try:
        lists = [load_directory(tmp / "remote_companies.json")]
        try:
            lists.append(load_established(tmp / "established_remote.json"))
        except Exception as exc:  # noqa: BLE001
            note(f"Remote companies: established-remote list failed: {exc}")
        companies = merge_lists(*lists)
        tech = _profile_tech(get_active_profile())
        picked = sorted(
            (c for c in companies if matches(c, tech)),
            key=lambda c: (-overlap(c, tech), str(c.get("title") or "").lower()),
        )
        records = [to_record(c) for c in picked]
        existing = store.load_all_opportunities()
        gated = apply_quality_gates(records, existing_rows=existing, enforce_path=False)
        kept = [r for r in gated.kept if r.opportunity_type == "company"][:MAX_NEW_PER_RUN]
        result = store.upsert_opportunities(kept, history_summary="remote companies (Remote In Tech, worldwide)")
        scrape_done("remote_companies", hits=len(kept), samples=kept)
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(str(int(time.time())), encoding="utf-8")
        note(f"Remote companies: {len(picked)} worldwide matches, {len(kept)} new → Companies sheet")
        return {"ok": True, "directory": len(companies), "matched": len(picked), "kept": len(kept), **result}
    except Exception as exc:  # noqa: BLE001
        scrape_done("remote_companies", error=str(exc))
        return {"ok": False, "error": str(exc)}
