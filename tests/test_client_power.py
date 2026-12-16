"""Agencies (Shopify Partners / Sortlist / Clutch), Wamda names, Antler, first hires,
store audit, stale/reposted jobs and named contacts."""

from __future__ import annotations

import json
from datetime import date, timedelta

from agent.discovery.agencies.more_directories import (
    clutch_name,
    parse_shopify_listing,
    parse_shopify_profile,
    parse_sortlist,
    size_ok,
)
from agent.enrichment.contact_chain import _strip_html, find_person
from agent.models.opportunity import OpportunityRecord
from agent.quality.stale_jobs import find_stale
from leads.engine.site_audit import analyse_html, issues, pitch_line
from leads.engine.sources.accelerators import keep, parse_antler
from leads.engine.sources.first_hires import build_queries, company_from_url, result_to_lead
from leads.engine.sources.funding_news import clean_company
from leads.engine.sources.shopify_stores import add_audit
from leads.engine.sources.shopify_stores import result_to_lead as store_lead

SHOPIFY_PROFILE = """<html><head><title>Elephant Room | Shopify Partner Directory</title></head><body>
<a data-profile-click="{&quot;target&quot;:&quot;visit-partner-website&quot;}" href="https://elephantroom.com.au/" target="_blank">Visit website</a>
<p>Established in 2014, Elephant Room is a data-led eCommerce Growth Agency in Sydney, specialising in Acquisition and Retention.</p>
<h3>Primary location</h3><p>Marrickville, Australia</p><h3>Estimated team size</h3><p>11–50 people</p></body></html>"""


def test_shopify_partner_parsing():
    assert parse_shopify_listing('<a href="/partners/directory/partner/barrel">x</a><a href="/partners/directory/partner/barrel">') == [
        "/partners/directory/partner/barrel"
    ]
    info = parse_shopify_profile(SHOPIFY_PROFILE)
    assert info["name"] == "Elephant Room"
    assert info["website"] == "https://elephantroom.com.au/"
    assert info["countries"] == ["au"] and info["size"].startswith("11")


def test_sortlist_parsing_and_size():
    data = {"props": {"pageProps": {"data": {"organicAgencies": {"cards": [{"agency": {
        "name": "Klein Media", "slug": "kleinmedia", "website": "https://kleinmedia.nl/", "teamSize": 8,
        "tagline": "Full service digital agency", "description": "<p>We build</p>",
        "mainOffice": {"address": "x", "locality": {"address": "Amsterdam, Netherlands"}}}}]}}}}}
    page = f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script>'
    rows = parse_sortlist(page)
    assert rows[0]["name"] == "Klein Media" and rows[0]["location"] == "Amsterdam, Netherlands"
    assert size_ok("8") and size_ok("11–50 people") and not size_ok("1,000+") and not size_ok("1") and size_ok("")


def test_clutch_name():
    assert clutch_name("Acme Digital - Reviews & Profile | Clutch.co") == "Acme Digital"
    assert clutch_name("Top 100 Shopify Developers - Clutch") == ""


def test_funding_name_prefixes():
    assert clean_company("Saudi deeptech Hazen.ai") == "Hazen.ai"
    assert clean_company("Lebanese-founded Burger Index") == "Burger Index"
    assert clean_company("UAE’s NARVO") == "NARVO"
    assert clean_company("Algerian HRtech Talenteo") == "Talenteo"


ANTLER = """<article class="company_wrap" data-ph-capture-attribute-company="3Square" data-filter-country="UK"
data-filter-sectors="Enterprise Software &amp; SaaS" data-filter-lastround="Pre-Seed" data-filter-year="{y}">
<a class="company_visual" href="https://www.3square.ai" aria-label="3Square"><img src="x"></a><h3>3Square</h3><p>The Decision OS.</p></article>
<article class="company_wrap" data-ph-capture-attribute-company="RoboX" data-filter-country="UK"
data-filter-sectors="Robotics" data-filter-year="{y}"><a class="company_visual" href="https://robox.io">x</a></article>
<article class="company_wrap" data-ph-capture-attribute-company="Old" data-filter-country="US"
data-filter-sectors="SaaS" data-filter-year="2019"><a class="company_visual" href="https://old.io">x</a></article>"""


def test_antler_parse_and_keep():
    y = date.today().year
    items = parse_antler(ANTLER.format(y=y))
    assert [i["name"] for i in items] == ["3Square", "RoboX", "Old"]
    assert items[0]["website"] == "https://www.3square.ai" and items[0]["tagline"] == "The Decision OS."
    assert [keep(i) for i in items] == [True, False, False]


def test_first_hires():
    assert company_from_url("https://jobs.ashbyhq.com/acme-labs/123") == "Acme Labs"
    lead = result_to_lead({"href": "https://jobs.lever.co/acme/1", "title": "Founding Marketer", "body": "Seed stage"})
    assert lead.lead_type == "client" and lead.company == "Acme"
    assert result_to_lead({"href": "https://jobs.lever.co/acme/2", "title": "Founding Engineer", "body": ""}) is None
    assert len(build_queries(day=5)) == 3


def test_site_audit_issues_and_pitch():
    page = "<script src='https://a.com/x.js'></script>" * 3 + "<img src=a>" * 20 + "<script></script>" * 40
    a = analyse_html(page, "store.com")
    assert a["scripts"] == 43 and a["images_not_lazy"] == 20 and a["third_party_hosts"] == ["a.com"]
    probs = issues({**a, "response_s": 2.1, "ssl_days_left": 5}, {"score": 31, "lcp_s": 6.2})
    assert probs[0] == "mobile PageSpeed score 31/100" and any("SSL certificate expires in 5" in p for p in probs)
    assert pitch_line({"issues": probs}).startswith("Quick audit: mobile PageSpeed score 31/100")
    assert issues({"response_s": 0.4, "scripts": 10, "ssl_days_left": 80}) == []


def test_store_lead_gets_audit():
    lead = store_lead({"href": "https://coolcoffee.co.uk/", "title": "Cool Coffee - Shop", "body": "powered by shopify"},
                      '"powered by shopify" coffee UK')
    assert add_audit(lead, {"issues": ["server responds in 2.4 s"], "pagespeed": None})
    assert "server responds in 2.4 s" in lead.title and "Quick audit" in lead.evidence[0].summary
    assert not add_audit(store_lead({"href": "https://fine.co.uk/", "title": "Fine", "body": ""}, "q"), {"issues": []})


def _job(i, company, title, posted, url):
    return OpportunityRecord(id=i, opportunity_type="job", company=company, role_or_title=title,
                             posted_date=posted, source_url=url, status="new")


def test_stale_and_reposted():
    today = date(2026, 12, 15)
    d = lambda n: (today - timedelta(days=n)).isoformat()  # noqa: E731
    rows = [
        _job("old", "Acme", "Full Stack Developer", d(60), "https://a/1"),
        _job("fresh", "Beta", "React Developer", d(3), "https://b/1"),
        _job("r1", "Gamma Inc", "Senior Frontend Engineer", d(30), "https://g/1"),
        _job("r2", "Gamma", "Frontend Engineer (Remote)", d(5), "https://g/2"),
        _job("anon", "Client (via Upwork)", "React app", d(70), "https://u/1"),
    ]
    stale = find_stale(rows, today=today)
    assert "old" in stale and "fresh" not in stale and "anon" not in stale
    assert "r2" in stale and stale["r2"].startswith("reposted") and "r1" not in stale


def test_find_person():
    assert find_person("Meet the team Jane Doe, Co-Founder & CEO John Smith CTO") == ("Jane Doe", "Co-Founder & CEO")
    assert find_person("Founder: Ahmed Khan . We build") == ("Ahmed Khan", "Founder")
    assert find_person("Our Team Read More About Us Founder Story") == ("", "")
    html = '<script type="application/ld+json">{"@type":"Organization","founder":{"@type":"Person","name":"Lena Weber","jobTitle":"Founder"}}</script>'
    assert find_person(_strip_html(html)) == ("Lena Weber", "Founder")
