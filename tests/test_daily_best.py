from datetime import datetime

from agent.models.opportunity import OpportunityRecord
from tools.daily_best import build_report, draft_message, rank_key


def _r(**k):
    base = dict(id="x", opportunity_type="client", company="Acme", role_or_title="React MVP")
    base.update(k)
    return OpportunityRecord(**base)


def test_contact_and_demand_rank_first_and_done_rows_hidden():
    now = datetime(2026, 12, 4, 12, 0)
    good = _r(id="a", company="Good", contact_email="tom@good.io", contact_name="Tom Lee",
              intent_classification="EXPLICIT_DEMAND", discovered_date="2026-12-04 09:00:00 AM")
    weak = _r(id="b", company="Weak", discovered_date="2026-12-01 09:00:00 AM")
    done = _r(id="c", company="Done", contact_email="d@d.io", status="contacted")
    assert rank_key(good, now) > rank_key(weak, now)
    rep = build_report([weak, good, done], now=now)
    assert rep.index("Good") < rep.index("Weak")
    assert "Done" not in rep
    assert "never auto-sent" in rep


def test_draft_uses_first_name_and_is_plain():
    assert draft_message(_r(contact_name="Tom Lee")).startswith("Hi Tom,")
