"""Regional boards, time-zone hiring, Get on Board, Gulf visa sweep, non-English clients."""

from __future__ import annotations

import sys
import types

import pytest

from agent.discovery.jobs.google_dorks import (
    _hit_from_result,
    _listing_page,
    build_dork_pool,
    free_engine_query,
    regional_dorks,
    timezone_dorks,
)
from job_scraper.engine.path_filter import remote_international
from job_scraper.engine.sources.getonboard import item_to_job, keep
from job_scraper.engine.sponsorship import classify_sponsorship
from leads.engine.sources.reddit_forhire import post_to_lead
from leads.engine.sources.web_posts import build_queries, foreign_buyer_lang, result_to_lead


class _Profile:
    target_titles = ["Full Stack Developer", "React Developer", "Next.js Developer", "Frontend Engineer"]
    looking_for = ""


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Remote (APAC)", True),
        ("EMEA - remote", True),
        ("must work in an Asia timezone", True),
        ("overlap GMT+5 +/- 3 hours", True),
        ("UTC+05:00 preferred", True),
        ("IST UTC+5:30 only", False),
        ("Nepal UTC+5:45", False),
        ("UTC+10 Sydney", False),
        ("office in Europe", False),
    ],
)
def test_timezone_hiring_counts_as_remote_international(text, expected):
    assert remote_international(text) is expected


@pytest.mark.parametrize(
    "text",
    [
        "Visa and accommodation will be provided",
        "Employment visa provided by the company",
        "482 visa sponsorship available for the right candidate",
        "Employment Pass sponsorship for successful applicants",
    ],
)
def test_gulf_au_sg_visa_wording_is_verified(text):
    assert classify_sponsorship(text, source_url="u").classification == "verified_in_listing"


def test_pool_has_regional_and_timezone_dorks():
    pool = build_dork_pool(_Profile())
    for site in ("bayt.com", "gulftalent.com", "naukrigulf.com", "nodeflair.com", "rozee.pk", "seek.com.au", "seek.co.nz"):
        assert any(f"site:{site} " in d for d in pool), site
    assert sum("GMT+5" in d for d in pool) == 4
    assert len(regional_dorks([])) == 0 and len(timezone_dorks(['"A"'])) == 2


def test_free_engine_query_shortens_regional_and_timezone_clauses():
    pool = build_dork_pool(_Profile())
    bayt = next(d for d in pool if "bayt.com" in d)
    assert free_engine_query(bayt).endswith(") visa")
    rozee = next(d for d in pool if "rozee.pk" in d)
    assert "Karachi" not in free_engine_query(rozee)
    tz = next(d for d in pool if "GMT+5" in d)
    assert free_engine_query(tz).endswith('remote (APAC OR EMEA OR "GMT+5")')


@pytest.mark.parametrize(
    "url,title,listing",
    [
        ("https://www.rozee.pk/job/jsearch/q/Full+Stack+Developer/stype/title", "Full Stack Developer jobs in Pakistan", True),
        ("https://sg.linkedin.com/jobs/remote-laravel-jobs", "Remote Laravel Jobs in Singapore (81 Open Roles)", True),
        ("https://www.linkedin.com/jobs/view/full-stack-at-acme-4501234", "Full Stack Engineer at Acme", False),
        ("https://www.rozee.pk/acme-react-developer-jobs-1673322", "React Developer - Acme", False),
    ],
)
def test_listing_pages_are_not_jobs(url, title, listing):
    assert _listing_page(url, title) is listing


def test_hit_location_from_regional_host_and_india_linkedin_dropped():
    hit = _hit_from_result(
        {"href": "https://www.seek.com.au/job/81234567", "title": "React Developer - Acme", "body": "visa sponsorship available"},
        dork="site:seek.com.au react",
        backend="ddgs",
    )
    assert hit and hit["location"] == "Australia"
    assert (
        _hit_from_result(
            {"href": "https://in.linkedin.com/jobs/view/dev-at-acme-4501234567", "title": "Dev at Acme", "body": ""},
            dork="site:linkedin.com/jobs dev",
            backend="ddgs",
        )
        is None
    )


def _gob(**attrs):
    base = {
        "title": "Full-Stack Engineer",
        "description": "<p>Build React and Node features.</p>",
        "remote_modality": "fully_remote",
        "lang": "en",
        "published_at": 1797279492,
        "company": {"data": {"attributes": {"name": "Pyxl"}}},
    }
    base.update(attrs)
    return {"id": "fs-pyxl", "attributes": base, "links": {"public_url": "https://www.getonbrd.com/jobs/fs-pyxl"}}


def test_getonboard_keep_rules():
    assert keep(_gob()["attributes"]) == (True, "")
    assert keep(_gob(remote_modality="remote_local")["attributes"])[1] == "not_fully_remote"
    assert keep(_gob(lang="es")["attributes"])[1] == "not_english"
    assert keep(_gob(title="Senior Full-Stack Engineer (LATAM)")["attributes"])[1] == "latam_only"


def test_getonboard_item_to_job():
    job = item_to_job(_gob())
    assert job.company == "Pyxl" and job.workplace == "remote" and job.source == "getonboard"
    assert job.published_date and remote_international(job.description)


def test_foreign_buyer_detection():
    assert foreign_buyer_lang("Busco desarrollador React para un proyecto SaaS") == "es"
    assert foreign_buyer_lang("Procuro desenvolvedor freelancer para app") == "pt"
    assert foreign_buyer_lang("Freelancer gesucht: Next.js Shop") == "de"
    assert foreign_buyer_lang("Nous recherchons un développeur React freelance") == "fr"
    assert foreign_buyer_lang("Wij zoeken een freelance developer") == "nl"
    assert foreign_buyer_lang("Soy desarrollador React, disponible para proyectos") == ""
    assert foreign_buyer_lang("Looking for a coffee shop") == ""


def test_foreign_queries_rotate_into_web_posts():
    langs_seen = set()
    for day in range(10):
        for q in build_queries(day_ordinal=day):
            for word, lang in (("busco", "es"), ("necesito", "es"), ("procuro", "pt"), ("preciso", "pt"),
                               ("suche", "de"), ("gesucht", "de"), ("recherche", "fr"), ("cherche", "fr"), ("zoek", "nl")):
                if word in q:
                    langs_seen.add(lang)
    assert langs_seen == {"es", "pt", "de", "fr", "nl"}


def test_foreign_post_lead_is_labelled():
    lead = result_to_lead(
        {"href": "https://x.com/acme/status/1", "title": "Busco desarrollador React", "body": "Necesitamos un programador freelance, inglés ok"}
    )
    assert lead.source == "web_posts_x_es"
    assert "Spanish" in " ".join(lead.risks if isinstance(lead.risks, list) else [lead.risks])


def test_reddit_foreign_post():
    lead = post_to_lead(
        {
            "title": "Procuro desenvolvedor React para SaaS",
            "selftext": "Preciso de um dev freelancer para um app web em Next.js",
            "permalink": "/r/brdev/comments/x/",
            "author": "a",
            "subreddit": "brdev",
        },
        today="2026-12-15",
    )
    assert lead.raw["language"] == "pt" and any("Portuguese" in r for r in lead.risks)
    assert post_to_lead(
        {"title": "Sou desenvolvedor React disponível", "selftext": "react web app", "permalink": "/r/brdev/comments/y/", "author": "b"},
        today="2026-12-15",
    ) is None


def test_jobspy_gulf_sweep(monkeypatch):
    calls = []

    def fake_scrape(**kw):
        calls.append(kw)
        return None

    monkeypatch.setitem(sys.modules, "jobspy", types.SimpleNamespace(scrape_jobs=fake_scrape))
    from job_scraper.engine.sources.jobspy_boards import GULF_COUNTRIES, JobSpyBoardsSource

    JobSpyBoardsSource().fetch(pakistan=False, worldwide_countries=["USA"], queries=["q"], max_jobs=10)
    gulf = [c for c in calls if c["country_indeed"] in GULF_COUNTRIES]
    assert [c["country_indeed"] for c in gulf] == GULF_COUNTRIES
    assert all(c["is_remote"] is False and "visa provided" in c["search_term"] for c in gulf)
    calls.clear()
    JobSpyBoardsSource().fetch(pakistan=False, gulf=False, worldwide_countries=["USA"], queries=["q"], max_jobs=10)
    assert not any(c["country_indeed"] in GULF_COUNTRIES for c in calls)
