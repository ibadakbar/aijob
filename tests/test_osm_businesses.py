from datetime import date

from agent.discovery.clients import osm_businesses as osm
from agent.quality import client_focus as cf

TODAY = date(2026, 12, 21)
CFG = {**cf.DEFAULT_FOCUS}


def _el(tags, i=1, kind="node"):
    return {"type": kind, "id": i, "tags": tags}


def test_whatsapp_links_only_for_mobiles_in_pk_and_sa():
    assert osm.whatsapp_link("0333 3503303", "PK") == "https://wa.me/923333503303"
    assert osm.whatsapp_link("+92 300 1234567", "PK") == "https://wa.me/923001234567"
    assert osm.whatsapp_link("021 34010300", "PK") == ""  # landline
    assert osm.whatsapp_link("055 123 4567", "SA") == "https://wa.me/966551234567"
    assert osm.whatsapp_link("+61 2 9999 0000", "AU") == ""


def test_record_from_shop_with_social_page():
    rec = osm.to_record(
        _el({"name": "Khas Boutique", "shop": "clothes", "phone": "0333 3503303",
             "addr:street": "Tariq Road", "contact:instagram": "khasboutique"}),
        "karachi", today=TODAY,
    )
    assert rec and rec.country == "Pakistan" and rec.source_name == "osm_no_website"
    assert rec.contact_whatsapp == "https://wa.me/923333503303"
    assert "online store" in rec.description and "social media page" in rec.description
    assert rec.source_url == "https://www.openstreetmap.org/node/1"
    assert "Tariq Road" in rec.location


def test_skips_rows_without_name_or_phone():
    assert osm.to_record(_el({"shop": "clothes", "phone": "0333 3503303"}), "karachi") is None
    assert osm.to_record(_el({"name": "No Phone Cafe", "amenity": "cafe"}), "karachi") is None


def test_query_excludes_websites_and_brands():
    q = osm.build_query((1, 2, 3, 4))
    assert '[!"website"]' in q and '[!"brand"]' in q and "(1,2,3,4)" in q and "clothes" in q


def test_city_rotation_covers_all():
    cities = ["a", "b", "c"]
    osm.CITIES.update({c: (c, "PK", (0, 0, 1, 1)) for c in cities})
    seen = set()
    for day in range(3):
        seen |= set(osm.cities_for_today(cities, 2, day=day))
    assert seen == set(cities)
    for c in cities:
        osm.CITIES.pop(c)


def test_shortlist_signal_offer_and_draft():
    shop = osm.to_record(_el({"name": "Khas Boutique", "shop": "clothes", "phone": "03333503303",
                              "facebook": "khas"}), "karachi", today=TODAY)
    clinic = osm.to_record(_el({"name": "Harbour Dental", "amenity": "dentist", "phone": "+61 2 9999 0000"}, 2),
                           "sydney", today=TODAY)
    p1, why1 = cf.evaluate(shop, cfg=CFG, today=TODAY)
    p2, why2 = cf.evaluate(clinic, cfg=CFG, today=TODAY)
    assert p1 and p1.signal == "no_website" and p1.offer == "shopify" and p1.channel == "whatsapp"
    assert p2 and p2.offer == "website" and p2.channel == "phone" and "phone them" in p2.caution
    d = cf.build_draft(p1)
    assert "couldn't find a website" in d["body"] and "Shopify" in d["body"]


def test_at_most_two_no_website_picks_a_day():
    rows = [
        osm.to_record(_el({"name": f"Shop {i}", "shop": "clothes", "phone": f"0333350330{i}"}, i), "karachi")
        for i in range(6)
    ]
    picks = cf.daily_shortlist(rows, cfg={**CFG, "max_per_country": 5}, today=TODAY)["picks"]
    assert len(picks) == 2


def test_one_slot_kept_for_no_website_business():
    from agent.models.opportunity import OpportunityRecord

    strong = [
        OpportunityRecord(id=f"s{i}", opportunity_type="agency", company=f"Agency {i}", role_or_title="Shopify agency",
                          description="shopify agency", contact_email=f"hello@agency{i}.com.au", country="Australia",
                          status="new", source_name="agencies", source_url=f"https://agency{i}.com.au")
        for i in range(6)
    ]
    shop = osm.to_record(_el({"name": "Khas Boutique", "shop": "clothes", "phone": "03333503303"}, 9), "karachi")
    picks = cf.daily_shortlist(strong + [shop], cfg={**CFG, "max_per_country": 5}, today=TODAY)["picks"]
    assert len(picks) == 5 and sum(p.signal == "no_website" for p in picks) == 1
