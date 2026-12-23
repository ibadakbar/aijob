from datetime import date

from agent.models.opportunity import OpportunityRecord
from agent.quality import client_focus as cf
from leads.engine.sources import _post_age as pa

TODAY = date(2026, 12, 17)


def test_relative_dates_in_snippets():
    assert pa.date_from_text("15 hours ago · Looking for a web developer", TODAY) == TODAY
    assert pa.date_from_text("1 day ago · need a shopify developer", TODAY) == date(2026, 12, 16)
    assert pa.date_from_text("3 days ago - need help", TODAY) == date(2026, 12, 14)
    assert pa.date_from_text("2 weeks ago", TODAY) == date(2026, 12, 3)
    assert pa.date_from_text("an hour ago", TODAY) == TODAY
    assert pa.date_from_text("Yesterday: need a website", TODAY) == date(2026, 12, 16)
    assert pa.date_from_text("vor 2 Tagen · Webdesigner gesucht", TODAY) == date(2026, 12, 15)
    assert pa.date_from_text("vor 1 Monat", TODAY) == date(2026, 11, 17)


def test_absolute_dates_in_snippets():
    assert pa.date_from_text("Nov 17, 2026 · Elektriker gesucht", TODAY) == date(2026, 11, 17)
    assert pa.date_from_text("16 Dec 2026 - need a developer", TODAY) == date(2026, 12, 16)
    assert pa.date_from_text("17. Dezember 2026 Shopify Hilfe", TODAY) == date(2026, 12, 17)
    assert pa.date_from_text("posted 2026-12-15", TODAY) == date(2026, 12, 15)
    assert pa.date_from_text("Welcome to the group for Shopify owners", TODAY) is None


def test_dates_from_post_ids():
    # X snowflake: 1600000000000000000 -> 2022-12-06
    assert pa.date_from_url("https://x.com/someone/status/1600000000000000000") == date(2022, 12, 6)
    li = "https://www.linkedin.com/posts/jane-doe_hiring-activity-7123456789012345678-AbCd"
    assert pa.date_from_url(li) == date(2023, 10, 26)
    assert pa.date_from_url("https://www.facebook.com/groups/123/posts/456") is None


def test_is_fresh():
    assert pa.is_fresh("2026-12-17", days=2, today=TODAY)
    assert pa.is_fresh("2026-12-15", days=2, today=TODAY)
    assert not pa.is_fresh("2026-12-14", days=2, today=TODAY)
    assert not pa.is_fresh("", days=2, today=TODAY)
    assert not pa.is_fresh(None, days=2, today=TODAY)
    assert pa.is_post_source("web_posts_facebook")
    assert pa.is_post_source("reddit_forhire")
    assert not pa.is_post_source("remoteok")


def _post(**kw):
    base = dict(
        id="p1",
        opportunity_type="client",
        company="Someone (Facebook group)",
        role_or_title="Need a shopify developer for my store",
        source_name="web_posts_facebook",
        source_url="https://www.facebook.com/groups/1/posts/2",
        intent_classification="EXPLICIT_DEMAND",
        status="new",
        posted_date="2026-12-16",
        discovered_date="2026-12-16 10:00",
    )
    base.update(kw)
    return OpportunityRecord(**base)


def test_shortlist_ignores_old_public_posts():
    assert cf.buying_signal(_post(), today=TODAY)[0] == "asked"
    assert cf.buying_signal(_post(posted_date="2026-12-01"), today=TODAY)[0] == ""
    assert cf.buying_signal(_post(posted_date=""), today=TODAY)[0] == ""


def test_fresh_posts_newest_first():
    rows = [
        _post(id="a", posted_date="2026-12-15"),
        _post(id="b", posted_date="2026-12-17"),
        _post(id="c", posted_date="2026-12-01"),
        _post(id="d", posted_date=""),
        _post(id="e", status="contacted"),
        _post(id="f", source_name="remoteok"),
    ]
    assert [r.id for r in cf.fresh_posts(rows, today=TODAY)] == ["b", "a"]


def test_web_posts_drops_old_and_undated(monkeypatch):
    from leads.engine.model import SearchCriteria
    from leads.engine.sources import web_posts

    rows = [
        {"href": "https://www.facebook.com/groups/1/posts/10", "title": "Need a shopify developer",
         "body": f"{(date.today()).strftime('%b %d, %Y')} · Looking for a shopify developer for my store"},
        {"href": "https://www.facebook.com/groups/1/posts/11", "title": "Need a shopify developer",
         "body": "Nov 17, 2020 · Looking for a shopify developer for my online store"},
        {"href": "https://www.facebook.com/groups/1/posts/12", "title": "Need a shopify developer",
         "body": "Looking for a shopify developer to fix my store theme"},
    ]
    seen = {}

    def fake_search(q, num=8, timelimit="m"):
        seen["timelimit"] = timelimit
        return rows

    monkeypatch.setattr("agent.discovery.jobs.google_dorks._search_ddgs", fake_search)
    res = web_posts.WebPostsSource().fetch(SearchCriteria(), queries=["q"])
    assert seen["timelimit"] == "d"
    assert [lead.url for lead in res.leads] == [rows[0]["href"]]
    assert res.leads[0].published_date == date.today().isoformat()
    assert res.meta["dropped_old"] == 1 and res.meta["dropped_undated"] == 1


def test_x_noise_filter():
    from leads.engine.sources.web_posts import result_to_lead, x_noise_reason

    ok = [
        ("https://x.com/acme/status/1", 'Emmy on X: "I need a Shopify developer Budget $15-$20', "I need a Shopify developer, budget $20"),
        ("https://x.com/sharon/status/2", 'sharon on X: "My agency is hiring frontend developers', "My agency is hiring frontend developers, remote"),
        ("https://x.com/lw/status/3", 'LightWitch on X: "LightWitch is looking for a Web Developer', "LightWitch is looking for a web developer"),
        ("https://x.com/hi/status/15", 'Kim on X: "Hi everyone, I need a React developer', "Hi everyone, I need a React developer for my SaaS"),
    ]
    for url, title, body in ok:
        assert x_noise_reason(url, title, body) == "", title
    bad = {
        "https://x.com/talha/with_replies": ("Replies by Talha (@talha) / X", "looking for a react developer"),
        "https://x.com/edinson/article/9": ("We're hiring! 42 Remote Roles", "react"),
        "https://x.com/anky/status/4": ('Anky on X: "@Emmy I am freelance Shopify Developer', "@Emmy I am freelance Shopify Developer"),
        "https://x.com/rc/status/5": ('Remote Code & Design Jobs on X: "HIRING: Frontend Developer', "frontend developer remote"),
        "https://x.com/sam/status/6": ('The Samurai Recruiter on X: "Urgent', "react developer needed"),
        "https://x.com/bml/status/7": ('DEV BML on X: "Hiring Alert ! Buffer Is Hiring a Lead', "react engineer"),
        "https://x.com/x1/status/8": ('Dev on X: "Stripe is hiring a frontend engineer', "Stripe is hiring a frontend engineer, apply"),
        "https://x.com/r/status/9": ('ratte on X: "I\'m looking for a full-time job Full-stack dev', "I'm looking for a full-time job, React"),
        "https://x.com/m/status/10": ('Minister on X: "We are hiring remote data analysts', "We are hiring remote data analysts"),
        "https://x.com/ai/status/12": ('ai.dev on X: "Hiring: Full-Stack AI Engineer | ₹10–20 LPA', "React, Node"),
        "https://x.com/st/status/13": ('Stefan on X: "Hi, documenting your journey to $1M', "Looking for a developer to build a react app"),
        "https://x.com/in/status/14": ('Acme on X: "Hiring React developer in Bangalore', "React developer, Bangalore office"),
        "https://x.com/lw/status/11": ('LightWitch on X: "The opening is now closed!', "The opening is now closed! web developer"),
    }
    for url, (title, body) in bad.items():
        assert x_noise_reason(url, title, body), title
        assert result_to_lead({"href": url, "title": title, "body": body}) is None, title
