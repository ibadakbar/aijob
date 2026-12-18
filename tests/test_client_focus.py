"""Strict client filter, daily shortlist, drafts, reply tracking and focus-market searches."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from agent.models.opportunity import OpportunityRecord
from agent.quality import client_focus as cf
from agent.quality.contact_ladder import extract_published_phone, is_plausible_phone
from agent.storage.excel_store import ExcelStore
from leads.engine.site_audit import analyse_html
from leads.engine.sources import shopify_stores, web_posts

TODAY = date(2026, 12, 16)
CFG = dict(cf.DEFAULT_FOCUS)


def _rec(n: int = 1, **kw) -> OpportunityRecord:
    base = dict(
        id=f"client_{n}",
        opportunity_type="client",
        company=f"Shop {n}",
        role_or_title="Need a Shopify developer for our store",
        country="Australia",
        posted_date="2026-12-14",
        discovered_date="2026-12-14",
        source_name="web_posts_linkedin",
        source_url=f"https://www.linkedin.com/posts/{n}",
        contact_email=f"hello@shop{n}.com.au",
        email_status="PUBLIC_UNVERIFIED",
        intent_classification="EXPLICIT_DEMAND",
    )
    return OpportunityRecord(**{**base, **kw})


def _store_rec(n: int = 1, **kw) -> OpportunityRecord:
    return _rec(
        n,
        **{
            "source_name": "shopify_stores",
            "intent_classification": "POTENTIAL_FIT",
            "evidence": "Quick audit: server responds in 2.9 s; 85 scripts on the homepage; "
            "main content appears after 6.2 s on mobile (LCP). Shopify store found via search.",
            **kw,
        },
    )


@pytest.mark.parametrize(
    "kw,market",
    [
        ({"country": "PK"}, "PK"),
        ({"country": "", "company_website": "https://bioshop.pk"}, "PK"),
        ({"country": "", "contact_email": "", "role_or_title": "Web developer needed in Riyadh"}, "SA"),
        ({"country": "", "contact_email": "a@b.com", "company_website": "https://kov.co.nz"}, "NZ"),
        ({"country": "Multiple", "contact_email": "info@laden.de"}, "DE"),
        ({"country": "Canada", "contact_email": "x@shop.com.au"}, ""),
        ({"country": "", "contact_email": "", "role_or_title": "Offices in Berlin and Sydney"}, ""),
    ],
)
def test_market(kw, market):
    assert cf.market_of(_rec(**kw)) == market


@pytest.mark.parametrize(
    "kw,why",
    [
        ({"source_name": "remoteok"}, "job ad, not a client"),
        ({"source_name": "ycombinator"}, "job ad, not a client"),
        ({"posted_date": "2026-10-01"}, "post is older than 2 days"),
        ({"intent_classification": "POTENTIAL_FIT"}, "no clear reason to buy now"),
        ({"role_or_title": "Senior Backend Developer (Kotlin/Java)", "description": "react saas"}, "does not match an offer"),
        ({"description": "equity only for now"}, "unpaid or equity only"),
        ({"contact_email": "", "source_url": ""}, "no way to contact them"),
        ({"status": "contacted"}, "already handled or closed"),
    ],
)
def test_rejections(kw, why):
    assert cf.evaluate(_rec(**kw), cfg=CFG, today=TODAY) == (None, why)


def test_audit_signal_quotes_only_fair_problems():
    rec = _store_rec()
    assert cf.audit_issues(rec) == ["85 scripts on the homepage", "main content appears after 6.2 s on mobile (LCP)"]
    pick, _ = cf.evaluate(rec, cfg=CFG, today=TODAY)
    draft = cf.build_draft(pick)
    assert "85 scripts" in draft["subject"] and "server responds" not in draft["body"]
    only_slow = _store_rec(evidence="Quick audit: server responds in 2.9 s. Shopify store")
    assert cf.evaluate(only_slow, cfg=CFG, today=TODAY)[0] is None


def test_germany_cold_lead_is_warned_but_public_request_is_not():
    cold, _ = cf.evaluate(_store_rec(country="Germany"), cfg=CFG, today=TODAY)
    asked, _ = cf.evaluate(_rec(country="Germany"), cfg=CFG, today=TODAY)
    assert "consent" in cold.caution and not asked.caution


def test_greeting_needs_a_believable_name():
    ok = _rec(contact_name="Sarah Jones", contact_email="sarah@shop.com.au")
    assert cf.person_name(ok) == "Sarah Jones"
    assert cf.person_name(_rec(contact_name="Sarah Jones", contact_email="adam@shop.com.au")) == ""
    assert cf.person_name(_rec(contact_name="Companies Startup Directory", contact_email="")) == ""


def test_shortlist_prefers_focus_markets_and_spreads_them():
    rows = [_rec(i) for i in range(1, 7)]
    rows += [_rec(20 + i, country="Canada", contact_email=f"a@c{i}.ca") for i in range(3)]
    rows += [_store_rec(30, country="Pakistan", contact_email="a@x.pk"), _store_rec(31, country="New Zealand")]
    picks = cf.daily_shortlist(rows, cfg=CFG, today=TODAY)["picks"]
    markets = [p.market for p in picks]
    assert len(picks) == 5
    assert markets.count("AU") == 2 and "PK" in markets and "NZ" in markets and markets.count("") == 1
    assert all(p.draft["body"] for p in picks)


def test_shortlist_stays_short_and_skips_handled_companies():
    rows = [_rec(1), _rec(2, company="Shop 1", contact_email="other@shop1.com.au"), _rec(3, status="contacted"), _rec(4, company="Shop 3")]
    picks = cf.daily_shortlist(rows, cfg=CFG, today=TODAY)["picks"]
    assert [p.record.company for p in picks] == ["Shop 1"]


def test_outcomes_are_saved_reported_and_never_expired(tmp_path):
    store = ExcelStore(tmp_path / "o.xlsx", backup_dir=tmp_path / "b")
    store.ensure_workbook()
    store.upsert_opportunities([_rec(1, posted_date="2026-01-01")])
    rec = store.load_all_opportunities()[0]
    sent = date.today() - timedelta(days=6)
    assert cf.mark_outcome(store, rec, "contacted", today=sent)
    store.expire_stale_opportunities()
    rec = store.load_all_opportunities()[0]
    assert rec.status == "contacted"
    assert [d["days"] for d in cf.follow_ups_due([rec])] == [6]
    cf.mark_outcome(store, rec, "replied")
    rows = store.load_all_opportunities()
    assert cf.follow_ups_due(rows) == []
    total = cf.outcome_report(rows)["rows"][0]
    assert (total["sent"], total["replied"], total["won"], total["reply_rate"]) == (1, 1, 0, "100%")
    with pytest.raises(ValueError):
        cf.mark_outcome(store, rec, "maybe")


def test_weak_groups_wait_for_enough_messages():
    def rows(n):
        return [_rec(i, notes="[client:contacted 2026-12-01 offer=shopify market=AU]") for i in range(n)]

    assert cf.weak_groups(rows(49)) == set()
    assert ("offer", "shopify") in cf.weak_groups(rows(50))


def test_pagination_is_not_a_phone():
    assert not is_plausible_phone("1 2 3 4 5 6 7 8 9 10")
    assert extract_published_phone("Call 1 2 3 4 5 6 7 8 9 10") == ""
    assert extract_published_phone("Phone: +92 21 3456 7890") == "+92 21 3456 7890"


def test_local_whatsapp_number_becomes_a_working_link():
    rec = _rec(country="Pakistan", contact_email="", contact_whatsapp="https://wa.me/03035558408")
    assert cf.contact_route(rec)[:2] == ("whatsapp", "https://wa.me/923035558408")


def test_store_search_keeps_confirmed_shopify_stores_only():
    pages = {
        "https://real.com.au": {"is_shopify": True, "site_name": "Real Store"},
        "https://other.com.au": {"is_shopify": False},
        "https://down.com.au": {"error": "timeout"},
    }
    rows = [{"href": f"{u}/blogs/x", "title": "Summer skincare guide", "body": ""} for u in pages]
    res = shopify_stores.ShopifyStoresSource().fetch(
        None,
        queries=["q"],
        search=lambda q, num: rows,
        audit_site=lambda u: {"quick": pages[u], "issues": ["85 scripts on the homepage"]},
    )
    assert [(l.company, l.country) for l in res.leads] == [("Real Store", "Australia")]


def test_shopify_detection():
    page = '<meta property="og:site_name" content="Bio &amp; Co"><script src="https://cdn.shopify.com/a.js"></script>'
    out = analyse_html(page, "x.pk")
    assert out["is_shopify"] and out["site_name"] == "Bio & Co"
    assert not analyse_html("<p>shopify alternatives</p>", "x.pk")["is_shopify"]


def test_every_run_searches_all_focus_markets():
    qs = web_posts.build_queries(day_ordinal=7)
    for place in web_posts.FOCUS_PLACES:
        assert any(q.endswith(place) for q in qs)
    assert {iso for iso, _q in shopify_stores.FOCUS_QUERIES} == set(cf.MARKETS)
