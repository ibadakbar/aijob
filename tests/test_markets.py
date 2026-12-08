"""Supported-market list (job_scraper/engine/markets.py) and country detection."""

from __future__ import annotations

from job_scraper.engine.markets import (
    INDEED_COUNTRIES,
    SUPPORTED_MARKET_NAMES,
    TARGET_ISO,
    country_code,
    is_target,
)
from job_scraper.engine.normalize import TARGET_COUNTRIES, detect_country

EXPECTED = {
    "DE", "NL", "GB", "IE", "CH", "SE", "NO", "FI", "LU", "AT", "PL", "EE", "PT",
    "ES", "IT", "US", "CA", "AU", "NZ", "AE", "SA", "QA", "BH", "KW", "SG",
}


def test_exact_supported_country_set():
    assert set(TARGET_ISO) == EXPECTED
    assert set(TARGET_COUNTRIES) == EXPECTED
    assert "Europe (Remote)" in SUPPORTED_MARKET_NAMES
    assert "EMEA (Remote)" in SUPPORTED_MARKET_NAMES


def test_dropped_markets_not_targets():
    for name in ("Pakistan", "Denmark", "Belgium", "Czechia", "France", "India"):
        assert not is_target(name), name


def test_indeed_hosts_cover_all_but_estonia():
    assert "Estonia" not in INDEED_COUNTRIES
    assert len(INDEED_COUNTRIES) == len(EXPECTED) - 1


def test_country_code_aliases():
    assert country_code("United Arab Emirates") == "AE"
    assert country_code("uk") == "GB"
    assert country_code("Czech Republic") == "CZ"
    assert country_code("Kuwait") == "KW"


def test_detect_country():
    assert detect_country("Warsaw, Poland") == "PL"
    assert detect_country("Lisbon") == "PT"
    assert detect_country("Manama") == "BH"
    assert detect_country("Belfast, Northern Ireland") == "GB"
    # Non-target in location is recognised (so the gate can drop it) and beats
    # a target mentioned only in the description.
    assert detect_country("Paris, France", "We also have a Berlin office") == "FR"
    # Word boundaries: Indianapolis is not India, Ukraine is not UK.
    assert detect_country("Indianapolis") is None
    assert detect_country("Kyiv, Ukraine") == "UA"
    assert detect_country("Remote - Europe") is None


def _rec(**kw):
    from agent.models.opportunity import OpportunityRecord

    base = dict(id="g", opportunity_type="job", company="C", role_or_title="React Engineer", remote_type="remote")
    base.update(kw)
    return OpportunityRecord(**base)


def test_brazil_blocked_even_when_remote():
    from agent.quality.geo_gate import geo_drop_reason

    assert geo_drop_reason(_rec(location="São Paulo, São Paulo, Brazil")) == "blocked_geo_brazil"
    assert geo_drop_reason(_rec(location="Brazil, Argentina, Chile, Colombia, Mexico")) == "blocked_geo_brazil"
    assert geo_drop_reason(_rec(country="BR", location="Remote")) == "blocked_geo_brazil"


def test_brazil_kept_when_supported_market_or_worldwide_listed():
    from agent.quality.geo_gate import geo_drop_reason

    assert geo_drop_reason(_rec(location="New York City, NY, USA; São Paulo, SP, Brazil")) == ""
    assert geo_drop_reason(_rec(location="Brazil, Poland, Portugal")) == ""
    assert geo_drop_reason(_rec(country="BR", location="Remote - Worldwide")) == ""
    assert geo_drop_reason(_rec(location="Berlin, Germany")) == ""
