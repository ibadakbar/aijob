"""Fixes for sources that kept 0 listings: sample data, HN threads, Lever/Greenhouse modes."""

from agent.models.opportunity import OpportunityRecord
from agent.quality.pipeline import is_test_listing
from job_scraper.engine.eligibility import country_restriction, has_widening_phrase
from job_scraper.engine.sources import greenhouse, lever
from leads.engine.sources import hackernews_freelancer as hnf


def _rec(url: str, source: str = "web") -> OpportunityRecord:
    return OpportunityRecord(id="x", company="A", role_or_title="B", opportunity_type="job",
                             source_url=url, source_name=source)


def test_sample_data_never_reaches_the_sheet():
    assert is_test_listing(_rec("https://example-jobs.test/jobs/ledgerly-react"))
    assert is_test_listing(_rec("https://real.com/x", source="fixture"))
    assert not is_test_listing(_rec("https://www.testcompany.com/jobs/1"))
    assert not is_test_listing(_rec("https://jobs.lever.co/acme/1"))


def test_product_blurb_does_not_unlock_a_us_only_role():
    jd = ("Teams work together in real time from anywhere in the world. This role can be held "
          "from one of our US hubs or remotely in the United States.")
    assert not has_widening_phrase(jd)
    assert country_restriction(jd, authorized_in=["PK"]).iso == "US"
    assert country_restriction("held remotely on the East Coast of the United States", authorized_in=["PK"])
    assert has_widening_phrase("We are fully remote and hire from anywhere in the world.")


def test_hn_falls_back_to_who_is_hiring_contract_posts(monkeypatch):
    calls = []

    def fake_recent(title_re, n):
        calls.append(title_re)
        return [] if "freelancer" in title_re else ["50716606"]

    monkeypatch.setattr(hnf, "_recent_threads", fake_recent)
    assert hnf._latest_thread_ids(3) == [("50716606", "hiring")]

    contract = {"id": 1, "created_at": "2026-12-02T00:00:00Z",
                "text": "Acme | Full Stack Developer | REMOTE (worldwide) | Contract<p>React + Node."}
    fulltime = {"id": 2, "created_at": "2026-12-02T00:00:00Z",
                "text": "Beta | Senior Engineer | Onsite NYC | Full-time<p>React."}
    lead = hnf.comment_to_lead(contract, thread_id="50716606", today="2026-12-10", mode="hiring")
    assert lead and lead.company == "Acme"
    assert hnf.comment_to_lead(fulltime, thread_id="50716606", today="2026-12-10", mode="hiring") is None


def test_lever_uses_its_workplace_type(monkeypatch):
    row = {"text": "Frontend Engineer", "hostedUrl": "https://jobs.lever.co/acme/1", "workplaceType": "remote",
           "categories": {"location": "Toronto"}, "descriptionPlain": "Office culture.", "createdAt": 1796300000000}
    monkeypatch.setattr(lever, "fetch_json", lambda *a, **k: [row])
    res = lever.LeverSource().fetch(boards=[{"token": "acme", "company": "Acme"}], role_filter=False)
    assert res.jobs and res.jobs[0].workplace == "remote"


def test_greenhouse_reads_workplace_field():
    assert greenhouse._workplace_field({"metadata": [{"name": "Workplace Type", "value": "Remote"}]}) == "remote"
    assert greenhouse._workplace_field({"metadata": [{"name": "Workplace Type", "value": "On-site"}]}) == "onsite"
    assert greenhouse._workplace_field({"metadata": [{"name": "Cost Center", "value": "R&D"}]}) is None
