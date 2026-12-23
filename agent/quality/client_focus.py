"""Client focus: strict filter, daily shortlist, review-only drafts and reply tracking.

The Clients sheet collects everything that might be a client. This module answers a
narrower question: which few are worth a message today? A lead passes only with a
buying signal, a matching offer, no sign of "unpaid", and a way to reach them. Leads
in the focus markets (engines.clients.focus in agent/config/default.yaml) come first.

Nothing here sends a message. Outcomes are stored as Status plus a dated tag in Notes,
so reply rates can be compared by offer, market and source.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlparse

from agent.models.opportunity import OpportunityRecord, norm_key, parse_datetime_flexible
from agent.quality.contact_ladder import is_plausible_phone
from leads.engine.sources._post_age import is_post_source, max_age_days

CONFIG = Path(__file__).resolve().parents[1] / "config" / "default.yaml"
PORTFOLIO = "https://ibadakbar.netlify.app"
SENDER = "Ibad Akbar"

# iso -> (name, website endings, words that place a lead there)
MARKETS: dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]] = {
    "PK": ("Pakistan", (".pk",), ("pakistan", "karachi", "lahore", "islamabad", "rawalpindi", "faisalabad")),
    "DE": (
        "Germany",
        (".de",),
        ("germany", "deutschland", "berlin", "munich", "münchen", "hamburg", "frankfurt", "cologne", "köln",
         "stuttgart", "düsseldorf"),
    ),
    "SA": ("Saudi Arabia", (".sa",), ("saudi arabia", "saudi", "ksa", "riyadh", "jeddah", "dammam", "khobar")),
    "AU": ("Australia", (".au",), ("australia", "sydney", "melbourne", "brisbane", "perth", "adelaide")),
    "NZ": ("New Zealand", (".nz",), ("new zealand", "auckland", "wellington", "christchurch")),
}
DEFAULT_FOCUS: dict[str, Any] = {
    "countries": ["PK", "DE", "SA", "AU", "NZ"],
    "offer": "shopify",
    "daily_count": 5,
    "max_outside": 1,
    "max_per_country": 2,
    "max_no_website": 2,
}

OUTCOMES = ("contacted", "replied", "call", "won", "lost", "skipped")
PIPELINE = frozenset({"contacted", "replied", "call", "won", "lost"})
_OPEN = frozenset({"", "new", "needs_review", "qualified", "drafted"})
_TYPES = frozenset({"client", "contract", "freelance", "agency", "founder"})
# Job ads, YC company listings and the removed Freelancer.com feed: not someone buying a project
_NOT_BUYERS = ("remoteok", "remotive", "freelancer_com", "ycombinator")
_NO_PAY = re.compile(
    r"(?i)\b(unpaid|equity[\s-]only|sweat equity|no budget|for free|volunteer|rev(?:enue)?[\s-]share only)\b"
)

OFFERS: dict[str, tuple[str, re.Pattern[str]]] = {
    "shopify": (
        "Shopify speed and custom features",
        re.compile(r"(?i)\b(shopify|e-?commerce|online (?:store|shop)|woocommerce)\b"),
    ),
    "mvp": (
        "First version (MVP) for founders",
        re.compile(r"(?i)\b(mvp|prototype|technical co-?founder|just raised|founding)\b"),
    ),
    "dashboard": (
        "React/Next.js product and dashboard work",
        re.compile(
            r"(?i)\b(dashboards?|saas|react(?:\.?js)?|next\.?js|typescript|node\.?js|full[\s-]?stack|"
            r"front[\s-]?end|web (?:app|development|developer))\b"
        ),
    ),
    "website": (
        "Simple business website",
        re.compile(r"(?i)\bno website\b"),
    ),
}

# A request titled with one of these, and none of our own stack, is for someone else
_OTHER_STACK = re.compile(
    r"(?i)(?<!\w)(java|kotlin|php|laravel|wordpress|python|django|ruby|rails|golang|rust|c\+\+|c#|\.net|"
    r"salesforce|sap|devops|data (?:engineer|scientist)|sales|marketing|recruiter)(?!\w)"
)

# Audit results that are not fair to quote: response time depends on our own connection,
# certificates renew themselves, and an HTTP error is usually bot blocking.
_UNFAIR_ISSUE = re.compile(r"(?i)server responds|ssl certificate expires|homepage returns http")
_JUNK_NAME = re.compile(
    r"(?i)\b(founders?|companies|startup|directory|district|activity|jobs?|hub|senior|specialists?|"
    r"recruiter|team|manager|support|sales|info|agency|studio|group|co)\b|\d"
)


def focus_config() -> dict[str, Any]:
    cfg = dict(DEFAULT_FOCUS)
    try:
        import yaml

        data = yaml.safe_load(CONFIG.read_text(encoding="utf-8")) or {}
        cfg.update(((data.get("engines") or {}).get("clients") or {}).get("focus") or {})
    except Exception:  # noqa: BLE001 - defaults still give a usable list
        pass
    cfg["countries"] = [str(c).upper() for c in cfg["countries"] if str(c).upper() in MARKETS]
    return cfg


def _host(url: str) -> str:
    return (urlparse(url or "").hostname or "").lower().removeprefix("www.")


def market_from_text(*parts: str) -> str:
    """Market code named in the text ('Sydney' -> AU); '' when none or several are named."""
    blob = " ".join(p or "" for p in parts).casefold()
    hits = {
        iso
        for iso, (_name, _tlds, words) in MARKETS.items()
        if any(re.search(rf"(?<!\w){re.escape(w)}(?!\w)", blob) for w in words)
    }
    return hits.pop() if len(hits) == 1 else ""


def market_from_host(host: str) -> str:
    return next((iso for iso, (_n, tlds, _w) in MARKETS.items() if host.endswith(tlds)), "")


def market_of(rec: OpportunityRecord) -> str:
    """Focus-market code for a lead: stated country, then web address, then its own title."""
    country = (rec.country or "").strip()
    for iso, (name, _tlds, _words) in MARKETS.items():
        if country.upper() == iso or country.casefold() == name.casefold():
            return iso
    if country and country.casefold() not in ("multiple", "worldwide", "unknown", "europe"):
        return ""  # placed somewhere else
    email_host = (rec.contact_email or "").rpartition("@")[2].lower()
    for host in (_host(rec.company_website), _host(rec.source_url), email_host):
        iso = market_from_host(host)
        if iso:
            return iso
    return market_from_text(rec.location, rec.role_or_title, rec.company)


def offer_of(rec: OpportunityRecord, preferred: str = "shopify") -> str:
    title = rec.role_or_title or ""
    if _OTHER_STACK.search(title) and not any(pat.search(title) for _label, pat in OFFERS.values()):
        return ""
    blob = " ".join([rec.role_or_title, rec.description, rec.required_skills, rec.evidence, rec.source_name])
    order = [preferred, *[o for o in OFFERS if o != preferred]]
    hit = next((o for o in order if o in OFFERS and OFFERS[o][1].search(blob)), "")
    # Agencies buy extra hands, not a first version of their own product
    return "dashboard" if hit == "mvp" and (rec.opportunity_type or "").lower() == "agency" else hit


def audit_issues(rec: OpportunityRecord) -> list[str]:
    """Homepage problems stored by the site audit that are fair to mention."""
    m = re.search(r"Quick audit: (.+?)\.(?:\s|$)", rec.evidence or "")
    if not m:
        return []
    return [p.strip() for p in m.group(1).split(";") if p.strip() and not _UNFAIR_ISSUE.search(p)]


def _age_days(value: str, today: date) -> int | None:
    dt = parse_datetime_flexible(value)
    return (today - dt.date()).days if dt else None


def buying_signal(rec: OpportunityRecord, *, today: date | None = None) -> tuple[str, str, int]:
    """(kind, plain reason, points); kind is '' when there is no reason to buy now."""
    today = today or date.today()
    source = (rec.source_name or "").casefold()
    if source.startswith(_NOT_BUYERS):
        return "", "job ad, not a client", 0
    posted = _age_days(rec.posted_date, today)
    age = posted if posted is not None else _age_days(rec.discovered_date, today)
    issues = audit_issues(rec)
    if issues:
        return "audit", "Store has fixable problems: " + "; ".join(issues[:2]), 30
    if source == "funding_news":
        if age is not None and age <= 45:
            return "raised", "Recently raised money", 20
        return "", "signal is too old", 0
    if source == "osm_no_website":
        social = "has a social media page" in (rec.description or "") or "social page" in (rec.evidence or "")
        reason = "Has a phone but no website on the map" + (", and sells through social media" if social else "")
        return "no_website", reason, 18 + (5 if social else 0)
    if (rec.opportunity_type or "").lower() == "agency":
        return "agency", "Agency that may pass on extra development work", 22
    if source in ("first_hires", "web_posts_signal"):
        if age is not None and age <= 30:
            return "growing", "Building its first team", 12
        return "", "signal is too old", 0
    if is_post_source(source) and (rec.intent_classification or "").upper() == "EXPLICIT_DEMAND":
        if posted is not None and posted <= max_age_days():
            return "asked", "Publicly asked for a developer" + (" today" if posted == 0 else f" {posted} day(s) ago"), 40
        return "", "post is older than %d days" % max_age_days(), 0
    if (rec.intent_classification or "").upper() == "EXPLICIT_DEMAND":
        if age is not None and age <= (30 if posted is not None else 14):
            return "asked", "Publicly asked for a developer", 40
        return "", "signal is too old", 0
    return "", "no clear reason to buy now", 0


def person_name(rec: OpportunityRecord) -> str:
    """A name safe to greet with. Scraped names are often wrong, so when there is an
    email address it must contain part of the name."""
    name = re.sub(r"\s+", " ", rec.contact_name or "").strip()
    words = name.split()
    if not 2 <= len(words) <= 3 or _JUNK_NAME.search(name) or not all(w[:1].isupper() for w in words):
        return ""
    if rec.contact_email:
        local = norm_key(rec.contact_email.split("@")[0])
        if not any(len(norm_key(w)) > 2 and norm_key(w) in local for w in words):
            return ""
    return name


def contact_route(rec: OpportunityRecord, signal: str = "") -> tuple[str, str, int]:
    """(channel, value, points) for the best published way to reach them."""
    if rec.contact_email and (rec.email_status or "") != "INFERRED":
        if person_name(rec):
            return "email", rec.contact_email, 18
        hiring_box = re.match(r"(?i)(careers?|jobs?|hr|recruit)", rec.contact_email)
        return "email", rec.contact_email, 8 if hiring_box else 13
    if "linkedin.com/in/" in (rec.linkedin_url or "").lower():
        return "linkedin", rec.linkedin_url, 12
    if is_plausible_phone(rec.contact_whatsapp):
        link = rec.contact_whatsapp
        if market_of(rec) == "PK":  # stores print 0300..., which wa.me only opens as 92300...
            link = re.sub(r"wa\.me/0(?=3\d{9}$)", "wa.me/92", link)
        return "whatsapp", link, 10
    if is_plausible_phone(rec.contact_phone):
        return "phone", rec.contact_phone, 8
    if signal == "asked" and rec.source_url:
        return "reply", rec.source_url, 9
    return "", "", 0


@dataclass
class Pick:
    record: OpportunityRecord
    market: str
    offer: str
    signal: str
    reason: str
    channel: str
    contact: str
    score: int
    caution: str = ""
    draft: dict[str, str] = field(default_factory=dict)

    @property
    def market_name(self) -> str:
        return MARKETS[self.market][0] if self.market else (self.record.country or "Location not stated")

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.record.id,
            "company": self.record.company,
            "market": self.market_name,
            "offer": self.offer,
            "why_now": self.reason,
            "channel": self.channel,
            "contact": self.contact,
            "score": self.score,
            "caution": self.caution,
            "link": self.record.source_url,
            "draft": self.draft,
        }


def evaluate(
    rec: OpportunityRecord, *, cfg: dict[str, Any] | None = None, today: date | None = None
) -> tuple[Pick | None, str]:
    """(Pick, '') when the lead passes, else (None, why it failed)."""
    cfg = cfg or focus_config()
    if (rec.opportunity_type or "").lower() not in _TYPES:
        return None, "not a client type"
    if (rec.status or "").strip().lower() not in _OPEN:
        return None, "already handled or closed"
    signal, reason, points = buying_signal(rec, today=today)
    if not signal:
        return None, reason
    offer = offer_of(rec, str(cfg["offer"]))
    if not offer:
        return None, "does not match an offer"
    if _NO_PAY.search(" ".join([rec.role_or_title, rec.description, rec.salary_or_budget])):
        return None, "unpaid or equity only"
    channel, contact, contact_points = contact_route(rec, signal)
    if not channel:
        return None, "no way to contact them"
    market = market_of(rec)
    if market not in cfg["countries"]:
        market = ""
    score = points + contact_points + (40 if market else 0) + (20 if offer == cfg["offer"] else 8)
    caution = ""
    if signal == "no_website":
        caution = "Map data can be out of date: check Google Maps that they're open and have no website before you contact them."
        if market in ("AU", "NZ"):
            score -= 10
            caution += (
                " Australia and New Zealand: marketing SMS, WhatsApp messages and emails need consent, so phone "
                "them instead."
            )
        elif market in ("PK", "SA"):
            caution += " Send one short message and don't chase if they don't answer."
    if market == "DE" and signal != "asked":
        score -= 15
        caution = (
            "Germany: advertising by email or direct message generally needs prior consent, even to "
            "businesses. Don't send this cold. Phone their business line about this one point, or get "
            "an introduction."
        )
    return Pick(rec, market, offer, signal, reason, channel, contact, score, caution), ""


def _company_keys(rec: OpportunityRecord) -> set[str]:
    return {k for k in (norm_key(rec.company), norm_key(_host(rec.company_website))) if k}


def daily_shortlist(
    rows: Iterable[OpportunityRecord], *, cfg: dict[str, Any] | None = None, today: date | None = None
) -> dict[str, Any]:
    """Best few leads for today, plus counts of why the others were left out.

    Returns fewer than ``daily_count`` rather than padding the list with weak leads."""
    cfg = cfg or focus_config()
    rows = [r for r in rows if (r.opportunity_type or "").lower() in _TYPES]
    handled: set[str] = set()
    for r in rows:
        if (r.status or "").lower() in PIPELINE | {"skipped"}:
            handled |= _company_keys(r)
    weak = weak_groups(rows)
    passed: list[Pick] = []
    rejected: Counter[str] = Counter()
    for r in rows:
        pick, why = evaluate(r, cfg=cfg, today=today)
        if pick is None:
            rejected[why] += 1
        elif _company_keys(r) & handled:
            rejected["company already contacted or skipped"] += 1
        else:
            if ("source", r.source_name) in weak or ("offer", pick.offer) in weak:
                pick.score -= 20
            passed.append(pick)
    passed.sort(key=lambda p: (-p.score, p.record.company.casefold()))

    count = int(cfg["daily_count"])
    chosen: list[Pick] = []
    seen: set[str] = set()
    per: Counter[str] = Counter()
    no_site = 0
    max_no_site = int(cfg.get("max_no_website", 2))
    # First pass spreads picks over the focus markets; the second fills what is left from them.
    for cap in (int(cfg["max_per_country"]), count):
        for p in passed:
            limit = cap if p.market else int(cfg["max_outside"])
            keys = _company_keys(p.record)
            if len(chosen) >= count or per[p.market] >= limit or keys & seen:
                continue
            if p.signal == "no_website":
                if no_site >= max_no_site:
                    continue
                no_site += 1
            chosen.append(p)
            seen |= keys
            per[p.market] += 1
    # Keep one slot for a local business with no website (cold, but the only source with
    # many leads in Pakistan and Saudi Arabia) when one passed but scored below the rest.
    if max_no_site and not no_site and len(chosen) >= count:
        spare = next((p for p in passed if p.signal == "no_website" and not _company_keys(p.record) & seen), None)
        if spare is not None:
            chosen[min(range(len(chosen)), key=lambda i: chosen[i].score)] = spare
    chosen.sort(key=lambda p: -p.score)
    for p in chosen:
        p.draft = build_draft(p)
    return {
        "picks": chosen,
        "passed": len(passed),
        "checked": len(rows),
        "rejected": dict(rejected.most_common()),
    }


# -- drafts ----------------------------------------------------------------------


def build_draft(pick: Pick) -> dict[str, str]:
    """Short message for the user to check, edit and send. Uses only stored facts."""
    r = pick.record
    name = person_name(r)
    if name:
        hello = f"Hi {name.split()[0]},"
    else:
        hello = "Hi," if pick.signal == "asked" else f"Hi {r.company} team,"
    shop = pick.offer == "shopify"
    if pick.signal == "audit":
        issues = audit_issues(r)
        subject = f"{r.company}: {issues[0]}"
        body = (
            f"I looked at your store's homepage and found this: {'; '.join(issues[:2])}. "
            "That can slow the page down for shoppers on phones.\n\n"
            "I'm a full-stack developer who works with Shopify, Liquid and React. I can fix this as a small "
            "fixed-price job and show you the before and after numbers.\n\n"
            "Should I send you a short list of what I'd change first?"
        )
    elif pick.signal == "no_website":
        city = (r.location or "").split(",")[-1].strip() or "your area"
        subject = f"A website for {r.company}"
        if shop:
            idea = (
                f"Many customers in {city} now order from their phone. A simple Shopify store would let them "
                "browse your products and order, with cash on delivery or card, and you can share the link on "
                "WhatsApp and social media."
            )
        else:
            idea = (
                "A simple website with your services, prices, location and a WhatsApp/call button helps people "
                "find you on Google and contact you straight away."
            )
        body = (
            f"I came across {r.company} on the map but couldn't find a website for you.\n\n{idea}\n\n"
            "I'm a web developer and I can build it for a fixed price. Would you like me "
            "to send a quick example of how it could look?"
        )
    elif pick.signal == "agency":
        work = "Shopify and React" if shop else "React and Next.js"
        subject = f"Extra {work} help for {r.company}"
        body = (
            f"Do you ever have more {work} work than your team can take on?\n\n"
            "I'm a full-stack developer and I can take overflow tasks under your brand, from small theme fixes "
            "to full features. You keep the client relationship.\n\n"
            "If that's useful, we could start with one small task so you can judge the quality."
        )
    elif pick.signal == "asked":
        skills = "Shopify, Liquid and React" if shop else "React, Next.js, TypeScript and Node.js"
        subject = "Your post about needing a developer"
        body = (
            f'I saw your post: "{r.role_or_title[:110].strip()}".\n\n'
            f"I'm a full-stack developer working with {skills}. If you're still looking, send me the main goal "
            "and your deadline, and I'll reply with a short plan and a price."
        )
    else:
        raised = pick.signal == "raised"
        opener = "Congratulations on the new funding." if raised else "I saw that you're building out your team."
        subject = f"Development help for {r.company}"
        body = (
            f"{opener}\n\n"
            "I'm a full-stack developer. I build SaaS products and dashboards with React, Next.js and "
            "TypeScript, and can help you ship features while you hire.\n\n"
            "Is there one feature that's stuck waiting for a developer?"
        )
    footer = f"\n\nMy work: {PORTFOLIO}\n\n{SENDER}"
    if pick.signal != "asked":
        footer += "\n\nIf this isn't relevant, tell me and I won't write again."
    return {"subject": subject[:110], "body": f"{hello}\n\n{body}{footer}"}


# -- outcomes --------------------------------------------------------------------

_TAG = re.compile(r"\[client:(\w+) (\d{4}-\d{2}-\d{2}) offer=(\w*) market=(\w*)\]")
_NEXT = {"contacted": "follow_up_in_5_days", "replied": "answer_reply", "call": "send_proposal"}


def mark_outcome(store: Any, rec: OpportunityRecord, outcome: str, *, today: date | None = None) -> bool:
    """Save what happened with a lead (Status + dated Notes tag)."""
    outcome = outcome.strip().lower()
    if outcome not in OUTCOMES:
        raise ValueError(f"outcome must be one of: {', '.join(OUTCOMES)}")
    day = (today or date.today()).isoformat()
    offer = offer_of(rec, str(focus_config()["offer"]))
    return store.update_opportunity_fields(
        rec.id,
        status=outcome,
        notes_append=f"[client:{outcome} {day} offer={offer} market={market_of(rec)}]",
        next_action=_NEXT.get(outcome, "done"),
    )


def outcome_report(rows: Iterable[OpportunityRecord]) -> dict[str, Any]:
    """Messages sent, replies, calls and wins by offer, market and source."""
    groups: dict[tuple[str, str], Counter[str]] = {}
    for r in rows:
        tags = _TAG.findall(r.notes or "")
        steps = {t[0] for t in tags} & PIPELINE
        if not steps:
            continue
        hit = {
            "sent": 1,
            "replied": int(bool(steps & {"replied", "call", "won"})),
            "call": int(bool(steps & {"call", "won"})),
            "won": int("won" in steps),
        }
        for key in (
            ("total", "all"),
            ("offer", tags[0][2] or "other"),
            ("market", tags[0][3] or "other"),
            ("source", r.source_name),
        ):
            groups.setdefault(key, Counter()).update(hit)
    ordered = sorted(groups.items(), key=lambda kv: (kv[0][0] != "total", kv[0][0], -kv[1]["sent"]))
    return {
        "sent": groups.get(("total", "all"), Counter())["sent"],
        "rows": [
            {
                "group": group,
                "name": name,
                **{k: c[k] for k in ("sent", "replied", "call", "won")},
                "reply_rate": f"{100 * c['replied'] / c['sent']:.0f}%",
            }
            for (group, name), c in ordered
        ],
    }


def weak_groups(rows: Iterable[OpportunityRecord], *, after: int = 50, min_sent: int = 10) -> set[tuple[str, str]]:
    """Offers and sources with 10+ messages and no reply, judged only after 50 messages in total."""
    rep = outcome_report(rows)
    if rep["sent"] < after:
        return set()
    return {
        (r["group"], r["name"])
        for r in rep["rows"]
        if r["group"] in ("offer", "source") and r["sent"] >= min_sent and not r["replied"]
    }


def follow_ups_due(
    rows: Iterable[OpportunityRecord], *, days: int = 5, today: date | None = None
) -> list[dict[str, Any]]:
    """Contacted leads with no reply after ``days`` days."""
    today = today or date.today()
    due = []
    for r in rows:
        if (r.status or "").lower() != "contacted":
            continue
        sent = [date.fromisoformat(day) for step, day, _o, _m in _TAG.findall(r.notes or "") if step == "contacted"]
        if sent and (today - max(sent)).days >= days:
            due.append(
                {
                    "id": r.id,
                    "company": r.company,
                    "days": (today - max(sent)).days,
                    "contact": r.contact_email or r.linkedin_url or r.source_url,
                }
            )
    return sorted(due, key=lambda d: -d["days"])


def fresh_posts(rows: Iterable[OpportunityRecord], *, today: date | None = None) -> list[OpportunityRecord]:
    """Open "need a developer" posts from the last couple of days, newest first, whether
    or not they have a published contact (a public reply on the post is the contact)."""
    today = today or date.today()
    limit = max_age_days()
    out = []
    for r in rows:
        if not is_post_source(r.source_name) or (r.status or "").strip().lower() not in _OPEN:
            continue
        age = _age_days(r.posted_date, today)
        if age is not None and 0 <= age <= limit:
            out.append(r)
    return sorted(out, key=lambda r: (r.posted_date or "", r.discovered_date or ""), reverse=True)
