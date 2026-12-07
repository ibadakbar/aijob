"""Tests for the career-ops gap work: eligibility, location, screening, fit,
registry sweep, liveness URL parsing, UK sponsor register and learning loop.
All offline: no network calls."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from agent.models.opportunity import OpportunityRecord
from agent.quality.screening import (
    FilterAudit,
    TitleFilter,
    classify_tier,
    required_years,
)
from agent.scoring.fit import band_for, fit_score
from job_scraper.engine.eligibility import (
    attendance_requirement,
    country_restriction,
    visa_refusal,
)
from job_scraper.engine.location import canonical_country


# ---------------------------------------------------------------- eligibility


@pytest.mark.parametrize(
    "text",
    [
        "Candidates must be based in the United States.",
        "This role is open to candidates located in Canada only.",
        "Remote (US only).",
        "You must have the right to work in the UK.",
    ],
)
def test_country_lock_found(text: str) -> None:
    assert country_restriction(text, authorized_in=["Pakistan"]) is not None


@pytest.mark.parametrize(
    "text",
    [
        "We hire from anywhere in the world.",
        "You need the right to work in a fast-paced team.",
        "Great team, React and TypeScript.",
    ],
)
def test_no_country_lock(text: str) -> None:
    assert country_restriction(text, authorized_in=["Pakistan"]) is None


def test_lock_to_authorised_country_is_fine() -> None:
    assert country_restriction("Must be based in Pakistan.", authorized_in=["Pakistan"]) is None


def test_visa_refusal_and_attendance() -> None:
    assert visa_refusal("Unfortunately we are unable to sponsor visas for this role.")
    assert not visa_refusal("We offer visa sponsorship and relocation.")
    assert attendance_requirement("You will work 3 days a week in our London office.")


# ---------------------------------------------------------------- location


def test_canonical_country() -> None:
    assert canonical_country("de,nl,fr,es,it", "") == "Multiple"
    assert canonical_country("AD", "") == "Multiple"
    assert canonical_country("US", "") == "United States"


# ---------------------------------------------------------------- screening


def test_tier_and_years() -> None:
    assert classify_tier("Senior React Engineer") == "senior"
    assert classify_tier("Frontend Developer") == "mid"
    assert required_years("You have 5+ years of professional experience with React.") == 5
    assert required_years("3-5 years experience; 8 years preferred experience nice to have") == 3
    assert required_years("No years mentioned") is None


def _prof(**kw):
    base = dict(
        target_titles=["Frontend Engineer", "Full Stack Developer"],
        keywords=["React"],
        skills=["React", "TypeScript", "Next.js", "Node.js"],
        title_exclude=["Data Scientist", "soft:Java"],
        exclude_keywords=[],
        experience_levels=["mid", "senior"],
        years_of_experience=5,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def test_title_filter() -> None:
    tf = TitleFilter.from_profile(_prof())
    assert tf.verdict("Senior Frontend Engineer")[0]
    assert not tf.verdict("Data Scientist")[0]
    # soft negative rescued by the core stack
    ok, why, _ = tf.verdict("Java + React Full Stack Developer")
    assert ok and "mixed" in why


def test_filter_audit_keeps_unmatched(tmp_path) -> None:
    a = FilterAudit()
    a.drop("title_no_positive_match", "Platform Engineer")
    a.drop("title_no_positive_match", "Platform Engineer")
    p = tmp_path / "audit.json"
    a.save(p)
    data = json.loads(p.read_text(encoding="utf-8"))
    assert data["unmatched_titles"]["platform engineer"] == 2


# ---------------------------------------------------------------- fit


def test_bands() -> None:
    assert band_for(4.6) == ("Strong apply", "A")
    assert band_for(4.0) == ("Apply", "B")
    assert band_for(3.2) == ("Maybe", "C")
    assert band_for(2.0) == ("Skip", "Low")


def _rec(**kw) -> OpportunityRecord:
    base = dict(
        id="x",
        opportunity_type="job",
        company="Acme",
        role_or_title="Senior React Developer",
        description="Fully remote, hire anywhere. React, TypeScript, Next.js, Node.js. " * 5,
        path="A",
        posted_date="",
    )
    base.update(kw)
    return OpportunityRecord(**base)


def test_fit_prefers_stack_title_and_penalises_flags() -> None:
    prof = _prof()
    good = fit_score(_rec(), prof)
    weak = fit_score(_rec(role_or_title="Account Manager", path="C"), prof)
    assert good.score > weak.score
    flagged = fit_score(_rec(notes="repost=2 other listing(s) in 90d; mixed_stack=java"), prof)
    assert flagged.score < good.score
    assert "repost" in flagged.flags


def test_fit_uk_register_bonus() -> None:
    prof = _prof()
    base = fit_score(_rec(), prof).score
    bonus = fit_score(_rec(notes="uk_sponsor_register=yes"), prof).score
    assert bonus >= base


# ---------------------------------------------------------------- registry


def test_registry_loads_and_interleaves() -> None:
    from job_scraper.engine.registry import load_registry

    boards = load_registry({"greenhouse": [{"token": "mycurated", "company": "Curated"}]})
    assert len(boards) > 20000
    assert boards[0].ats == "greenhouse" and boards[0].token == "mycurated"
    # round robin: first eight boards come from eight different ATS
    assert len({b.ats for b in boards[:8]}) == 8
    assert len({b.key for b in boards}) == len(boards)


def test_registry_sweep_rotation_and_memory(tmp_path, monkeypatch) -> None:
    from job_scraper.engine import registry
    from job_scraper.engine.model import NormalizedJob
    from job_scraper.engine.sources.base import FetchResult

    fake = [registry.Board("greenhouse", f"b{i}", f"Co{i}") for i in range(6)]
    monkeypatch.setattr(registry, "load_registry", lambda curated=None: fake)

    class Adapter:
        def fetch(self, **kw):
            tok = kw["boards"][0]["token"]
            if tok == "b0":
                return FetchResult(jobs=[], errors=["greenhouse/b0: HTTP Error 404: Not Found"])
            if tok == "b1":
                job = NormalizedJob(
                    title="React Developer",
                    company="Co1",
                    url="https://x/1",
                    source="greenhouse",
                    workplace="remote",
                    description="Work from anywhere in the world",
                )
                return FetchResult(jobs=[job])
            return FetchResult(jobs=[])

    monkeypatch.setitem(registry.LIVE_SOURCES, "greenhouse", Adapter)
    state = tmp_path / "state.json"
    r = registry.sweep(state_path=state, boards_per_cycle=3, workers=2, gap=0, path_ab_only=False)
    assert r["meta"]["boards_read"] == 3
    assert r["meta"]["dead"] == 1 and r["meta"]["hit"] == 1
    assert len(r["jobs"]) == 1
    s = json.loads(state.read_text(encoding="utf-8"))
    assert s["cursor"] == 3
    assert s["boards"]["greenhouse:b0"]["s"] == "dead"
    # second run starts where the first stopped
    r2 = registry.sweep(state_path=state, boards_per_cycle=3, workers=2, gap=0, path_ab_only=False)
    assert r2["meta"]["boards_read"] == 3
    # third run wraps; dead/empty boards are skipped until their recheck
    r3 = registry.sweep(state_path=state, boards_per_cycle=6, workers=2, gap=0, path_ab_only=False)
    assert r3["meta"]["boards_read"] == 1  # only the hit board b1 is due again


def test_registry_title_prefilter(tmp_path, monkeypatch) -> None:
    from job_scraper.engine import registry
    from job_scraper.engine.model import NormalizedJob
    from job_scraper.engine.sources.base import FetchResult

    monkeypatch.setattr(registry, "load_registry", lambda curated=None: [registry.Board("ashby", "a", "A")])

    class Adapter:
        def fetch(self, **kw):
            mk = lambda t: NormalizedJob(title=t, company="A", url=f"https://x/{t}", source="ashby")  # noqa: E731
            return FetchResult(jobs=[mk("React Developer"), mk("Data Scientist")])

    monkeypatch.setitem(registry.LIVE_SOURCES, "ashby", Adapter)
    r = registry.sweep(
        state_path=tmp_path / "s.json",
        boards_per_cycle=1,
        gap=0,
        path_ab_only=False,
        title_ok=lambda t: "React" in t,
    )
    assert [j["title"] for j in r["jobs"]] == ["React Developer"]
    assert r["meta"]["title_dropped"] == 1


# ---------------------------------------------------------------- liveness


def test_liveness_url_parsers() -> None:
    from job_scraper.engine import liveness as lv

    assert lv._gh("https://boards.greenhouse.io/stripe/jobs/12345") == ("stripe", "12345")
    assert lv._lever("https://jobs.lever.co/acme/0b5f4f2a-1111-2222-3333-444455556666") == (
        "acme",
        "0b5f4f2a-1111-2222-3333-444455556666",
    )
    assert lv._ashby("https://jobs.ashbyhq.com/notion/0b5f4f2a-1111-2222-3333-444455556666")
    assert lv._workable("https://apply.workable.com/huggingface/j/ABC1234567/") == ("huggingface", "ABC1234567")
    assert lv.check("not a url").status == "unknown"


def test_liveness_closed_wording(monkeypatch) -> None:
    from job_scraper.engine import liveness as lv

    monkeypatch.setattr(lv, "_api_check", lambda url: None)
    monkeypatch.setattr(lv, "fetch_status", lambda url: (200, "Sorry, this job is no longer available."))
    assert lv.check("https://example.com/job/1").status == "closed"
    monkeypatch.setattr(lv, "fetch_status", lambda url: (429, ""))
    assert lv.check("https://example.com/job/1").status == "unknown"
    monkeypatch.setattr(lv, "fetch_status", lambda url: (404, ""))
    assert lv.check("https://example.com/job/1").status == "closed"


# ---------------------------------------------------------------- UK register


def test_uk_register_exact_match_only() -> None:
    from job_scraper.engine.uk_sponsors import _core, _fold, company_on_uk_register

    names = frozenset({_fold("Monzo Bank Limited"), _core("Monzo Bank Limited"), _fold("Wise Payments Ltd")})
    assert company_on_uk_register("Monzo Bank", names)
    assert company_on_uk_register("Monzo Bank Ltd", names)
    assert not company_on_uk_register("Monzonite Labs", names)
    assert not company_on_uk_register("", names)


# ---------------------------------------------------------------- learning loop


def test_calibrate_verdict() -> None:
    from agent.quality.learn import calibrate

    rows = []
    for i in range(10):
        rows.append(_rec(id=f"a{i}", grade="A", status="applied" if i < 8 else "skipped"))
        rows.append(_rec(id=f"c{i}", grade="C", status="applied" if i < 2 else "skipped"))
    store = SimpleNamespace(load_all_opportunities=lambda: rows)
    out = calibrate(store)
    assert out["bands"]["Strong apply"]["acted_on_rate"] == 0.8
    assert out["bands"]["Maybe"]["acted_on_rate"] == 0.2
    assert out["verdict"].startswith("score ranks well")
