"""Offline tests: Himalayas/Jobicy worldwide modes, established-remote, launches,
Shopify Community, GitHub bounties, GoodFirms agencies, team-building signals."""

from __future__ import annotations

import json

from agent.discovery.agencies import directory as agencies
from agent.discovery.companies.remote_companies import merge_lists, parse_established
from job_scraper.engine.sources import himalayas, jobicy
from leads.engine.sources import github_bounties, launches, shopify_community
from leads.engine.sources.web_posts import build_queries, result_to_lead


def test_himalayas_location_label_hides_long_lists():
    many = ["India", "Pakistan"] + [f"C{i}" for i in range(20)]
    label = himalayas._location_label(many, "country", "Pakistan")
    assert "Pakistan" in label and "India" not in label
    assert himalayas._location_label([], "worldwide", "Pakistan") == "Worldwide"
    assert himalayas._location_label(["Pakistan"], "country", "Pakistan") == "Pakistan"


def test_himalayas_runs_worldwide_and_country_modes(monkeypatch):
    urls = []

    def fake(url, **_):
        urls.append(url)
        return {"jobs": []}

    monkeypatch.setattr(himalayas, "fetch_json", fake)
    himalayas.HimalayasSource().fetch(queries=["React"])
    assert any("worldwide=true" in u for u in urls)
    assert any("country=Pakistan" in u for u in urls)


def test_jobicy_asks_for_anywhere_jobs_first(monkeypatch):
    urls = []
    monkeypatch.setattr(jobicy, "fetch_json", lambda url, **_: urls.append(url) or {"jobs": []})
    jobicy.JobicySource().fetch(tags=["react"])
    assert "geo=anywhere" in urls[0]


def test_parse_established_table():
    md = (
        "Company | Business | Tech | Comp | Jobs\n"
        "--- | --- | --- | --- | ---\n"
        "[Acme](https://acme.io/) | SaaS | React, Node, TypeScript | ✓ | :keyboard: [Jobs](https://acme.io/jobs)\n"
    )
    rows = parse_established(md)
    assert rows[0]["title"] == "Acme" and rows[0]["apply_url"] == "https://acme.io/jobs"
    assert "react" in rows[0]["technologies"] and rows[0]["region"] == "worldwide"
    merged = merge_lists(rows, [{"title": "ACME", "website": "https://www.acme.io"}])
    assert len(merged) == 1


def test_show_hn_lead_and_filters():
    hit = {"title": "Show HN: Ledgerly – invoices for freelancers", "url": "https://ledgerly.app",
           "points": 42, "num_comments": 10, "objectID": "1", "created_at": "2026-12-10T00:00:00Z"}
    lead = launches.show_hn_to_lead(hit)
    assert lead and lead.company == "Ledgerly" and lead.lead_type == "client"
    assert lead.raw["website"] == "https://ledgerly.app"
    assert launches.show_hn_to_lead({**hit, "url": "https://github.com/a/b"}) is None
    assert launches.show_hn_to_lead({**hit, "points": 1}) is None
    assert launches.show_hn_to_lead({**hit, "title": "Show HN: My dotfiles"}) is None
    assert launches.show_hn_to_lead({**hit, "title": "Show HN: A game I made for fun"}) is None


def test_product_hunt_feed_parse():
    xml = (
        '<feed><entry><published>2026-12-14T05:00:00-08:00</published>'
        '<link rel="alternate" href="https://www.producthunt.com/products/lily"/>'
        "<title>LILY</title><content>&lt;p&gt;Deploy apps without Docker&lt;/p&gt;</content>"
        "<author><name>Leon</name></author></entry></feed>"
    )
    items = launches.parse_ph_feed(xml)
    assert items[0]["name"] == "LILY" and "Docker" in items[0]["tagline"]
    assert launches.ph_item_to_lead(items[0], "https://lily.dev").raw["website"] == "https://lily.dev"


def test_shopify_buyer_vs_offer():
    assert shopify_community.is_buyer_post(
        "[HIRING] Shopify developer for custom theme sections", "We are looking for a Shopify developer, paid project."
    )
    assert not shopify_community.is_buyer_post("Available for store setup and theme fixes", "I am a Shopify expert")
    assert not shopify_community.is_buyer_post(
        "Weighing an AI app builder — what should I choose?", "Do I need a developer or an app?"
    )


def test_github_bounty_amount_and_aggregators():
    assert github_bounties.bounty_usd(["💎 Bounty", "$150"], "Fix bug") == 150
    assert github_bounties.bounty_usd([], "[$1.5k] build feature") == 1500
    item = {"repository_url": "https://api.github.com/repos/acme/web", "labels": [{"name": "$250"}],
            "title": "Add dark mode", "html_url": "https://github.com/acme/web/issues/1", "created_at": "2026-12-01T00:00:00Z"}
    lead = github_bounties.issue_to_lead(item, "TypeScript")
    assert lead and lead.company == "acme" and lead.lead_type == "freelance"
    spam = {**item, "repository_url": "https://api.github.com/repos/x/bounty-plaza"}
    assert github_bounties.issue_to_lead(spam) is None
    assert github_bounties.issue_to_lead({**item, "labels": [{"name": "$20"}]}) is None


def _ld(obj):
    return f'<script type="application/ld+json">{json.dumps(obj)}</script>'


def test_goodfirms_directory_and_profile():
    page = _ld({"@type": "ItemList", "itemListElement": [
        {"item": {"name": "DoodleWeb", "url": "https://www.goodfirms.co/company/doodle-web", "priceRange": "$50 - $99"}},
        {"item": {"name": "Cheap Co", "url": "https://www.goodfirms.co/company/cheap", "priceRange": "< $25"}},
    ]})
    rows = agencies.parse_directory(page)
    assert [r["name"] for r in rows] == ["DoodleWeb", "Cheap Co"]
    profile = _ld({"@graph": [{"@type": "LocalBusiness", "url": "https://www.doodleweb.io/go?utm_source=gf",
                               "priceRange": "$50 - $99", "address": [{"addressCountry": "us"}],
                               "contactPoint": [{"email": "info@doodleweb.io"}]}]}) + \
        '<span><b class="v">10 - 49</b><span class="l">Employees</span></span>'
    info = agencies.parse_profile(profile)
    assert info["countries"] == ["us"] and info["email"] == "info@doodleweb.io" and info["size"] == "10 - 49"
    assert agencies.eligible(rows[0], info)[0]
    assert not agencies.eligible(rows[1], {**info, "rate": "< $25"})[0]
    assert not agencies.eligible(rows[0], {**info, "countries": ["vn"]})[0]
    assert agencies._homepage(info["website"]) == "https://www.doodleweb.io"


def test_team_building_signal_from_linkedin():
    qs = build_queries(day_ordinal=1)
    assert any("linkedin.com/posts" in q and "CTO" in q or "engineering" in q for q in qs)
    lead = result_to_lead({"href": "https://www.linkedin.com/posts/jane-doe_x", "title": "I have joined Acme as CTO",
                           "body": "Now building out the engineering team."})
    assert lead and lead.lead_type == "client"
    assert result_to_lead({"href": "https://www.linkedin.com/posts/x_y", "title": "Open to work",
                           "body": "looking for a new role as engineering manager"}) is None
