"""Local businesses with a phone number but no website, from OpenStreetMap.

A shop, clinic or restaurant that lists a phone but no website is a candidate for a
simple site or a Shopify store. The data comes from the public Overpass API (OpenStreetMap,
ODbL licence): one small query per city, a couple of cities a day, so the shared public
servers are not loaded. OpenStreetMap can be out of date: a business may have closed or
have a website that is simply not on the map, so every lead says to check first.

Germany is not in the default city list: cold calls and messages to businesses there
generally need prior consent.
"""

from __future__ import annotations

import json
import logging
import re
import time
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path
from typing import Any, Iterable

from agent.models.opportunity import OpportunityRecord, make_opportunity_id, now_discovered

log = logging.getLogger("opportunity_agent")

SOURCE = "osm_no_website"
USER_AGENT = "OpportunityAgent/1.0 (personal lead research; low volume)"
SERVERS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
)

# code -> (city, market ISO, (south, west, north, east))
CITIES: dict[str, tuple[str, str, tuple[float, float, float, float]]] = {
    "karachi": ("Karachi", "PK", (24.80, 66.95, 25.05, 67.25)),
    "lahore": ("Lahore", "PK", (31.40, 74.20, 31.65, 74.45)),
    "islamabad": ("Islamabad / Rawalpindi", "PK", (33.55, 72.95, 33.75, 73.20)),
    "riyadh": ("Riyadh", "SA", (24.55, 46.55, 24.90, 46.90)),
    "jeddah": ("Jeddah", "SA", (21.40, 39.10, 21.70, 39.30)),
    "sydney": ("Sydney", "AU", (-33.95, 151.10, -33.80, 151.30)),
    "melbourne": ("Melbourne", "AU", (-37.88, 144.90, -37.75, 145.05)),
    "auckland": ("Auckland", "NZ", (-36.95, 174.70, -36.80, 174.85)),
    "wellington": ("Wellington", "NZ", (-41.33, 174.74, -41.25, 174.82)),
    # Opt-in only (consent rules for cold contact): add to engines.clients.osm.cities
    "berlin": ("Berlin", "DE", (52.45, 13.30, 52.57, 13.48)),
    "munich": ("Munich", "DE", (48.10, 11.50, 48.18, 11.64)),
}
DEFAULT_CITIES = ["karachi", "lahore", "riyadh", "sydney", "auckland", "islamabad", "jeddah", "melbourne", "wellington"]
COUNTRY_NAMES = {"PK": "Pakistan", "SA": "Saudi Arabia", "AU": "Australia", "NZ": "New Zealand", "DE": "Germany"}

# Shops that could sell online (Shopify offer), then businesses that need a simple site.
RETAIL = (
    "clothes", "boutique", "shoes", "jewelry", "cosmetics", "perfumery", "bag", "fabric", "furniture",
    "electronics", "mobile_phone", "computer", "gift", "toys", "sports", "books", "florist", "bakery",
    "confectionery", "pastry", "deli", "optician", "pet", "houseware", "interior_decoration", "watches",
    "baby_goods", "art", "craft", "tea", "coffee", "chocolate", "wine", "garden_centre", "outdoor",
)
SERVICE_SHOPS = ("beauty", "hairdresser", "tailor", "travel_agency", "photo", "massage")
AMENITIES = ("restaurant", "cafe", "clinic", "dentist", "doctors", "pharmacy", "veterinary", "driving_school")
LEISURE = ("fitness_centre",)
TOURISM = ("guest_house", "hotel")

_PHONE_KEYS = ("contact:whatsapp", "phone", "contact:phone", "contact:mobile", "mobile", "phone:mobile")
_SOCIAL_KEYS = ("contact:facebook", "facebook", "contact:instagram", "instagram")


def _cfg() -> dict[str, Any]:
    try:
        import yaml

        path = Path(__file__).resolve().parents[2] / "config" / "default.yaml"
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return ((data.get("engines") or {}).get("clients") or {}).get("osm") or {}
    except Exception:  # noqa: BLE001
        return {}


def build_query(bbox: tuple[float, float, float, float]) -> str:
    b = ",".join(str(x) for x in bbox)
    no_site = '["name"][!"brand"][!"website"][!"contact:website"][!"url"]'
    shops = "|".join(RETAIL + SERVICE_SHOPS)
    parts = [
        f'nwr["shop"~"^({shops})$"]{no_site}({b});',
        f'nwr["amenity"~"^({"|".join(AMENITIES)})$"]{no_site}({b});',
        f'nwr["leisure"~"^({"|".join(LEISURE)})$"]{no_site}({b});',
        f'nwr["tourism"~"^({"|".join(TOURISM)})$"]{no_site}({b});',
    ]
    return f"[out:json][timeout:90];({''.join(parts)});out center tags;"


def fetch_city(bbox: tuple[float, float, float, float], *, tries: int = 3) -> list[dict[str, Any]]:
    """Overpass elements for one city box. The public servers are often busy (HTTP 502/504),
    so wait and retry as they ask, then try the next server."""
    data = urllib.parse.urlencode({"data": build_query(bbox)})
    last: Exception | None = None
    for server in SERVERS:
        for attempt in range(tries):
            try:
                req = urllib.request.Request(f"{server}?{data}", headers={"User-Agent": USER_AGENT})
                with urllib.request.urlopen(req, timeout=120) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                if "elements" in body:
                    return list(body["elements"])
                last = RuntimeError(str(body.get("remark") or "no elements"))
            except Exception as exc:  # noqa: BLE001
                last = exc
            time.sleep(10 * (2**attempt))
    raise RuntimeError(f"Overpass unavailable: {last}")


def _digits(phone: str) -> str:
    return re.sub(r"\D", "", phone or "")


def first_phone(tags: dict[str, str]) -> str:
    for key in _PHONE_KEYS:
        value = (tags.get(key) or "").split(";")[0].strip()
        if len(_digits(value)) >= 8:
            return value
    return ""


def whatsapp_link(phone: str, market: str) -> str:
    """wa.me link for a mobile number in Pakistan or Saudi Arabia (where businesses use
    WhatsApp). Landlines and other countries get none."""
    d = _digits(phone)
    if market == "PK":
        if re.fullmatch(r"03\d{9}", d):
            return f"https://wa.me/92{d[1:]}"
        if re.fullmatch(r"923\d{9}", d):
            return f"https://wa.me/{d}"
        if re.fullmatch(r"00923\d{9}", d):
            return f"https://wa.me/{d[2:]}"
    if market == "SA":
        if re.fullmatch(r"05\d{8}", d):
            return f"https://wa.me/966{d[1:]}"
        if re.fullmatch(r"9665\d{8}", d):
            return f"https://wa.me/{d}"
        if re.fullmatch(r"009665\d{8}", d):
            return f"https://wa.me/{d[2:]}"
    return ""


def category_of(tags: dict[str, str]) -> tuple[str, bool]:
    """(plain category, sells goods) for an element's tags."""
    for key in ("shop", "amenity", "leisure", "tourism"):
        value = tags.get(key)
        if value:
            return value.replace("_", " "), key == "shop" and value in RETAIL
    return "business", False


def social_link(tags: dict[str, str]) -> str:
    for key in _SOCIAL_KEYS:
        value = (tags.get(key) or "").strip()
        if value:
            if not value.startswith("http"):
                site = "instagram" if "instagram" in key else "facebook"
                value = f"https://www.{site}.com/{value.lstrip('@')}"
            return value
    return ""


def to_record(element: dict[str, Any], city_code: str, *, today: date | None = None) -> OpportunityRecord | None:
    tags = element.get("tags") or {}
    name = (tags.get("name:en") or tags.get("name") or "").strip()
    phone = first_phone(tags)
    if not name or not phone or len(name) < 3:
        return None
    city, market, _bbox = CITIES[city_code]
    category, retail = category_of(tags)
    social = social_link(tags)
    url = f"https://www.openstreetmap.org/{element.get('type', 'node')}/{element.get('id')}"
    street = " ".join(x for x in (tags.get("addr:housenumber", ""), tags.get("addr:street", "")) if x).strip()
    day = (today or date.today()).isoformat()
    if retail:
        pitch = "It sells goods and could take orders through an online store (Shopify)."
    else:
        pitch = "A simple website with its services, location and a WhatsApp or call button would help customers find it."
    social_note = (
        " It has a social media page, so it may already sell or take bookings there." if social else ""
    )
    rec = OpportunityRecord(
        id=make_opportunity_id("client", name, f"{category} {city}", url),
        opportunity_type="client",
        company=name[:80],
        role_or_title=f"{category.capitalize()} in {city} with no website"[:240],
        description=(
            f"{name} is a {category} in {city}{', ' + street if street else ''}. OpenStreetMap lists its "
            f"phone number but no website.{social_note} {pitch}"
        )[:2000],
        country=COUNTRY_NAMES.get(market, ""),
        location=f"{street + ', ' if street else ''}{city}",
        remote_type="remote",
        discovered_date=now_discovered(),
        last_verified=day,
        source_name=SOURCE,
        source_url=url,
        intent_classification="STRONG_SIGNAL",
        evidence=(
            f"OpenStreetMap ({day}): phone listed, no website"
            + (f"; social page {social}" if social else "")
            + ". Map data can be out of date: check the business is open and has no site. "
            "Data © OpenStreetMap contributors (ODbL)."
        )[:800],
        status="new",
        next_action="check_then_call_or_whatsapp",
    )
    rec.contact_phone = phone
    wa = (tags.get("contact:whatsapp") or "").strip()
    rec.contact_whatsapp = whatsapp_link(wa or phone, market) or ""
    return rec


def _priority(rec: OpportunityRecord) -> tuple[int, int, int]:
    return (
        0 if "social media page" in rec.description else 1,
        0 if "online store" in rec.description else 1,
        0 if rec.contact_whatsapp else 1,
    )


def cities_for_today(cities: list[str], per_run: int, *, day: int | None = None) -> list[str]:
    cities = [c for c in cities if c in CITIES]
    if not cities:
        return []
    day = date.today().toordinal() if day is None else day
    start = (day * per_run) % len(cities)
    return (cities[start:] + cities[:start])[: min(per_run, len(cities))]


def fetch_osm_businesses(*, skip_urls: Iterable[str] = (), day: int | None = None) -> tuple[list[OpportunityRecord], list[str]]:
    """New leads from today's cities (rotating), best first. Returns (records, errors)."""
    cfg = _cfg()
    cities = list(cfg.get("cities") or DEFAULT_CITIES)
    per_run = int(cfg.get("cities_per_run") or 2)
    per_city = int(cfg.get("per_city") or 30)
    skip = {u.rstrip("/").casefold() for u in skip_urls if u}
    out: list[OpportunityRecord] = []
    errors: list[str] = []
    for code in cities_for_today(cities, per_run, day=day):
        try:
            elements = fetch_city(CITIES[code][2])
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{code}: {exc}")
            log.warning("osm_businesses %s failed: %s", code, exc)
            continue
        recs = [r for r in (to_record(e, code) for e in elements) if r]
        recs = [r for r in recs if r.source_url.casefold() not in skip]
        recs.sort(key=lambda r: (_priority(r), r.company.casefold()))
        out.extend(recs[:per_city])
        log.info("osm_businesses %s: %d with phone and no website, kept %d new", code, len(recs), len(recs[:per_city]))
    return out, errors
