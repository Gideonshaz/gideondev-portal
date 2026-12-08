"""Editing a one-time schedule's time on the same day must give it new ON/OFF operations."""
from datetime import date, datetime, timezone

from affiliate_scheduler import timing


def ops(start, end, eff):
    s = {"id": 18, "schedule_type": "once", "live_date": date(2026, 12, 8), "weekdays": [], "live_start": start,
         "live_end": end, "lead_minutes": 0, "effective_from": eff, "timezone": "Asia/Kuala_Lumpur",
         "active": True, "deleted_at": None}
    return {o.operation: o.operation_id for o in timing.operations(s, datetime(2026, 12, 8, 4, 45, tzinfo=timezone.utc))}


def test_edited_time_gets_new_ids():
    morning = ops("10:00", "11:10", datetime(2026, 12, 8, 1, 0, tzinfo=timezone.utc))
    noon = ops("12:40", "14:30", datetime(2026, 12, 8, 4, 39, tzinfo=timezone.utc))
    assert noon["ENABLE"] != morning.get("ENABLE")
    assert noon["ENABLE"] == "s18-2026-12-08-1240-1430-ENABLE"
    assert noon["DISABLE"].rsplit("-", 1)[0] == noon["ENABLE"].rsplit("-", 1)[0]
