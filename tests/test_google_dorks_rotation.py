"""Dork pool rotation, SerpAPI budget, free-engine fallback, and leads_store skip."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from agent.discovery.jobs import google_dorks as gd


def _profile():
    return SimpleNamespace(
        looking_for="Full Stack Developer",
        target_titles=["Full Stack Developer", "Frontend Engineer", "React Developer", "Software Engineer"],
        markets=["Germany"],
        skills=["React", "TypeScript"],
    )


def test_pool_has_quoted_title_groups_and_sites():
    pool = gd.build_dork_pool(_profile())
    assert pool, "pool should not be empty"
    assert len(pool) == len(set(pool))
    assert any("site:linkedin.com/jobs" in d for d in pool)
    assert any('"Full Stack Developer"' in d for d in pool)
    assert all(d.count("(") == d.count(")") for d in pool)


def test_pick_dorks_rotates_through_pool():
    pool = [f"q{i}" for i in range(20)]
    first = gd.pick_dorks(pool, 0, 8)
    second = gd.pick_dorks(pool, 1, 8)
    assert first == pool[:8]
    assert second == pool[8:16]
    assert set(first).isdisjoint(second)
    assert gd.pick_dorks([], 3, 8) == []
    assert gd.pick_dorks(pool[:3], 5, 8) == pool[:3] or len(gd.pick_dorks(pool[:3], 5, 8)) == 3


def test_free_engine_query_drops_long_mobility_clause():
    pool = gd.build_dork_pool(_profile())
    long_one = next(d for d in pool if "visa sponsorship" in d)
    short = gd.free_engine_query(long_one)
    assert "visa sponsorship" not in short
    assert "remote" in short
    assert "site:" in short


def test_serpapi_budget_and_exhaustion(tmp_path, monkeypatch):
    monkeypatch.setattr(gd, "_usage_path", lambda: tmp_path / "serpapi_usage.json")
    monkeypatch.setattr(gd, "_setting", lambda name: {"SERPAPI_KEY": "k", "SERPAPI_MONTHLY_LIMIT": "3"}.get(name, ""))
    assert gd.serpapi_left() == 3
    gd._serpapi_count()
    assert gd.serpapi_left() == 2
    gd._serpapi_count(exhausted=True)  # 401/429 → month marked used up
    assert gd.serpapi_left() == 0


def test_no_key_means_no_serpapi(tmp_path, monkeypatch):
    monkeypatch.setattr(gd, "_usage_path", lambda: tmp_path / "serpapi_usage.json")
    monkeypatch.setattr(gd, "_setting", lambda name: "")
    assert gd.serpapi_left() == 0


def test_search_dork_falls_back_to_free_engines(tmp_path, monkeypatch):
    monkeypatch.setattr(gd, "_usage_path", lambda: tmp_path / "serpapi_usage.json")
    monkeypatch.setattr(gd, "_setting", lambda name: "")
    called = {}

    def fake_ddgs(q, num=8):
        called["q"] = q
        return [{"title": "Senior Full Stack Engineer at Acme - LinkedIn", "url": "https://www.linkedin.com/jobs/view/senior-full-stack-engineer-at-acme-1234567890", "snippet": "Remote"}]

    monkeypatch.setattr(gd, "_search_ddgs", fake_ddgs)
    monkeypatch.setattr(gd, "_search_serpapi", lambda *a, **k: pytest.fail("serpapi must not run without a key"))
    rows, backend = gd.search_dork('site:linkedin.com/jobs ("Full Stack Developer") remote', num=8, prefer="serpapi")
    assert rows and backend == "ddgs"
    assert called["q"].startswith("site:linkedin.com/jobs")


def test_company_from_linkedin_url():
    assert gd._guess_company("Remote Full Stack Engineer - LinkedIn",
                             "https://www.linkedin.com/jobs/view/remote-full-stack-engineer-at-sotalent-4012345678") == "Sotalent"
    assert gd._guess_company("Engineer - Remote", "https://example.org/x") != "Remote"


def test_leads_store_skips_unchanged(tmp_path, monkeypatch):
    from agent.discovery.clients import ingest as ci

    store_file = tmp_path / "leads_store.json"
    store_file.write_text(json.dumps({"leads": {"a": {"id": "a", "company": "Acme", "title": "Dev"}}}), encoding="utf-8")
    monkeypatch.setattr(ci, "LEADS_STORE", store_file)

    calls = []

    class FakeStore:
        path = tmp_path / "opportunities.xlsx"

        def ensure_workbook(self):
            pass

        def load_all_opportunities(self):
            return []

        def upsert_opportunities(self, recs, history_summary=""):
            calls.append(len(recs))
            return {"added": len(recs), "updated": 0}

        def record_source_run(self, *a, **k):
            pass

    gated = SimpleNamespace(kept=[], dropped=[], stats={})
    monkeypatch.setattr(ci, "apply_quality_gates", lambda recs, **k: SimpleNamespace(kept=recs, dropped=[], stats={}))

    first = ci.ingest_leads_store(FakeStore())
    assert first["ok"] and first["fetched"] == 1
    second = ci.ingest_leads_store(FakeStore())
    assert second["fetched"] == 0 and second["skipped_unchanged"] == 1
    assert calls == [1]

    store_file.write_text(json.dumps({"leads": {"a": {"id": "a", "company": "Acme", "title": "Senior Dev"}}}), encoding="utf-8")
    third = ci.ingest_leads_store(FakeStore())
    assert third["fetched"] == 1
    assert ci.ingest_leads_store(FakeStore(), force=True)["fetched"] == 1
    del gated
