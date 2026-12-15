"""Reddit source: official API when keys are set, one clean error when not."""

import urllib.error

from leads.engine.model import SearchCriteria
from leads.engine.sources import reddit_api, reddit_forhire
from leads.engine.sources.reddit_forhire import RedditForHireSource

POST = {
    "title": "[Hiring] React developer for SaaS dashboard",
    "selftext": "Need a Next.js / React dev, remote, paid. Email me at owner@acme.io",
    "permalink": "/r/forhire/comments/abc/hiring_react/",
    "author": "acme_owner",
    "subreddit": "forhire",
    "created_utc": 1796300000,
}


def _criteria():
    return SearchCriteria() if not hasattr(SearchCriteria, "model_fields") else SearchCriteria()


def test_uses_official_api_when_keys_set(monkeypatch):
    calls = []
    monkeypatch.setattr(reddit_api, "configured", lambda: True)
    monkeypatch.setattr(
        reddit_api, "get",
        lambda path, params=None, **kw: calls.append(path) or {"data": {"children": [{"data": POST}]}},
    )
    monkeypatch.setattr(reddit_forhire, "fetch_json", lambda *a, **k: (_ for _ in ()).throw(AssertionError("anon used")))
    res = RedditForHireSource().fetch(_criteria(), subreddits=["forhire", "hiring"])
    assert calls == ["/r/forhire/new", "/r/hiring/new"]
    assert len(res.leads) == 1 and res.leads[0].source == "reddit_forhire"
    assert res.meta["reddit_api"] is True and not res.errors


def test_bad_keys_stop_after_first_call(monkeypatch):
    calls = []
    monkeypatch.setattr(reddit_api, "configured", lambda: True)

    def boom(path, params=None, **kw):
        calls.append(path)
        raise reddit_api.RedditAuthError("Reddit rejected the API keys (HTTP 401)")

    monkeypatch.setattr(reddit_api, "get", boom)
    res = RedditForHireSource().fetch(_criteria(), subreddits=["forhire", "hiring", "jobbit"])
    assert calls == ["/r/forhire/new"]
    assert any("rejected" in e for e in res.errors)


def test_no_keys_reports_setup_and_stops_on_403(monkeypatch):
    calls = []
    monkeypatch.setattr(reddit_api, "configured", lambda: False)

    def blocked(url, **kw):
        calls.append(url)
        raise urllib.error.HTTPError(url, 403, "Blocked", {}, None)

    monkeypatch.setattr(reddit_forhire, "fetch_json", blocked)
    res = RedditForHireSource().fetch(_criteria(), subreddits=["forhire", "hiring", "jobbit"])
    assert len(calls) == 1
    assert any("REDDIT_CLIENT_ID" in e for e in res.errors)


def test_credentials_read_from_env(monkeypatch):
    monkeypatch.setenv("REDDIT_CLIENT_ID", "abc")
    monkeypatch.setenv("REDDIT_CLIENT_SECRET", "xyz")
    assert reddit_api.configured()
    assert reddit_api.credentials()[:2] == ("abc", "xyz")
