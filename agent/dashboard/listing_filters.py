"""Extra table filters: source, work mode, type, country, visa, path, grade, eligibility, contact, role, technology."""

from __future__ import annotations

import re
from typing import Any, Callable
from urllib.parse import urlparse

# (label, words to look for in the source name or link), first match wins
_SOURCE_GROUPS: list[tuple[str, tuple[str, ...]]] = [
    ("LinkedIn posts", ("linkedin_posts",)),
    ("LinkedIn", ("linkedin",)),
    ("Telegram", ("telegram", "t.me")),
    ("Mastodon", ("mastodon", "hachyderm", "fosstodon")),
    ("Bluesky", ("bluesky", "bsky")),
    ("Hiring posts", ("hiring_posts",)),
    ("Indeed", ("indeed",)),
    ("Glassdoor", ("glassdoor",)),
    ("JobSpy", ("jobspy",)),
    ("Google search", ("google_dork", "dork", "ai_listings")),
    ("Freehire", ("freehire",)),
    ("Reddit", ("reddit",)),
    ("Hacker News", ("hackernews", "ycombinator", "hn_")),
    ("Freelancer.com", ("freelancer",)),
    ("RemoteOK", ("remoteok",)),
    ("Remotive", ("remotive",)),
    ("We Work Remotely", ("weworkremotely",)),
    ("Arbeitnow", ("arbeitnow",)),
    ("Greenhouse", ("greenhouse",)),
    ("Lever", ("lever",)),
    ("Ashby", ("ashby",)),
    ("Workable", ("workable",)),
    ("Y Combinator", ("ycombinator", "yc_")),
    ("Craigslist", ("craigslist",)),
    ("Web posts", ("web_posts",)),
]


def source_group(rec: Any) -> str:
    name = str(getattr(rec, "source_name", "") or "").casefold()
    url = str(getattr(rec, "source_url", "") or "").casefold()
    evidence = str(getattr(rec, "evidence", "") or "").casefold()
    host = urlparse(url).hostname or ""
    # A hiring post found on LinkedIn shows up as "LinkedIn posts"
    if "hiring_posts" in name or "linkedin_posts" in evidence:
        if "linkedin." in host:
            return "LinkedIn posts"
        for label, keys in _SOURCE_GROUPS[:6]:
            if any(k in host or k in evidence for k in keys):
                return label
        return "Hiring posts"
    hay = f"{name} {host}"
    for label, keys in _SOURCE_GROUPS:
        if any(k in hay for k in keys):
            return label
    return (getattr(rec, "source_name", "") or host or "Other").strip() or "Other"


def work_mode(rec: Any) -> str:
    w = str(getattr(rec, "remote_type", "") or "").strip().lower()
    return w if w in ("remote", "hybrid", "onsite") else "unknown"


_NOT_REMOTE_WORDS = re.compile(r"\bhybrid\b|\bon[\s-]?site\b|\bin[\s-]office\b|\boffice[\s-]based\b", re.I)


def is_fully_remote(rec: Any) -> bool:
    """Remote with no hybrid/onsite hint in title or location.

    Remote mode counts; unknown mode counts only for Path A (verified remote-international).
    """
    text = f"{getattr(rec, 'role_or_title', '') or ''} {getattr(rec, 'location', '') or ''}"
    if _NOT_REMOTE_WORDS.search(text):
        return False
    mode = work_mode(rec)
    if mode == "remote":
        return True
    return mode == "unknown" and str(getattr(rec, "path", "") or "").strip().upper() == "A"


def contact_kinds(rec: Any) -> set[str]:
    kinds: set[str] = set()
    if str(getattr(rec, "contact_email", "") or "").strip():
        kinds.add("Has email")
    if str(getattr(rec, "contact_phone", "") or "").strip():
        kinds.add("Has phone")
    if str(getattr(rec, "contact_whatsapp", "") or "").strip():
        kinds.add("Has WhatsApp")
    if str(getattr(rec, "linkedin_url", "") or "").strip():
        kinds.add("Has LinkedIn")
    if not kinds:
        kinds.add("No contact")
    return kinds


# Role family from the job title: (label, pattern), every match counts.
_ROLE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (label, re.compile(pat, re.I))
    for label, pat in [
        ("Frontend", r"\bfront[\s-]?end\b|\bui (?:engineer|developer)\b"),
        ("Full Stack", r"\bfull[\s-]?stack\b|\bmern\b|\bmean stack\b"),
        ("Backend", r"\bback[\s-]?end\b|\bapi (?:engineer|developer)\b|\bserver[\s-]side\b"),
        ("Mobile", r"\bmobile\b|\bios\b|\bandroid\b|\breact native\b|\bflutter\b"),
        ("DevOps / Cloud", r"\bdevops\b|\bsre\b|\bsite reliability\b|\bplatform engineer|\bcloud (?:engineer|architect)|\binfrastructure\b"),
        ("Data / AI / ML", r"\bdata (?:engineer|scientist|analyst)|\bmachine learning\b|\bml engineer|\bai (?:engineer|developer)|\bllm\b|\bnlp\b"),
        ("QA / Test", r"\bqa\b|\bquality assurance\b|\btest(?:ing)? (?:engineer|automation)|\bsdet\b|\btester\b"),
        ("Web / CMS", r"\bweb (?:developer|engineer)\b|\bwordpress\b|\bshopify\b|\bwebflow\b"),
        ("Security", r"\bsecurity\b|\bcyber\b|\bpenetration\b|\bsoc analyst\b"),
        ("Embedded / Systems", r"\bembedded\b|\bfirmware\b|\bsystems engineer\b"),
        ("Product / Design", r"\bproduct (?:manager|owner|designer)\b|\bux\b|\bui/ux\b|\bdesigner\b"),
        ("Lead / Architect", r"\btech(?:nical)? lead\b|\blead (?:engineer|developer)\b|\barchitect|\bcto\b|\bengineering manager\b|\b(?:head|director|vp) of engineering\b"),
    ]
]
# Title names a frontend framework but no role word ("Desenvolvedor React") → Frontend
_FRONTEND_TECH = re.compile(r"\b(?:react|vue|angular|next\.?js|svelte)\b(?![\s-]*native)", re.I)
_GENERIC_ROLE = re.compile(r"\b(software|developer|engineer|programmer|coder|desenvolvedor|desarrollador|entwickler|ontwikkelaar|développeur)\b", re.I)

# Technologies: (label, pattern, strict). Strict = ambiguous English words, only
# matched in title + required skills (not free-text description).
_TECH_PATTERNS: list[tuple[str, re.Pattern[str], bool]] = [
    (label, re.compile(pat, re.I), strict)
    for label, pat, strict in [
        ("React", r"\breact(?:\.?js)?\b(?![\s-]*native)", False),
        ("Next.js", r"\bnext\.?js\b", False),
        ("Vue", r"\bvue(?:\.?js)?\b", False),
        ("Nuxt", r"\bnuxt(?:\.?js)?\b", False),
        ("Angular", r"\bangular(?:js)?\b", False),
        ("Svelte", r"\bsvelte(?:kit)?\b", False),
        ("TypeScript", r"\btypescript\b|\bts\b(?=\s*[,/)])", False),
        ("JavaScript", r"\bjavascript\b|\bes6\b", False),
        ("Node.js", r"\bnode(?:\.?js)?\b", False),
        ("Express", r"\bexpress(?:\.?js)?\b", True),
        ("NestJS", r"\bnest\.?js\b", False),
        ("React Native", r"\breact[\s-]*native\b", False),
        ("Flutter", r"\bflutter\b|\bdart\b", False),
        ("Swift / iOS", r"\bswift(?:ui)?\b|\bios\b", True),
        ("Kotlin / Android", r"\bkotlin\b|\bandroid\b", False),
        ("Python", r"\bpython\b", False),
        ("Django", r"\bdjango\b", False),
        ("FastAPI", r"\bfastapi\b", False),
        ("Flask", r"\bflask\b", True),
        ("Java", r"\bjava\b(?!\s*script)", False),
        ("Spring", r"\bspring(?:\s*boot)?\b", True),
        ("Go", r"\bgolang\b|\bgo (?:developer|engineer)\b|\bgo\b(?=\s*[,/)])", True),
        ("Rust", r"\brust\b", True),
        ("C# / .NET", r"c#|\.net\b|\basp\.net\b|\bdotnet\b", False),
        ("C / C++", r"\bc\+\+|\bc/c\+\+\b", False),
        ("PHP", r"\bphp\b", False),
        ("Laravel", r"\blaravel\b", False),
        ("Ruby / Rails", r"\bruby\b|\brails\b", False),
        ("GraphQL", r"\bgraphql\b", False),
        ("PostgreSQL", r"\bpostgres(?:ql)?\b", False),
        ("MySQL", r"\bmysql\b", False),
        ("MongoDB", r"\bmongo(?:db)?\b", False),
        ("Redis", r"\bredis\b", False),
        ("Supabase", r"\bsupabase\b", False),
        ("Firebase", r"\bfirebase\b", False),
        ("AWS", r"\baws\b|\bamazon web services\b", False),
        ("Azure", r"\bazure\b", False),
        ("GCP", r"\bgcp\b|\bgoogle cloud\b", False),
        ("Docker", r"\bdocker\b", False),
        ("Kubernetes", r"\bkubernetes\b|\bk8s\b", False),
        ("Terraform", r"\bterraform\b", False),
        ("Tailwind", r"\btailwind\b", False),
        ("Redux", r"\bredux\b", False),
        ("Shopify", r"\bshopify\b|\bliquid\b", False),
        ("WordPress", r"\bwordpress\b", False),
        ("Stripe", r"\bstripe\b", False),
        ("AI / LLM", r"\bopenai\b|\bllms?\b|\bgpt\b|\blangchain\b|\bgenerative ai\b|\bgen ?ai\b|\brag\b", False),
        ("Web3 / Blockchain", r"\bweb3\b|\bblockchain\b|\bsolidity\b", False),
    ]
]


def role_families(rec: Any) -> set[str]:
    title = str(getattr(rec, "role_or_title", "") or "")
    found = {label for label, pat in _ROLE_PATTERNS if pat.search(title)}
    if not found and _FRONTEND_TECH.search(title):
        found.add("Frontend")
    if not found:
        found.add("Software (general)" if _GENERIC_ROLE.search(title) else "Other")
    return found


def technologies(rec: Any) -> set[str]:
    strict_text = f"{getattr(rec, 'role_or_title', '') or ''} {getattr(rec, 'required_skills', '') or ''}"
    loose_text = f"{strict_text} {str(getattr(rec, 'description', '') or '')[:4000]}"
    found = {
        label
        for label, pat, strict in _TECH_PATTERNS
        if pat.search(strict_text if strict else loose_text)
    }
    return found or {"Not detected"}


def eligibility(rec: Any) -> str:
    """Why the row is allowed: remote, visa/relocation, or the user's own country."""
    path = str(getattr(rec, "path", "") or "").strip().upper()
    mode = work_mode(rec)
    if path == "PK":
        return "Pakistan (any mode)"
    if path == "HOME":
        return "My country (any mode)"
    visa = str(getattr(rec, "visa_sponsorship", "") or "").strip().lower() in ("yes", "true", "1")
    reloc = str(getattr(rec, "relocation_support", "") or "").strip().lower() in ("yes", "true", "1")
    if path == "B" or (mode in ("onsite", "hybrid") and (visa or reloc)):
        return "Visa / relocation"
    if mode == "remote" or (mode == "unknown" and path in ("A", "C")):
        return "Remote + visa" if visa else "Remote"
    if visa or reloc:
        return "Visa / relocation"
    return "Not eligible"


def _val(rec: Any, attr: str, default: str = "unknown") -> str:
    v = str(getattr(rec, attr, "") or "").strip()
    return v or default


FILTERS: list[tuple[str, str, Callable[[Any], Any]]] = [
    ("source", "Source", source_group),
    ("mode", "Remote / onsite", work_mode),
    ("type", "Type", lambda r: _val(r, "opportunity_type", "job").lower()),
    ("country", "Country", lambda r: _val(r, "country")),
    ("eligible", "Eligibility", eligibility),
    ("visa", "Visa", lambda r: _val(r, "visa_sponsorship").lower()),
    ("path", "Path", lambda r: _val(r, "path", "—")),
    ("grade", "Grade", lambda r: _val(r, "grade", "—")),
    ("contact", "Contact", contact_kinds),
    ("role", "Role", role_families),
    ("tech", "Technology", technologies),
]

# Filters whose value is a set: a row matches if it has any picked value.
_MULTI_KEYS = {"contact", "role", "tech"}


def apply_filters(rows: list[Any], picks: dict[str, list[str]]) -> list[Any]:
    """Keep rows matching every non-empty pick (any of the picked values per filter)."""
    out = rows
    for key, _label, fn in FILTERS:
        chosen = set(picks.get(key) or [])
        if not chosen:
            continue
        if key in _MULTI_KEYS:
            out = [r for r in out if fn(r) & chosen]
        else:
            out = [r for r in out if fn(r) in chosen]
    return out


def options(rows: list[Any]) -> dict[str, list[str]]:
    opts: dict[str, list[str]] = {}
    for key, _label, fn in FILTERS:
        counts: dict[str, int] = {}
        for r in rows:
            vals = fn(r)
            for v in (vals if isinstance(vals, set) else {vals}):
                counts[v] = counts.get(v, 0) + 1
        opts[key] = sorted(counts, key=lambda v: (-counts[v], v))
    return opts


def render_listing_filters(rows: list[Any], *, key_prefix: str) -> tuple[list[Any], str]:
    """Multi-select filters (empty = everything). Returns (rows, caption)."""
    import streamlit as st

    only_remote = st.toggle(
        "Fully remote only",
        key=f"{key_prefix}_f_fully_remote",
        help="Hide hybrid and onsite listings (also ones whose title or location says hybrid/onsite).",
    )
    if only_remote:
        rows = [r for r in rows if is_fully_remote(r)]
    opts = options(rows)
    picks: dict[str, list[str]] = {}
    with st.expander("More filters: source, remote/onsite, type, country, eligibility, visa, contact, role, technology", expanded=True):
        cols = st.columns(4)
        for i, (key, label, _fn) in enumerate(FILTERS):
            with cols[i % 4]:
                picks[key] = st.multiselect(label, opts.get(key) or [], key=f"{key_prefix}_f_{key}", placeholder="All")
        def _clear() -> None:
            for key, _l, _f in FILTERS:
                st.session_state[f"{key_prefix}_f_{key}"] = []
            st.session_state[f"{key_prefix}_f_fully_remote"] = False

        st.button("Clear filters", key=f"{key_prefix}_f_clear", on_click=_clear)
    out = apply_filters(rows, picks)
    active = [f"{lab}: {', '.join(picks[k])}" for k, lab, _f in FILTERS if picks.get(k)]
    if only_remote:
        active.insert(0, "Fully remote only")
    return out, (" · ".join(active) if active else "no extra filters")
