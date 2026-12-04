"""Contact-chain: hidden emails, page ordering, no looping (offline)."""

from __future__ import annotations

from agent.enrichment import contact_chain as c


def _cf(email: str, key: int = 0x5A) -> str:
    return "%02x" % key + "".join("%02x" % (ord(ch) ^ key) for ch in email)


def test_decodes_cloudflare_protected_email():
    h = _cf("tom@acme.io")
    html = f'<span class="__cf_email__" data-cfemail="{h}">[email&#160;protected]</span>'
    assert "tom@acme.io" in c._emails_from_text(c._strip_html(html))


def test_reads_at_dot_text_without_swallowing_next_word():
    txt = c._strip_html("write jobs [at] acme [dot] io. Get in touch")
    assert c._emails_from_text(txt) == ["jobs@acme.io"]


def test_sites_own_links_come_before_guesses():
    html = '<a href="/get-in-touch">Get in touch</a><a href="/blog/a">blog</a><a href="/team">Team</a>'
    urls = c._contact_page_urls("https://acme.io/", html, limit=6)
    assert urls[0] == "https://acme.io/get-in-touch"
    assert "https://acme.io/blog/a" not in urls
    assert "https://acme.io/impressum" in urls


def test_recently_tried_rows_are_skipped():
    from datetime import datetime

    tried = {"a": datetime.now().isoformat(timespec="seconds")}
    assert c._recently_tried(tried, "a")
    assert not c._recently_tried(tried, "b")
    assert not c._recently_tried({"a": "2020-01-01T00:00:00"}, "a")


def test_parallel_enrichment_updates_all_changed_rows(monkeypatch, tmp_path):
    from agent.models.opportunity import OpportunityRecord

    rows = [
        OpportunityRecord(id=f"r{i}", opportunity_type="client", company=f"C{i}", role_or_title="t",
                          company_website=f"https://c{i}.io")
        for i in range(8)
    ]

    class _Store:
        upserted: list = []

        def ensure_workbook(self): pass
        def load_all_opportunities(self): return rows
        def upsert_opportunities(self, recs, **k):
            self.upserted = list(recs)
            return {"updated": len(recs)}
        def record_source_run(self, *a, **k): pass

    def fake(rec, **k):
        rec.contact_email = f"hi@{rec.company.lower()}.io"
        return {"ok": True, "changed": True, "pages": 1}

    monkeypatch.setattr(c, "enrich_record_contact_chain", fake)
    monkeypatch.setattr(c, "_TRIED_PATH", tmp_path / "tried.json")
    store = _Store()
    out = c.run_contact_chain_enrichment(store, limit=8, workers=4)
    assert out["enriched"] == 8 and len(store.upserted) == 8
    # a second pass skips rows already tried / already having an email
    out2 = c.run_contact_chain_enrichment(store, limit=8, workers=4)
    assert out2["candidates"] == 0
