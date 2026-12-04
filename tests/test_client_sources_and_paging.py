"""Offline tests: new client sources, job paging, clients discover config."""

from __future__ import annotations

from agent.discovery.jobs import freehire_source
from agent.discovery.jobs.ingest import _run_freehire_packs
from leads.engine.sources import LIVE_SOURCES
from leads.engine.sources.hackernews_freelancer import comment_to_lead
from leads.engine.sources.reddit_forhire import post_to_lead


def test_new_sources_registered():
    assert "hackernews_freelancer" in LIVE_SOURCES
    assert "reddit_forhire" in LIVE_SOURCES


def test_hn_seeking_freelancer_comment_becomes_lead_with_published_email():
    c = {
        "id": 99,
        "author": "bob",
        "created_at": "2026-12-01T10:00:00Z",
        "text": "SEEKING FREELANCER | Acme Labs | Remote | React<p>Need a React dev. Email jobs@acme.io",
    }
    lead = comment_to_lead(c, thread_id="1", today="2026-12-04")
    assert lead and lead.company == "Acme Labs"
    assert ("email", "jobs@acme.io") in [(x.channel_type, x.value) for x in lead.contacts]


def test_hn_seeking_work_is_not_a_client():
    assert comment_to_lead({"id": 1, "text": "SEEKING WORK | me | React"}, thread_id="1", today="x") is None


def test_reddit_only_hiring_posts_with_stack():
    ok = {"title": "[Hiring] Next.js dev", "selftext": "Budget 3k", "permalink": "/r/forhire/x/", "author": "z"}
    assert post_to_lead(ok, today="2026-12-04") is not None
    assert post_to_lead({"title": "[For Hire] React dev", "selftext": "react"}, today="x") is None
    assert post_to_lead({"title": "[Hiring] Plumber", "selftext": "pipes", "permalink": "/r/a/"}, today="x") is None


class _Pack:
    id = "p1"
    label = "L"
    approach = "title"
    freehire_q = "react"
    freehire_extra = {"limit": 15}


def test_freehire_pack_pages_advance_and_reset(monkeypatch):
    seen_pages = []

    def fake_run(pack, *, timeout, with_description, page=1):
        seen_pages.append(page)
        return {"ok": True, "hits": 5 if page < 3 else 0, "jobs": [], "total_available": 100}

    monkeypatch.setattr("agent.discovery.jobs.ingest.run_freehire_pack", fake_run)

    class _Store:
        def record_search_query(self, **k): pass
        def record_source_run(self, *a, **k): pass

    pages: dict[str, int] = {}
    for _ in range(4):
        _run_freehire_packs(_Store(), [_Pack()], timeout=1, strategies_run=[], strategy_results={}, all_jobs=[], pack_pages=pages)
    assert seen_pages == [1, 2, 3, 1]


def test_freehire_cmd_gets_page_and_wider_limit(monkeypatch):
    captured = {}

    class _P:
        returncode = 0
        stdout = '{"results": []}'
        stderr = ""

    def fake_sub(cmd, **k):
        captured["cmd"] = cmd
        return _P()

    monkeypatch.setattr(freehire_source.subprocess, "run", fake_sub)
    monkeypatch.setattr(freehire_source, "CLI", type("C", (), {"is_file": lambda self: True})())
    monkeypatch.setattr(freehire_source, "_bun", lambda: "bun")
    monkeypatch.setattr(freehire_source, "_http_search", lambda *a, **k: {"ok": False, "error": "offline"})
    freehire_source.run_freehire_pack(_Pack(), page=3)
    cmd = captured["cmd"]
    assert cmd[cmd.index("--page") + 1] == "3"
    assert int(cmd[cmd.index("--limit") + 1]) >= 30


def test_client_signal_buyers_yes_sellers_no():
    from leads.engine.sources._client_signal import is_client_post

    assert is_client_post("Looking for a React developer to build our SaaS MVP")
    assert is_client_post("We need a Next.js freelancer for 3 months")
    assert is_client_post("Can anyone recommend a React freelancer?")
    assert not is_client_post("[For Hire] React dev")
    assert not is_client_post("I'm a freelance React developer available for hire")
    assert not is_client_post("Software engineer hiring bonus")


def test_freelancer_com_project_becomes_lead_with_budget():
    from leads.engine.sources.freelancer_com import project_to_lead

    lead = project_to_lead(
        {"id": 5, "owner_id": 9, "title": "React dashboard", "preview_description": "build a React app",
         "seo_url": "react-dash", "time_submitted": 1796300000,
         "budget": {"minimum": 100, "maximum": 300}, "currency": {"code": "USD"}}
    )
    assert lead and lead.url.endswith("/projects/react-dash") and "100-300 USD" in lead.budget_or_salary
    assert project_to_lead({"id": 6, "title": "Logo design", "preview_description": "a logo", "seo_url": "x"}) is None


def test_web_posts_x_and_linkedin_results():
    from leads.engine.sources.web_posts import build_queries, result_to_lead

    x = result_to_lead({"href": "https://x.com/acme_ceo/status/1", "title": "Acme", "body": "looking for a react developer, mail dev@acme.io"})
    assert x and x.company == "@acme_ceo (X)"
    assert ("email", "dev@acme.io") in [(c.channel_type, c.value) for c in x.contacts]
    li = result_to_lead({"href": "https://www.linkedin.com/posts/jane-doe-1234abcd_hiring-activity-1", "title": "Jane", "body": "We need a Next.js freelancer"})
    assert li and li.company == "Jane Doe (LinkedIn)"
    assert result_to_lead({"href": "https://x.com/a/status/2", "title": "t", "body": "available for hire, react"}) is None
    assert len(build_queries(1, per_run=8)) == 8


def test_craigslist_rss_parse_and_filter():
    from leads.engine.sources.craigslist_gigs import parse_rss

    rss = ('<?xml version="1.0"?><rdf:RDF xmlns="http://purl.org/rss/1.0/" xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
           'xmlns:dc="http://purl.org/dc/elements/1.1/"><item><title>Need React developer</title><link>https://x.craigslist.org/1.html</link>'
           '<description>&lt;p&gt;We need a React dev&lt;/p&gt;</description><dc:date>2026-12-03T10:00:00-08:00</dc:date></item></rdf:RDF>')
    items = parse_rss(rss)
    assert items and items[0]["link"].endswith("1.html") and items[0]["date"] == "2026-12-03"


def test_reddit_general_subs_need_clear_demand():
    ok = {"title": "Looking for a React developer for my SaaS", "selftext": "budget $3k", "permalink": "/r/startups/a/", "author": "a"}
    no = {"title": "Show: my react saas launch", "selftext": "check it out", "permalink": "/r/startups/b/", "author": "b"}
    assert post_to_lead(ok, today="2026-12-04") is not None
    assert post_to_lead(no, today="2026-12-04") is None


def test_new_sources_registered_and_craigslist_is_opt_in():
    import yaml
    from pathlib import Path

    for name in ("freelancer_com", "web_posts", "craigslist_gigs", "reddit_forhire"):
        assert name in LIVE_SOURCES
    cfg = yaml.safe_load((Path(__file__).resolve().parents[1] / "agent" / "config" / "default.yaml").read_text(encoding="utf-8"))
    assert cfg["engines"]["clients"]["sources"]["craigslist"] is False


def test_freehire_http_offset_moves_with_page(monkeypatch):
    import sys
    import types
    from urllib.parse import parse_qs, urlparse

    captured = {}

    class _Resp:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"results": [], "meta": {"total": 0}}

    class _Client:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, url, **k):
            captured["q"] = parse_qs(urlparse(url).query)
            return _Resp()

    monkeypatch.setitem(sys.modules, "httpx", types.SimpleNamespace(Client=_Client))
    freehire_source._http_search(_Pack(), timeout=5, with_description=False, page=3)
    assert int(captured["q"]["limit"][0]) >= 30
    assert int(captured["q"]["offset"][0]) == 2 * int(captured["q"]["limit"][0])


# ---------- any profession: sources follow the user's profile ----------

def _crit(roles, skills=(), looking=""):
    from leads.engine.model import SearchCriteria

    return SearchCriteria(roles=list(roles), technologies=list(skills), query_text=looking)


def test_bookkeeper_profile_gets_bookkeeping_posts_not_react():
    from leads.engine.sources._client_signal import criteria_terms, is_client_post

    terms = criteria_terms(_crit(["Bookkeeper", "Accountant"], ["QuickBooks", "Xero"]))
    assert is_client_post("Looking for a bookkeeper to clean up our QuickBooks", terms=terms)
    assert is_client_post("[Hiring] need someone for Xero reconciliation, paying $25/hr", terms=terms)
    assert not is_client_post("Looking for a React developer to build our SaaS MVP", terms=terms)
    assert not is_client_post("I'm a freelance bookkeeper available for hire", terms=terms)


def test_designer_reddit_post_matches_profile_terms():
    from leads.engine.sources._client_signal import criteria_terms

    terms = criteria_terms(_crit(["Graphic Designer"], ["Logo design", "Figma"]))
    ok = {"title": "[Hiring] Logo design for my bakery", "selftext": "budget $200", "permalink": "/r/forhire/q/", "author": "a"}
    react = {"title": "[Hiring] Next.js dev", "selftext": "Budget 3k", "permalink": "/r/forhire/x/", "author": "z"}
    assert post_to_lead(ok, today="2026-12-04", terms=terms) is not None
    assert post_to_lead(react, today="2026-12-04", terms=terms) is None


def test_reddit_picks_field_subs_from_profile():
    from leads.engine.sources.reddit_forhire import TAGGED_SUBS, subreddits_for

    subs = subreddits_for(["copywriter", "content writing"])
    assert set(TAGGED_SUBS) <= set(subs) and "HireaWriter" in subs
    assert "reactjs" not in subs


def test_web_posts_queries_use_profile_roles():
    from leads.engine.sources.web_posts import build_queries

    qs = build_queries(1, per_run=200, roles=["virtual assistant"])
    assert qs and all("virtual assistant" in q for q in qs)
    assert any(q.startswith("site:linkedin.com/posts") for q in qs)


def test_freelancer_com_uses_profile_terms():
    from leads.engine.sources.freelancer_com import project_to_lead

    p = {"id": 7, "owner_id": 1, "title": "Logo design for cafe", "preview_description": "need a logo",
         "seo_url": "logo-cafe"}
    assert project_to_lead(p, ["logo design", "graphic designer"]) is not None
    assert project_to_lead(p, ["bookkeeper"]) is None


def test_clients_planned_for_any_profession():
    from agent.profile.match import plan_engines
    from agent.profile.schema import UserProfile

    nurse = UserProfile(looking_for="Registered Nurse", target_titles=["Registered Nurse"])
    plan = plan_engines(nurse)
    assert plan["clients"] and plan["enrichment"] and plan["jobs"]
