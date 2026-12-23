"""Stack check for generic titles, Pinpoint / Homerun readers, Lever EU, registry tokens."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from agent.models.opportunity import OpportunityRecord  # noqa: E402
from agent.quality.screening import profile_is_web_stack, stack_verdict  # noqa: E402
from job_scraper.engine.sources.homerun import parse_feed  # noqa: E402
from job_scraper.engine.sources.lever import postings_url  # noqa: E402
from job_scraper.engine.sources.pinpoint import feed_url, job_from_row  # noqa: E402
from vendor_employer_registry import token_for  # noqa: E402

FILLER = " We are a growing team building products for customers around the world." * 4


def _rec(title: str, desc: str = "", skills: str = "") -> OpportunityRecord:
    return OpportunityRecord(
        id="t1", opportunity_type="job", company="Acme", role_or_title=title, description=desc, required_skills=skills
    )


def test_stack_in_title_passes():
    assert stack_verdict(_rec("Senior React Developer")) == "title"
    assert stack_verdict(_rec("Next.js Engineer")) == "title"


def test_generic_title_needs_stack_in_jd():
    assert stack_verdict(_rec("Software Engineer", "You will build our React frontend." + FILLER)) == "body"
    # two different weaker terms are enough
    assert stack_verdict(_rec("Software Engineer", "TypeScript and Node.js services." + FILLER)) == "body"
    # "Full Stack" title + TypeScript in the JD = two terms
    assert stack_verdict(_rec("Full Stack Engineer", "We use TypeScript everywhere." + FILLER)) == "body"


def test_generic_title_without_stack_is_missing():
    assert stack_verdict(_rec("Software Engineer, Storage", "Rust, C++ and distributed storage." + FILLER)) == "missing"
    assert stack_verdict(_rec("Senior Backend Engineer", "Java, Kotlin and Spring Boot." + FILLER)) == "missing"
    # one weak term alone is not proof (JavaScript mentioned once in a Python role)
    assert stack_verdict(_rec("Software Engineer", "Python and Django; some JavaScript." + FILLER)) == "missing"
    # Flutter "full stack" with no web stack
    assert stack_verdict(_rec("Senior Full Stack Engineer (Flutter & Backend)", "Flutter, Dart, Go." + FILLER)) == "missing"


def test_short_jd_is_unverified_not_dropped():
    assert stack_verdict(_rec("Software Engineer", "Apply now.")) == "unverified"


def test_skills_column_counts():
    assert stack_verdict(_rec("Software Engineer", "Join us." + FILLER, skills="React, Node.js")) == "body"


def test_profile_gate():
    assert profile_is_web_stack(SimpleNamespace(skills=["React.js", "Node.js"], target_titles=[], keywords=[]))
    assert not profile_is_web_stack(SimpleNamespace(skills=["Nursing"], target_titles=["Nurse"], keywords=[]))


def test_pipeline_drops_stack_missing(monkeypatch):
    from agent.quality import pipeline

    prof = SimpleNamespace(
        target_titles=["Full Stack Developer", "Software Engineer"],
        skills=["React", "Next.js", "TypeScript", "Node.js"],
        keywords=[],
        title_exclude=[],
        exclude_keywords=[],
        experience_levels=[],
        years_of_experience=5,
        employment_types=[],
        min_salary_by_currency={},
    )
    monkeypatch.setattr(pipeline, "_screening_config", lambda: {"stack_check": True})
    screen = pipeline._Screen(prof)
    assert screen.stack_check
    bad = _rec("Software Engineer", "Rust and embedded firmware." + FILLER)
    good = _rec("Software Engineer", "React and Next.js product work." + FILLER)
    assert screen.check(bad).startswith("stack_missing")
    assert screen.check(good) == ""
    monkeypatch.setattr(pipeline, "_screening_config", lambda: {"stack_check": False})
    assert pipeline._Screen(prof).check(bad) == ""


def test_pinpoint_row():
    row = {
        "id": "1",
        "title": "Frontend Engineer",
        "url": "https://acme.pinpointhq.com/en/postings/abc",
        "description": "<p>React and TypeScript</p>",
        "key_responsibilities": "<ul><li>Ship UI</li></ul>",
        "workplace_type": "remote",
        "location": {"name": "London", "city": "London", "province": "None"},
        "employment_type_text": "Permanent - Full Time",
        "compensation_visible": "True",
        "compensation_minimum": 60000,
        "compensation_maximum": 80000,
        "compensation_currency": "GBP",
        "compensation_frequency": "year",
        "deadline_at": "2027-01-15T00:00:00Z",
    }
    job = job_from_row(row, "Acme", "acme")
    assert job is not None
    assert job.workplace == "remote"
    assert job.location == "London"
    assert "React" in job.description and "Ship UI" in job.description
    assert job.salary == "60000 - 80000 GBP year"
    assert job.application_deadline == "2027-01-15"
    assert feed_url("Acme") == "https://acme.pinpointhq.com/postings.json"
    assert job_from_row({"title": "x", "url": "http://insecure"}, "A", "a") is None


def test_pinpoint_rejects_bad_slug():
    import pytest

    with pytest.raises(ValueError):
        feed_url("evil.com/x")


FEED = b"""<?xml version="1.0" encoding="UTF-8" ?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Acme</title>
  <entry>
    <author><name>Acme BV</name></author>
    <title type="text">React Developer</title>
    <link rel="alternate" type="text/html" href="https://acme.homerun.co/react-developer"></link>
    <id>job_123</id>
    <description type="html"><![CDATA[<p>Build with React and Next.js.</p>]]></description>
    <location><name>Amsterdam or Remote</name></location>
    <type><name>Full-time</name></type>
    <salary_indication>EUR 4000 to 5000 per month</salary_indication>
    <updated>2026-12-20 10:00:00</updated>
  </entry>
</feed>"""


def test_homerun_feed():
    jobs = parse_feed(FEED, "Acme", "acme")
    assert len(jobs) == 1
    j = jobs[0]
    assert j.title == "React Developer"
    assert j.company == "Acme BV"
    assert j.url == "https://acme.homerun.co/react-developer"
    assert j.published_date == "2026-12-20"
    assert "Next.js" in j.description
    assert j.salary == "EUR 4000 to 5000 per month"
    assert j.employment_type == "Full-time"


def test_lever_eu_host():
    assert postings_url("acme") == "https://api.lever.co/v0/postings/acme"
    assert postings_url("eu:acme") == "https://api.eu.lever.co/v0/postings/acme"


def test_registry_tokens():
    assert token_for({"ats": "lever", "board": "acme", "region": "eu"}) == "eu:acme"
    assert token_for({"ats": "greenhouse", "board": "acme", "region": "eu"}) == "acme"
    assert token_for({"ats": "personio", "board": "x", "careers_url": "https://acme.jobs.personio.de"}) == "acme.jobs.personio.de"
    assert token_for({"ats": "teamtailor", "board": "x", "careers_url": "https://careers.acme.com"}) == ""
    assert token_for({"ats": "ashby", "board": "a/b"}) == ""
