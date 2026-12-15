"""New lead sources: HN global posts, X hiring posts, funded startups, remote companies."""

from datetime import date

from agent.discovery.companies import remote_companies as rc
from job_scraper.engine.sources import hackernews_whoishiring as hn
from leads.engine.sources import funding_news as fn
from leads.engine.sources import web_posts as wp


# --- HN "Who is hiring?" ----------------------------------------------------------
def _hn_thread(monkeypatch, comments):
    stories = {"hits": [{"title": "Ask HN: Who is hiring? (December 2026)", "objectID": "1"}]}
    item = {"children": [{"id": i, "text": t, "created_at_i": 1796300000} for i, t in enumerate(comments)]}
    monkeypatch.setattr(hn, "fetch_json", lambda url, **k: stories if "search_by_date" in url else item)


def test_hn_global_only_keeps_worldwide_and_visa_posts(monkeypatch):
    _hn_thread(monkeypatch, [
        "Acme | Senior React Engineer | REMOTE (global) | Full-time<p>Email jobs@acme.io",
        "Beta | Backend Engineer | REMOTE (US only)<p>Must live in the US.",
        "Gamma | Platform Engineer | Berlin, ONSITE | Visa sponsorship available",
        "Delta | Designer | Remote, worldwide",
    ])
    res = hn.HackerNewsWhoIsHiringSource().fetch(role_filter=False, global_only=True, max_jobs=50)
    assert sorted(j.company for j in res.jobs) == ["Acme", "Delta", "Gamma"]
    gamma = next(j for j in res.jobs if j.company == "Gamma")
    assert gamma.workplace == "onsite"  # visa post keeps its real work mode


def test_hn_default_mode_unchanged(monkeypatch):
    _hn_thread(monkeypatch, ["Acme | Frontend Engineer | REMOTE (US only)", "Beta | Software Engineer | Onsite NYC"])
    res = hn.HackerNewsWhoIsHiringSource().fetch(max_jobs=50)
    assert [j.company for j in res.jobs] == ["Acme"]


# --- X hiring posts --------------------------------------------------------------
def test_x_company_hiring_post_kept_self_promo_dropped():
    hire = {"href": "https://x.com/acme/status/1", "title": "Acme on X", "body": "We're hiring a Full Stack Developer, remote. DM me."}
    promo = {"href": "https://x.com/dev/status/2", "title": "Dev on X", "body": "I build fast React apps. Hiring? DM me, available for work."}
    assert wp.result_to_lead(hire) is not None
    assert wp.result_to_lead(promo) is None


def test_x_searches_every_run():
    qs = wp.build_queries(5)
    assert sum(q.startswith("site:x.com") for q in qs) >= wp.X_PER_RUN and len(qs) == 16


# --- funded startups ---------------------------------------------------------------
def _item(title, content='<a href="https://agentphone.ai">AgentPhone</a> builds an AI app platform.'):
    return {"title": title, "link": "https://techcrunch.com/x", "date": "Wed, 09 Dec 2026 10:00:00 +0000", "content": content}


def test_funding_headline_becomes_client_lead_with_website():
    lead = fn.funding_item_to_lead(_item("AgentPhone raises $4.5M seed to build AI phone agents"),
                                   feed="TechCrunch", today=date(2026, 12, 15))
    assert lead and lead.company == "AgentPhone" and lead.lead_type == "client"
    assert lead.raw["website"] == "https://agentphone.ai" and "Seed" in lead.raw["round"]


def test_funding_skips_mega_rounds_funds_and_old_news():
    today = date(2026, 12, 15)
    assert fn.funding_item_to_lead(_item("Monzo raises $500M at $9B valuation"), feed="x", today=today) is None
    assert fn.funding_item_to_lead(_item("Kibo Ventures closes €150M fund"), feed="x", today=today) is None
    old = _item("Acme raises $3M seed for AI app")
    old["date"] = "Mon, 01 Sep 2026 10:00:00 +0000"
    assert fn.funding_item_to_lead(old, feed="x", today=today) is None


def test_company_name_cleanup():
    assert fn.clean_company("Dutch startup noew") == "noew"
    assert fn.clean_company("Kara, the chip-cooling startup") == "Kara"
    assert fn.clean_company("A crypto wunderkind") == ""
    assert fn.clean_company("Ex-special forces founders") == ""


# --- remote companies directory ------------------------------------------------------
MD = """---
title: "Acme Remote"
slug: acme-remote
website: https://acme.dev
region: worldwide
remote_policy: fully-remote
technologies:
  - javascript
  - react.js
---

## Company blurb

We build tools.

## How to apply

https://acme.dev/careers
"""


def test_remote_company_parsed_matched_and_recorded():
    c = rc.parse_company(MD)
    assert c["title"] == "Acme Remote" and c["apply_url"] == "https://acme.dev/careers"
    assert "react.js" in c["technologies"]
    assert rc.matches(c, {"react", "mongodb"})
    assert not rc.matches({**c, "region": "americas"}, {"react"})
    rec = rc.to_record(c)
    assert rec.opportunity_type == "company" and rec.company_website == "https://acme.dev"
