"""Offline tests: NL sponsor register, HN jobs, Bundesagentur, Job Bank (LMIA), RSS boards,
Google Jobs, tenders (UK/EU), BetaList, Shopify store finder."""

from __future__ import annotations

from job_scraper.engine import nl_sponsors
from job_scraper.engine.sources import arbeitsagentur, google_jobs, hn_jobs, jobbank_ca, rss_boards
from leads.engine.sources import launches, shopify_stores, tenders


def test_nl_register_parse_and_match():
    page = (
        "<table><tr><th>Organisation</th><th>KVK</th></tr>"
        "<tr><th>Booking.com B.V.</th><td>31047344</td></tr>"
        "<tr><th>Adyen N.V.</th><td>34259528</td></tr></table>"
    )
    names = nl_sponsors.parse_register(page)
    assert names == ["Booking.com B.V.", "Adyen N.V."]
    folded = frozenset({nl_sponsors._fold(n) for n in names} | {nl_sponsors._core(n) for n in names})
    assert nl_sponsors.company_on_nl_register("Adyen", folded)
    assert nl_sponsors.company_on_nl_register("Booking.com", folded)
    assert not nl_sponsors.company_on_nl_register("Unknown Startup", folded)


def test_hn_jobs_title_and_board():
    assert hn_jobs.parse_title("Bild AI (YC W25) Is Hiring Founding Product Engineers") == (
        "Bild AI", "Founding Product Engineers", "YCW25")
    assert hn_jobs.ats_board("https://jobs.ashbyhq.com/bild-ai/f147abf8") == ("ashby", "bild-ai")
    assert hn_jobs.ats_board("https://boards.greenhouse.io/acme/jobs/1") == ("greenhouse", "acme")
    assert hn_jobs.ats_board("https://questdb.com/careers/x") is None


def test_arbeitsagentur_language_rules():
    assert arbeitsagentur.english_title("Senior React Developer (m/f/d)")
    assert not arbeitsagentur.english_title("Softwareentwickler (m/w/d)")
    assert arbeitsagentur.needs_german("Sie sprechen fließend Deutsch und Englisch")
    assert arbeitsagentur.needs_german("Fluent German (C1) is required")
    assert not arbeitsagentur.needs_german("English is our working language. Relocation support offered.")


def test_jobbank_parse_and_lmia():
    page = (
        '<article id="article-123"><a href="/jobsearch/jobposting/123?source=searchresults">'
        '<span class="flag">On site</span> LMIA requested <span class="noctitle"> software developer </span>'
        '<li class="date">December 14, 2026</li><li class="business">Acme Inc.</li>'
        '<li class="location"><span>Location</span> Toronto (ON)</li></a></article>'
    )
    rows = jobbank_ca.parse_results(page)
    assert rows[0]["title"] == "software developer" and rows[0]["lmia"] == "yes"
    assert rows[0]["company"] == "Acme Inc." and rows[0]["location"] == "Toronto (ON)"
    assert jobbank_ca._iso(rows[0]["date"]) == "2026-12-14"
    sp = jobbank_ca.lmia_sponsorship(rows[0]["url"], "Build web apps in React.")
    assert sp.classification == "verified_in_listing"


def test_rss_boards_parse():
    xml = (
        "<rss><channel><item><title>Senior React Engineer at Acme</title>"
        "<description>Remote worldwide</description><link>https://nodesk.co/remote-jobs/acme/</link>"
        "<pubDate>Tue, 15 Dec 2026 11:00:23 +0200</pubDate></item>"
        "<item><title>Frontend Developer</title><link>https://jobspresso.co/job/x/</link>"
        "<dc:creator><![CDATA[Block<br>⚲&nbsp;Europe]]></dc:creator><description>Hi</description></item></channel></rss>"
    )
    items = rss_boards.parse_feed(xml, "board")
    assert items[0]["title"] == "Senior React Engineer" and items[0]["company"] == "Acme"
    assert items[1]["company"] == "Block" and items[1]["location"] == "Europe"


def test_google_jobs_row_and_no_key(monkeypatch):
    job = google_jobs.row_to_job(
        {"title": "React Developer", "company_name": "Acme", "location": "Anywhere", "description": "Remote",
         "detected_extensions": {"work_from_home": True}, "apply_options": [{"link": "https://acme.io/jobs/1"}]},
        "q",
    )
    assert job and job.workplace == "remote" and job.url == "https://acme.io/jobs/1"
    import agent.discovery.jobs.google_dorks as gd

    monkeypatch.setattr(gd, "_setting", lambda name: "")
    res = google_jobs.GoogleJobsSource().fetch()
    assert res.jobs == [] and res.meta.get("skipped")


def test_tender_filters():
    assert tenders.is_software_tender("Website redesign and CMS", "", ["79000000"])
    assert tenders.is_software_tender("Events system", "", ["72000000", "45000000"])
    assert not tenders.is_software_tender("Grounds maintenance", "online portal", ["77000000", "72000000"])
    rel = {
        "id": "8b81adf1-6112-401f-b571-dd778b000000-924569", "date": "2026-12-10T00:00:00Z",
        "tender": {"title": "Web application development", "status": "active", "value": {"amount": 50000, "currency": "GBP"},
                   "tenderPeriod": {"endDate": "2099-01-01T12:00:00Z"}, "classification": {"id": "72200000"}},
        "parties": [{"name": "Some Council", "roles": ["buyer"], "contactPoint": {"email": "buy@council.gov.uk"}}],
    }
    lead = tenders.ocds_release_to_lead(rel, source="tenders_uk_cf", notice_base="https://cf/notice/")
    assert lead and lead.lead_type == "contract" and lead.url == "https://cf/notice/8b81adf1-6112-401f-b571-dd778b000000"
    big = {**rel, "tender": {**rel["tender"], "value": {"amount": 9_000_000}}}
    assert tenders.ocds_release_to_lead(big, source="tenders_uk_cf", notice_base="x") is None
    ted = {"buyer-country": ["IRL"], "notice-title": {"eng": "Ireland – IT services: software development – Portal"},
           "buyer-name": {"eng": ["Dublin City"]}, "estimated-value-lot": ["120000"], "publication-number": "1-2026",
           "deadline-receipt-tender-date-lot": ["2099-01-01+01:00"]}
    assert tenders.ted_notice_to_lead(ted)
    assert tenders.ted_notice_to_lead({**ted, "buyer-country": ["ESP"]}) is None
    assert tenders.ted_notice_to_lead({**ted, "notice-title": {"eng": "Norway – Photocopying services"}}) is None


def test_betalist_parse():
    xml = (
        '<feed><entry><published>2026-12-15T07:35:00Z</published>'
        '<link rel="alternate" href="https://betalist.com/startups/vicut?utm_campaign=x&amp;utm_medium=atom"/>'
        "<title>ViCut – Turn an idea into a documentary</title><content>x</content></entry></feed>"
    )
    it = launches.parse_betalist(xml)[0]
    assert it["name"] == "ViCut" and it["tagline"].startswith("Turn an idea")
    assert it["link"] == "https://betalist.com/startups/vicut"
    assert launches.ph_item_to_lead(it, board="BetaList").source == "launches_betalist"


def test_shopify_store_finder():
    q = shopify_stores.build_queries(day=3)
    assert len(q) == shopify_stores.SEARCHES_PER_RUN and all('"powered by shopify"' in x for x in q)
    lead = shopify_stores.result_to_lead(
        {"href": "https://www.brewco.co.uk/products/x", "title": "BrewCo - Specialty Coffee", "body": "Powered by Shopify"},
        '"powered by shopify" coffee UK',
    )
    assert lead and lead.company == "BrewCo" and lead.raw["website"] == "https://brewco.co.uk"
    assert shopify_stores.result_to_lead({"href": "https://www.shopify.com/blog", "title": "x"}, "q") is None
    assert shopify_stores.result_to_lead({"href": "https://blog.io/a", "title": "Top 10 coffee stores"}, "q") is None
