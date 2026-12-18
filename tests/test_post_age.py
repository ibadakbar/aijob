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
