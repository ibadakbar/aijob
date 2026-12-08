"""Optional AI assist for listing discovery (queries + snippet structuring).

Rules:
  * Never invent job URLs — only use links returned by real search.
  * Requires OPENAI_API_KEY, ANTHROPIC_API_KEY, or GEMINI_API_KEY / GOOGLE_API_KEY; otherwise no-op.
  * Scrapers remain the primary finder; AI improves queries and filters noise.
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any

import httpx

log = logging.getLogger("opportunity_agent")

_URL_RE = re.compile(r"https?://[^\s\"'<>]+", re.I)


def _gemini_key() -> str:
    return (
        (os.environ.get("GEMINI_API_KEY") or "").strip()
        or (os.environ.get("GOOGLE_AI_API_KEY") or "").strip()
        or (os.environ.get("GOOGLE_API_KEY") or "").strip()
    )


def ai_enabled() -> bool:
    _load_dotenv()
    return bool(
        (os.environ.get("OPENAI_API_KEY") or "").strip()
        or (os.environ.get("ANTHROPIC_API_KEY") or "").strip()
        or _gemini_key()
    )


def ai_provider_label() -> str:
    """Human label for Logs (Gemini / OpenAI / Anthropic)."""
    _load_dotenv()
    if _gemini_key():
        model = os.environ.get("GEMINI_MODEL") or "gemini-flash-latest"
        return f"Gemini ({model})"
    if (os.environ.get("OPENAI_API_KEY") or "").strip():
        return f"OpenAI ({os.environ.get('OPENAI_MODEL') or 'gpt-4o-mini'})"
    if (os.environ.get("ANTHROPIC_API_KEY") or "").strip():
        return f"Anthropic ({os.environ.get('ANTHROPIC_MODEL') or 'claude'})"
    return "none"


def _act(msg: str) -> None:
    """Write to agent_activity.log (Dashboard → Logs). Avoid double INFO lines."""
    try:
        from agent.activity_log import note

        note(msg)
    except Exception:  # noqa: BLE001
        log.info(msg)


def _load_dotenv() -> None:
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
    path = os.path.join(root, ".env")
    if not os.path.isfile(path):
        return
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                k, v = k.strip(), v.strip().strip('"').strip("'")
                if k and k not in os.environ:
                    os.environ[k] = v
    except OSError:
        pass


def _profile_blob(profile: Any) -> str:
    if profile is None:
        return ""
    titles = ", ".join(str(t) for t in (getattr(profile, "target_titles", None) or [])[:8])
    skills = ", ".join(str(s) for s in (getattr(profile, "skills", None) or [])[:12])
    markets = ", ".join(str(m) for m in (getattr(profile, "markets", None) or [])[:8])
    return (
        f"Looking-for: {getattr(profile, 'looking_for', '') or ''}\n"
        f"Titles: {titles}\n"
        f"Skills: {skills}\n"
        f"Markets: {markets}\n"
        f"Headline: {getattr(profile, 'headline', '') or ''}\n"
        f"Industry: {getattr(profile, 'industry', '') or ''}\n"
    )


def _chat_gemini(messages: list[dict[str, str]], *, max_tokens: int = 900) -> str:
    """Google AI Studio / Gemini generateContent."""
    key = _gemini_key()
    if not key:
        raise RuntimeError("No GEMINI_API_KEY / GOOGLE_API_KEY")
    # Lite model first: gemini-flash-latest kept returning 503 / 90 s timeouts.
    preferred = os.environ.get("GEMINI_MODEL") or "gemini-3.1-flash-lite"
    models = [
        preferred,
        "gemini-3.1-flash-lite",
        "gemini-flash-lite-latest",
        "gemini-flash-latest",
    ]
    seen: set[str] = set()
    model_list = []
    for m in models:
        if m and m not in seen:
            seen.add(m)
            model_list.append(m)
            if len(model_list) >= 3:
                break

    system = ""
    parts_in: list[str] = []
    for m in messages:
        role = m.get("role") or "user"
        content = m.get("content") or ""
        if role == "system":
            system = content
        else:
            parts_in.append(f"{role.upper()}: {content}")
    user_text = "\n\n".join(parts_in).strip()
    if system:
        user_text = f"{system}\n\n{user_text}"
    payload = {
        "contents": [{"parts": [{"text": user_text}]}],
        "generationConfig": {
            "temperature": 0.2,
            "maxOutputTokens": max_tokens,
        },
    }
    # Separate connect/read so one slow model does not burn the whole assist.
    timeout = httpx.Timeout(connect=15.0, read=25.0, write=30.0, pool=15.0)
    last_err = ""
    with httpx.Client(timeout=timeout) as client:
        for model in model_list:
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{model}:generateContent"
            )
            try:
                r = client.post(url, params={"key": key}, json=payload)
            except httpx.TimeoutException as exc:
                last_err = f"{model}:timeout:{exc}"
                _act(f"AI · Gemini model {model} timed out — trying next…")
                continue
            if r.status_code >= 400:
                last_err = f"{model}:{r.status_code}:{r.text[:160]}"
                _act(f"AI · Gemini model {model} → HTTP {r.status_code} — trying next…")
                continue
            data = r.json()
            cands = data.get("candidates") or []
            if not cands:
                last_err = f"{model}:empty"
                continue
            parts = (((cands[0] or {}).get("content") or {}).get("parts")) or []
            text = "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict))
            if text.strip():
                _act(f"AI ✔ Gemini reply via {model} ({len(text)} chars)")
                return text
            last_err = f"{model}:blank"
    raise RuntimeError(f"Gemini failed all models — {last_err}")


def _chat(messages: list[dict[str, str]], *, max_tokens: int = 900) -> str:
    """Call Gemini, OpenAI, or Anthropic; return assistant text."""
    _load_dotenv()
    # Prefer Gemini when present (user's Google AI Studio key)
    if _gemini_key():
        return _chat_gemini(messages, max_tokens=max_tokens)
    oai = (os.environ.get("OPENAI_API_KEY") or "").strip()
    ant = (os.environ.get("ANTHROPIC_API_KEY") or "").strip()
    if oai:
        model = os.environ.get("OPENAI_MODEL") or "gpt-4o-mini"
        base = (os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
        payload = {
            "model": model,
            "messages": messages,
            "temperature": 0.2,
            "max_tokens": max_tokens,
        }
        with httpx.Client(timeout=60.0) as client:
            r = client.post(
                f"{base}/chat/completions",
                headers={"Authorization": f"Bearer {oai}", "Content-Type": "application/json"},
                json=payload,
            )
            r.raise_for_status()
            data = r.json()
        return str(data["choices"][0]["message"]["content"] or "")
    if ant:
        model = os.environ.get("ANTHROPIC_MODEL") or "claude-3-5-haiku-latest"
        system = ""
        user_msgs = []
        for m in messages:
            if m.get("role") == "system":
                system = m.get("content") or ""
            else:
                user_msgs.append(m)
        payload = {
            "model": model,
            "max_tokens": max_tokens,
            "system": system or "You help find real job listings. Never invent URLs.",
            "messages": user_msgs or [{"role": "user", "content": "ping"}],
        }
        with httpx.Client(timeout=60.0) as client:
            r = client.post(
                "https://api.anthropic.com/v1/messages",
                headers={
                    "x-api-key": ant,
                    "anthropic-version": "2023-06-01",
                    "Content-Type": "application/json",
                },
                json=payload,
            )
            r.raise_for_status()
            data = r.json()
        parts = data.get("content") or []
        return "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict))
    raise RuntimeError("No GEMINI_API_KEY / OPENAI_API_KEY / ANTHROPIC_API_KEY")


def _parse_json_list(text: str) -> list[Any]:
    text = (text or "").strip()
    if not text:
        return []
    # Strip fences
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    try:
        data = json.loads(text)
        return data if isinstance(data, list) else []
    except json.JSONDecodeError:
        m = re.search(r"\[[\s\S]*\]", text)
        if not m:
            return []
        try:
            data = json.loads(m.group(0))
            return data if isinstance(data, list) else []
        except json.JSONDecodeError:
            return []


def suggest_search_queries(profile: Any, *, n: int = 6) -> list[str]:
    """AI suggests Google-dork / board search strings from the profile."""
    if not ai_enabled():
        return []
    blob = _profile_blob(profile)
    if not blob.strip():
        return []
    prompt = (
        "Output ONLY a JSON array of "
        f"{n} SHORT job search queries (max 6 words each, no site: operators, "
        "no quotes) for this person, built from their own job titles and skills. "
        "Example shape: \"<job title> visa sponsorship\". "
        "No commentary.\n\n"
        f"{blob[:600]}"
    )
    try:
        _act(f"AI ▶ {ai_provider_label()} inventing search / Google-dork queries…")
        raw = _chat(
            [
                {
                    "role": "system",
                    "content": "Return JSON array of search query strings only. Never invent job postings.",
                },
                {"role": "user", "content": prompt},
            ],
            max_tokens=500,
        )
        out = []
        for item in _parse_json_list(raw):
            s = str(item).strip()
            if s and s not in out:
                out.append(s[:240])
        out = [q for q in out if len(q.split()) <= 8][:n]
        if out:
            _act(f"AI ✔ {ai_provider_label()} → {len(out)} queries")
            for i, q in enumerate(out, 1):
                _act(f"   AI query {i}: {q[:160]}")
        else:
            _act(f"AI · {ai_provider_label()} returned no queries (will use Looking-for fallback)")
        return out
    except Exception as exc:  # noqa: BLE001
        _act(f"AI ✖ query invent failed ({ai_provider_label()}): {str(exc)[:180]}")
        log.warning("ai suggest_search_queries failed: %s", exc)
        return []


def _ddgs_search(query: str, *, num: int = 8) -> list[dict[str, str]]:
    try:
        from ddgs import DDGS
    except ImportError:
        return []
    backends = [
        b.strip()
        for b in (os.environ.get("DDGS_BACKEND") or "bing,duckduckgo,yahoo").split(",")
        if b.strip()
    ]
    for backend in backends:
        try:
            rows = list(DDGS().text(query, max_results=num, backend=backend, timelimit="m"))
            out = []
            for r in rows or []:
                url = str(r.get("href") or r.get("link") or "").strip()
                title = str(r.get("title") or "").strip()
                body = str(r.get("body") or r.get("snippet") or "").strip()
                if url.startswith("http") and title:
                    out.append({"title": title, "url": url, "snippet": body})
            if out:
                return out
        except Exception as exc:  # noqa: BLE001
            log.debug("ddgs %s failed: %s", backend, exc)
    return []


def structure_hits_with_ai(
    raw_hits: list[dict[str, str]],
    *,
    profile: Any = None,
) -> list[dict[str, Any]]:
    """Ask AI to pick real job listings from search hits (URLs must already exist)."""
    if not raw_hits or not ai_enabled():
        return []
    allowed = {h["url"] for h in raw_hits if h.get("url")}
    # Keep payload small — long prompts were timing out on Gemini.
    compact = [
        {
            "title": (h.get("title") or "")[:100],
            "url": h.get("url"),
            "snippet": (h.get("snippet") or "")[:120],
        }
        for h in raw_hits[:15]
    ]
    prompt = (
        "Return JSON array of real open job roles only. "
        'Each: {"title","company","url","location","remote"}. '
        "Copy url EXACTLY from input. Drop job-description pages, ads, blogs.\n"
        f"Seeker looking-for: {(getattr(profile, 'looking_for', '') or '')[:160]}\n"
        f"Hits:\n{json.dumps(compact, ensure_ascii=False)}"
    )
    try:
        _act(
            f"AI ▶ {ai_provider_label()} filtering {len(raw_hits)} search hits "
            "(real URLs only)…"
        )
        raw = _chat(
            [
                {
                    "role": "system",
                    "content": "Return JSON array only. Never invent or rewrite URLs.",
                },
                {"role": "user", "content": prompt},
            ],
            max_tokens=700,
        )
    except Exception as exc:  # noqa: BLE001
        _act(f"AI ✖ structure failed ({ai_provider_label()}): {str(exc)[:180]}")
        log.warning("ai structure_hits failed: %s", exc)
        return []

    jobs: list[dict[str, Any]] = []
    for item in _parse_json_list(raw):
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        # Strict: URL must appear in search results
        if url not in allowed:
            # Allow if AI trimmed trailing slash / tracking
            match = next((u for u in allowed if u.rstrip("/") == url.rstrip("/")), None)
            if not match:
                continue
            url = match
        title = str(item.get("title") or "").strip() or "Unknown role"
        company = str(item.get("company") or "Unknown").strip() or "Unknown"
        jobs.append(
            {
                "title": title[:180],
                "company": company[:120],
                "url": url,
                "location": str(item.get("location") or "")[:120],
                "description": "",
                "source": "ai_listings",
                "portal": "ai_assist",
                "approach": "ai_listings",
                "workplace": "remote"
                if str(item.get("remote") or "").lower() in ("true", "1", "yes", "remote")
                else "unknown",
            }
        )
    _act(f"AI ✔ {ai_provider_label()} kept {len(jobs)} listings from search hits")
    for i, j in enumerate(jobs[:5], 1):
        _act(f"   AI hit {i}: {j.get('title')} @ {j.get('company')} | {str(j.get('url'))[:70]}")
    return jobs


# Search templates; {role} is filled from the user's own titles / Looking-for.
_GENERAL_TEMPLATES = [
    "site:boards.greenhouse.io {role} visa sponsorship",
    "site:jobs.lever.co {role} relocation",
    "site:jobs.ashbyhq.com {role} remote",
    "site:linkedin.com/jobs {role} visa sponsorship",
    "site:linkedin.com/jobs/view {role} remote worldwide",
    "site:apply.workable.com {role} visa sponsorship",
    "site:jobs.smartrecruiters.com {role} relocation",
    "site:remoteok.com {role}",
    "site:weworkremotely.com {role}",
    "site:remotive.com {role}",
    "site:relocate.me {role}",
    '"visa sponsorship" "{role}" hiring',
    '"relocation assistance" "{role}" job',
    '"work from anywhere" "{role}" job',
    '"we hire globally" "{role}"',
    '"employer of record" remote "{role}"',
]
# Developer job boards: only for software profiles
_SOFTWARE_TEMPLATES = [
    "site:wellfound.com/jobs {role} remote visa",
    'site:news.ycombinator.com "who is hiring" {role} visa',
    "site:dice.com {role} visa sponsorship",
    "site:builtin.com {role} visa sponsorship",
    "site:germantechjobs.com {role} relocation",
    "site:landing.jobs {role} relocation",
    "site:eu-startups.com OR site:berlinstartupjobs.com {role} visa",
]


def profile_queries(profile: Any) -> list[str]:
    """Every template x role for this profile (empty when the profile has no roles)."""
    from agent.profile.terms import role_terms

    roles = role_terms(profile, n=3)
    if not roles:
        return []
    templates = list(_GENERAL_TEMPLATES)
    try:
        from agent.profile.match import profile_is_software

        if profile_is_software(profile):
            templates += _SOFTWARE_TEMPLATES
    except Exception:  # noqa: BLE001
        pass
    # Interleave roles so a short slice still covers each role
    return [t.format(role=r) for t in templates for r in roles]


def _fixed_queries(n: int, profile: Any = None) -> list[str]:
    """Rotate through this profile's query list so each run uses fresh ones."""
    import time

    pool = profile_queries(profile)
    if not pool:
        return []
    n = max(1, int(n))
    start = (int(time.time() // 1800) * n) % len(pool)
    return [pool[(start + i) % len(pool)] for i in range(min(n, len(pool)))]


def run_ai_listing_assist(
    profile: Any = None,
    *,
    limit: int = 25,
    max_queries: int = 5,
) -> dict[str, Any]:
    """Full assist: AI queries → web search → AI structure (real URLs only)."""
    _load_dotenv()
    if not ai_enabled():
        _act(
            "AI · skipped — set GEMINI_API_KEY (or OPENAI_API_KEY / ANTHROPIC_API_KEY) in .env"
        )
        return {
            "ok": False,
            "skipped": True,
            "reason": "no_api_key",
            "hits": [],
            "message": "Set GEMINI_API_KEY or OPENAI_API_KEY or ANTHROPIC_API_KEY in .env",
            "provider": "none",
        }

    provider = ai_provider_label()
    try:
        from agent.activity_log import scrape_done, scrape_start

        scrape_start("ai_listings", query=provider, note="Gemini/AI listing assist")
    except Exception:  # noqa: BLE001
        scrape_start = None  # type: ignore[assignment]
        scrape_done = None  # type: ignore[assignment]

    _act(f"AI ▶ starting listing assist via {provider}")

    if profile is None:
        try:
            from agent.profile.loader import get_active_profile

            profile = get_active_profile(refresh=True)
        except Exception:  # noqa: BLE001
            profile = None

    # Fixed free queries first (rotating); Gemini only adds a couple extra.
    queries = _fixed_queries(max_queries, profile)
    try:
        extra = suggest_search_queries(profile, n=2)
    except Exception:  # noqa: BLE001
        extra = []
    for q in extra:
        if q not in queries:
            queries.append(q)
    if not queries:
        # Fallback heuristic dorks without AI
        looking = str(getattr(profile, "looking_for", "") or "").strip()
        if looking:
            queries = [
                f'site:linkedin.com/jobs {looking} remote',
                f'site:indeed.com {looking} remote',
            ]
            _act(f"AI · using Looking-for fallback dorks ({len(queries)})")

    raw: list[dict[str, str]] = []
    seen: set[str] = set()
    for q in queries:
        _act(f"AI ▶ web search: {q[:140]}")
        found = _ddgs_search(q, num=8)
        _act(f"AI ✔ web search → {len(found)} raw hits")
        for hit in found:
            u = hit["url"].rstrip("/").casefold()
            if u in seen:
                continue
            seen.add(u)
            raw.append(hit)

    _act(f"AI · total unique search hits: {len(raw)}")
    structured = structure_hits_with_ai(raw, profile=profile)
    # If AI structuring fails, keep job-ish raw hits
    if not structured:
        _act("AI · structure empty — keeping job-ish raw URLs")
        for h in raw:
            url = h["url"]
            if not any(
                x in url.casefold()
                for x in ("/job", "jobs", "career", "greenhouse", "ashby", "lever", "indeed", "linkedin")
            ):
                continue
            structured.append(
                {
                    "title": h["title"][:180],
                    "company": "Unknown",
                    "url": url,
                    "location": "",
                    "description": (h.get("snippet") or "")[:800],
                    "source": "ai_listings_raw",
                    "portal": "ai_assist",
                    "approach": "ai_listings",
                    "workplace": "unknown",
                }
            )

    hits = structured[:limit]
    _act(f"AI ✔ done via {provider} → {len(hits)} listings ready for Excel gate")
    if scrape_done:
        try:
            scrape_done("ai_listings", hits=len(hits), samples=hits)
        except Exception:  # noqa: BLE001
            pass
    return {
        "ok": True,
        "hits": hits,
        "count": len(hits),
        "queries": queries,
        "raw_search_hits": len(raw),
        "provider": provider,
    }
