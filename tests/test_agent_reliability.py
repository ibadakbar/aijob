"""Tests for network health, junk emails, the Path C recheck, region locks,
JSON-LD parsing, source yield and the registry stall guard. Offline only."""

from __future__ import annotations

import json
from types import SimpleNamespace

from agent.models.opportunity import OpportunityRecord


# ---------------------------------------------------------------- breaker


def test_breaker_pauses_and_recovers(tmp_path, monkeypatch) -> None:
    from agent import net_health

    b = net_health.Breaker(tmp_path / "h.json", threshold=3, base_minutes=30)
    for _ in range(2):
        b.fail("src", "boom")
    assert b.allow("src")
    b.fail("src", "boom")
    assert not b.allow("src")  # third failure in a row pauses it
    st = json.loads((tmp_path / "h.json").read_text(encoding="utf-8"))
    assert st["src"]["trips"] == 1
    # the pause ends; one success resets it
    st["src"]["paused_until"] = 0
    (tmp_path / "h.json").write_text(json.dumps(st), encoding="utf-8")
    b2 = net_health.Breaker(tmp_path / "h.json")
    assert b2.allow("src")
    b2.ok("src")
    assert b2.status()["src"]["fails"] == 0


def test_breaker_guard_returns_default_when_paused(tmp_path) -> None:
    from agent.net_health import Breaker

    b = Breaker(tmp_path / "h.json", threshold=1)
    b.fail("x")
    assert b.guard("x", lambda: 5, default=0) == 0


def test_network_error_words() -> None:
    from agent.net_health import looks_like_network_error

    assert looks_like_network_error("DNSError: Query Refused")
    assert looks_like_network_error(TimeoutError("timed out"))
    assert not looks_like_network_error("No results found.")


# ---------------------------------------------------------------- junk email


def test_junk_email() -> None:
    from job_scraper.engine.email_quality import junk_email_reason as j

    assert j("d1b12a8fbe424e4b956eb33cadd5b30d@errors.figma.com")
    assert j("abc@o4504.ingest.sentry.io")
    assert j("logo@2x.png")
    assert j("noreply@acme.com")
    assert j("dpo@reddit.com")
    assert not j("careers@stripe.com")
    assert not j("jane.smith@acme.io")
    assert not j("jobs+eng@acme.com")


def test_scam_extractor_drops_junk() -> None:
    from job_scraper.engine.scam import extract_published_emails

    got = extract_published_emails("mail careers@acme.com or d1b12a8fbe424e4b956eb33cadd5b30d@errors.figma.com")
    assert got == ["careers@acme.com"]


# ---------------------------------------------------------------- region lock


def test_nontarget_region_only() -> None:
    from job_scraper.engine.eligibility import nontarget_region_only as f

    assert f("Latin America") == "Latin America"
    assert f("Remote - LATAM") == "LATAM"
    assert f("Latin America or Worldwide") == ""
    assert f("Remote, Germany") == ""
    assert f("Remote, Africa or Germany") == ""


# ---------------------------------------------------------------- JSON-LD


def test_jsonld_posting_parse() -> None:
    from job_scraper.engine.jd_fetch import _job_postings, _names

    html = (
        '<script type="application/ld+json">{"@context":"https://schema.org","@graph":[{"@type":"Organization"},'
        '{"@type":"JobPosting","title":"React Dev","description":"<p>Hi</p>","jobLocationType":"TELECOMMUTE",'
        '"applicantLocationRequirements":[{"@type":"Country","name":"Germany"},{"@type":"Country","name":"Poland"}]}]}'
        "</script>"
    )
    posts = _job_postings(html)
    assert len(posts) == 1
    assert _names(posts[0]["applicantLocationRequirements"]) == ["Germany", "Poland"]


# ---------------------------------------------------------------- recheck


def test_judge_countries() -> None:
    from agent.quality.recheck import judge_countries

    pk = {"PK"}
    assert judge_countries([], pk) == ""
    assert judge_countries(["United States"], pk) == "locked"
    assert judge_countries(["Germany", "Pakistan"], pk) == "open"
    assert judge_countries(["Worldwide"], pk) == "open"
    assert judge_countries([f"C{i}" for i in range(160)], pk) == "open"


def _row(**kw) -> OpportunityRecord:
    base = dict(
        id="r1",
        opportunity_type="job",
        company="Acme",
        role_or_title="Senior React Developer",
        description="short",
        remote_type="remote",
        path="C",
        source_url="https://example.com/job/1",
        status="new",
    )
    base.update(kw)
    return OpportunityRecord(**base)


def test_recheck_expires_country_locked_and_closed() -> None:
    from agent.quality.recheck import _judge
    from job_scraper.engine.jd_fetch import Posting

    act, fields, why = _judge(_row(), Posting(ok=True, allowed_countries=["United States"], description="x" * 400), {"PK"})
    assert act == "expire" and why == "country_locked" and fields["Status"] == "expired"
    act, fields, why = _judge(_row(), Posting(ok=True, expired=True, error="http 404"), {"PK"})
    assert act == "expire" and why == "closed"


def test_recheck_visa_offer_beats_country_list() -> None:
    from agent.quality.recheck import _judge
    from job_scraper.engine.jd_fetch import Posting

    desc = "We offer visa sponsorship and relocation support to the Netherlands. React, TypeScript. " * 6
    act, _fields, why = _judge(
        _row(remote_type="onsite", location="Amsterdam"),
        Posting(ok=True, allowed_countries=["Netherlands"], description=desc),
        {"PK"},
    )
    assert act != "expire" or why != "country_locked"


def test_recheck_upgrades_when_home_country_allowed() -> None:
    from agent.quality.recheck import _judge
    from job_scraper.engine.jd_fetch import Posting

    act, fields, why = _judge(
        _row(), Posting(ok=True, allowed_countries=["Germany", "Pakistan"], description="React " * 100), {"PK"}
    )
    assert act == "update" and why == "verified_open" and fields["Path"] == "A"


# ---------------------------------------------------------------- source yield


def test_source_family() -> None:
    from agent.quality.source_yield import family

    assert family("freehire:visa_sponsor_react") == "freehire"
    assert family("visa-greenhouse") == "greenhouse"
    assert family("registry-personio") == "registry"
    assert family("") == "unknown"


# ---------------------------------------------------------------- registry stall


def test_registry_keeps_cursor_on_mass_errors(tmp_path, monkeypatch) -> None:
    from job_scraper.engine import registry
    from job_scraper.engine.sources.base import FetchResult

    monkeypatch.setattr(
        registry, "load_registry", lambda curated=None: [registry.Board("lever", f"b{i}", "C") for i in range(10)]
    )

    class Down:
        def fetch(self, **kw):
            return FetchResult(jobs=[], errors=["lever/x: <urlopen error [Errno 11001] getaddrinfo failed>"])

    monkeypatch.setitem(registry.LIVE_SOURCES, "lever", Down)
    state = tmp_path / "s.json"
    r = registry.sweep(state_path=state, boards_per_cycle=6, gap=0, path_ab_only=False)
    assert r["meta"]["stalled"] is True
    assert json.loads(state.read_text(encoding="utf-8"))["cursor"] == 0


# ---------------------------------------------------------------- linkedin people


def test_linkedin_person_must_name_company() -> None:
    from agent.enrichment.linkedin_people import add_linkedin_person

    hits = [
        {"href": "https://www.linkedin.com/in/other", "title": "Bob - Recruiter - OtherCo"},
        {"href": "https://www.linkedin.com/in/jane", "title": "Jane Doe - Engineering Manager - Acme Robotics"},
    ]
    rec = _row(company="Acme Robotics")
    assert add_linkedin_person(rec, search=lambda q, num=8: hits)
    assert rec.linkedin_url == "https://www.linkedin.com/in/jane"
    assert rec.contact_name == "Jane Doe"
    rec2 = _row(company="Nobody Here")
    assert not add_linkedin_person(rec2, search=lambda q, num=8: hits)
    assert SimpleNamespace  # keep import used
