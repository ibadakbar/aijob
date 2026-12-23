"""Company website finder, platform-email filter, and contact-chain guards (offline)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent.enrichment import contact_chain as cc  # noqa: E402
from agent.enrichment import website_finder as wf  # noqa: E402
from agent.models.opportunity import OpportunityRecord  # noqa: E402


def test_host_matching_uses_domain_boundaries():
    assert not wf.is_directory_host("ionkraft.com")  # contains "t.co"
    assert not wf.is_directory_host("dropbox.com")  # contains "x.com"
    assert wf.is_directory_host("x.com") and wf.is_directory_host("api.x.com")
    assert wf.is_directory_host("de.indeed.com") and wf.is_directory_host("indeed.co.uk")
    assert wf.is_directory_host("fonts.gstatic.com")
    assert wf.is_directory_host("news.crunchbase.com")
    assert cc._host_ok("https://dropbox.com") and not cc._host_ok("https://remoteok.com")


def test_platform_emails_are_foreign():
    assert wf.is_foreign_email("jobs@remoteok.com")
    assert wf.is_foreign_email("hello@ycombinator.com")
    assert not wf.is_foreign_email("founders@acme.ai")


def test_domain_matches_company():
    assert wf.domain_matches("getverbiflow.com", "Verbiflow")
    assert wf.domain_matches("ionkraft.com", "IonKraft")
    assert wf.domain_matches("miracleml.com", "Miracle")
    assert wf.domain_matches("acme.co.uk", "Acme Ltd")
    assert not wf.domain_matches("wikipedia.org", "Interarchy")
    assert not wf.domain_matches("other.com", "Acme")


def _fetcher(pages: dict[str, str]):
    def fetch(url: str):
        for key, html in pages.items():
            if url.rstrip("/").startswith(key.rstrip("/")):
                return url, html
        return "", ""

    return fetch


def test_saved_site_wins():
    assert wf.find_website("Acme", "", "https://acme.io/about") == ("https://acme.io", "saved")
    # a directory saved as the site is not kept
    site, how = wf.find_website("Acme", "", "https://fonts.gstatic.com", allow_search=False)
    assert site == ""


def test_betalist_visit_redirect(monkeypatch):
    monkeypatch.setattr(wf, "redirect_target", lambda url, **k: "https://shop.acme.io/?ref=betalist")
    assert wf.find_website("Acme", "https://betalist.com/startups/acme", allow_search=False) == (
        "https://shop.acme.io",
        "betalist_visit",
    )


def test_article_outbound_link_matching_name():
    article = (
        '<a href="https://twitter.com/acme">tw</a><a href="https://other.com">x</a>'
        '<a href="https://www.acmerobotics.com/team">site</a>'
    )
    fetch = _fetcher({"https://tech.eu/": article})
    assert wf.find_website("Acme Robotics", "https://tech.eu/2026/acme-raises", allow_search=False, fetch=fetch) == (
        "https://www.acmerobotics.com",
        "listing_link",
    )


def test_search_needs_name_on_homepage():
    rows = [
        {"href": "https://en.wikipedia.org/wiki/Acme", "title": "Acme - Wikipedia"},
        {"href": "https://acme.com/", "title": "Acme anvils"},
        {"href": "https://acmeapp.io/", "title": "Acme app"},
    ]
    fetch = _fetcher({"https://acme.com": "<title>Anvils Inc</title>roadrunner", "https://acmeapp.io": "<h1>Acme</h1>"})
    site, how = wf.find_website("Acme", "", search=lambda q, **k: rows, fetch=fetch)
    assert (site, how) == ("https://acmeapp.io", "search")


def test_search_accepts_parent_site_named_in_titles():
    rows = [
        {"href": "https://ixian.au/a", "title": "Getting Started — Interarchy Help"},
        {"href": "https://ixian.au/b", "title": "Websites — Interarchy Help"},
        {"href": "https://blog.example.net/x", "title": "Interarchy review"},
    ]
    fetch = _fetcher({"https://ixian.au": "<title>Ixian</title> Interarchy file transfer"})
    site, how = wf.find_website("Interarchy", "", search=lambda q, **k: rows, fetch=fetch)
    assert site == "https://ixian.au"


def test_search_domain_emails_keeps_own_domain_only():
    rows = [{"title": "Contact", "body": "Write to hello@acme.io or jobs@remoteok.com or x@gmail.com"}]
    assert wf.search_domain_emails("acme.io", "Acme", search=lambda q, **k: rows) == ["hello@acme.io"]
    assert wf.search_domain_emails("remoteok.com", search=lambda q, **k: rows) == []


def test_clean_email_rules():
    assert cc._clean_email("u003ehelp@stickermule.com") == "help@stickermule.com"
    assert cc._clean_email("data-privacy@zaneffi.com") == ""
    assert cc._clean_email("abuse-reports@retool.com") == ""
    assert cc._clean_email("hello@acme.io") == "hello@acme.io"


def _rec(**kw) -> OpportunityRecord:
    base = dict(id="c1", opportunity_type="client", company="Acme", role_or_title="Website build")
    base.update(kw)
    return OpportunityRecord(**base)


def test_clear_foreign_contacts():
    r = _rec(contact_email="jobs@remoteok.com", email_status="PUBLIC_UNVERIFIED", company_website="https://remoteok.com")
    assert len(cc.clear_foreign_contacts(r)) == 2
    assert r.contact_email == "" and r.company_website == ""


def test_chain_ignores_platform_email_and_legal_page_phone(monkeypatch):
    pages = {
        "https://acme.io/": '<a href="/contact">Contact</a><a href="/privacy">Privacy</a> founders@acme.io',
        "https://acme.io/contact": "Mail jobs@remoteok.com",
        "https://acme.io/privacy": "Regulator helpline +44 303 123 1113",
    }

    def fake_fetch(url, **k):
        for key, html in pages.items():
            if url.rstrip("/") == key.rstrip("/"):
                return url, html
        return "", ""

    monkeypatch.setattr(cc, "_fetch", fake_fetch)
    monkeypatch.setattr(cc.time, "sleep", lambda s: None)
    import agent.enrichment.founder_sources as fs

    monkeypatch.setattr(fs, "gather", lambda rec, **k: {"emails": [], "seeds": [], "texts": [], "urls": []})
    import agent.quality.contact_ladder as cl

    monkeypatch.setattr(cl, "mx_present", lambda d, **k: True)
    r = _rec(company_website="https://acme.io")
    res = cc.enrich_record_contact_chain(r, allow_search=False)
    assert res["ok"]
    assert r.contact_email == "founders@acme.io"
    assert not r.contact_phone  # the privacy page number is not the company's


def test_chain_finds_site_for_directory_lead(monkeypatch):
    monkeypatch.setattr(cc, "find_website", lambda company, src, **k: ("https://acme.io", "search"))
    monkeypatch.setattr(cc, "_fetch", lambda url, **k: (url, "hi@acme.io") if "acme.io" in url else ("", ""))
    monkeypatch.setattr(cc.time, "sleep", lambda s: None)
    import agent.enrichment.founder_sources as fs

    monkeypatch.setattr(fs, "gather", lambda rec, **k: {"emails": [], "seeds": [], "texts": [], "urls": []})
    import agent.quality.contact_ladder as cl

    monkeypatch.setattr(cl, "mx_present", lambda d, **k: True)
    r = _rec(source_url="https://www.producthunt.com/products/acme")
    res = cc.enrich_record_contact_chain(r, allow_search=True)
    assert r.company_website == "https://acme.io"
    assert r.contact_email == "hi@acme.io"
    assert res["changed"]
