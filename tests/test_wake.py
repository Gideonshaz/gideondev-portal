"""Wake plan: the portal database sleeps outside LIVE windows, 00:30-06:55 MYT is fixed
sleep time, and no ON/OFF is ever skipped."""
import json
from datetime import date, datetime, time, timedelta, timezone

import pytest

from affiliate_scheduler import portal, runner, wake
from test_affiliate_scheduler import RUNNER_TOKEN, add_schedule, device, env  # noqa: F401  (fixtures)

MYT = wake.MYT
RUNNER_H = {"Authorization": f"Bearer {RUNNER_TOKEN}"}


def myt(y, mo, d, h, mi):
    return datetime(y, mo, d, h, mi, tzinfo=MYT).astimezone(timezone.utc)


def nightly(**kw):
    # Gideon's real schedule: Sun-Thu 22:30-00:30, no lead.
    d = {"id": 32, "schedule_type": "weekly", "live_date": None, "weekdays": [0, 1, 2, 3, 6],
         "live_start": time(22, 30), "live_end": time(0, 30), "lead_minutes": 0,
         "effective_from": myt(2026, 12, 1, 0, 0), "active": True, "deleted_at": None}
    d.update(kw)
    return d


def awake(plan, when):
    return any(datetime.fromisoformat(a) <= when < datetime.fromisoformat(b) for a, b in plan["awake"])


@pytest.fixture
def on(monkeypatch):
    monkeypatch.delenv("SCHEDULER_WAKE_PLAN_OFF", raising=False)


# ------------------------------------------------------------------ pure plan
def test_live_awake_with_lead_and_stats_window():
    now = myt(2026, 12, 17, 20, 0)                     # Thursday
    plan = wake.build([nightly()], {}, now)
    assert not awake(plan, myt(2026, 12, 17, 22, 20))  # 10 min before ON: still asleep
    assert awake(plan, myt(2026, 12, 17, 22, 25))      # 5 min before ON
    assert awake(plan, myt(2026, 12, 17, 23, 30))      # during the LIVE
    assert awake(plan, myt(2026, 12, 18, 0, 29))


def test_sleep_window_but_off_at_0030_still_runs():
    now = myt(2026, 12, 17, 20, 0)
    plan = wake.build([nightly()], {}, now)
    # The 00:30 OFF is not done yet, so the database stays awake for it ...
    assert awake(plan, myt(2026, 12, 18, 0, 35))
    # ... and once it is reported done, nothing wakes it until 07:00.
    off = "s32-2026-12-17-2230-0030-DISABLE"
    on_ = "s32-2026-12-17-2230-0030-ENABLE"
    done = {on_: ("succeeded", 1, None), off: ("succeeded", 1, None)}
    plan = wake.build([nightly()], done, myt(2026, 12, 18, 0, 36))
    for h, m in ((0, 40), (2, 0), (5, 0), (6, 50), (6, 54)):
        assert not awake(plan, myt(2026, 12, 18, h, m)), (h, m)
    assert awake(plan, myt(2026, 12, 18, 7, 0))        # morning refresh slot


def test_no_refresh_or_lead_inside_sleep_window():
    # A LIVE at 07:00 would want its database from 06:50: clipped to 06:55.
    s = nightly(id=40, weekdays=[0, 1, 2, 3, 4, 5, 6], live_start=time(7, 0), live_end=time(8, 0))
    plan = wake.build([s], {}, myt(2026, 12, 18, 1, 0))
    assert not awake(plan, myt(2026, 12, 18, 6, 50))
    assert awake(plan, myt(2026, 12, 18, 6, 58))       # the ON itself is due 07:00 (2 min slack)


def test_failed_off_keeps_database_awake_until_it_works():
    off = "s32-2026-12-17-2230-0030-DISABLE"
    on_ = "s32-2026-12-17-2230-0030-ENABLE"
    st = {on_: ("succeeded", 1, None), off: ("failed", 1, None)}
    plan = wake.build([nightly()], st, myt(2026, 12, 18, 0, 36))
    assert awake(plan, myt(2026, 12, 18, 3, 0))        # retries continue in the 6 h grace
    st[off] = ("failed", 3, None)                       # out of attempts: claim_due gives up too
    assert not awake(wake.build([nightly()], st, myt(2026, 12, 18, 0, 36)), myt(2026, 12, 18, 3, 0))


def test_daytime_refresh_slots_only():
    plan = wake.build([], {}, myt(2026, 12, 18, 8, 0))
    assert awake(plan, myt(2026, 12, 18, 18, 5)) and awake(plan, myt(2026, 12, 19, 7, 5))
    assert not awake(plan, myt(2026, 12, 18, 9, 0)) and not awake(plan, myt(2026, 12, 18, 12, 5))
    assert not awake(plan, myt(2026, 12, 18, 18, 10))


def test_stats_tail_is_ten_minutes():
    # LIVE 20:00-22:00 on a day with no sleep clipping: awake until 22:10, asleep after.
    s = nightly(id=41, weekdays=[0, 1, 2, 3, 4, 5, 6], live_start=time(20, 0), live_end=time(22, 0))
    st = {"s41-2026-12-17-2000-2200-ENABLE": ("succeeded", 1, None),
          "s41-2026-12-17-2000-2200-DISABLE": ("succeeded", 1, None)}   # OFF already reported
    plan = wake.build([s], st, myt(2026, 12, 17, 22, 5))
    assert awake(plan, myt(2026, 12, 17, 22, 9))
    assert not awake(plan, myt(2026, 12, 17, 22, 11))


def test_switched_off_schedule_still_finishes_its_off():
    off = "s32-2026-12-17-2230-0030-DISABLE"
    st = {"s32-2026-12-17-2230-0030-ENABLE": ("succeeded", 1, None)}
    plan = wake.build([nightly(active=False)], st, myt(2026, 12, 17, 23, 0))
    assert awake(plan, myt(2026, 12, 18, 0, 31))
    st[off] = ("succeeded", 1, None)
    assert not awake(wake.build([nightly(active=False)], st, myt(2026, 12, 18, 0, 31)), myt(2026, 12, 18, 0, 35))


def test_should_skip_fails_open(on, tmp_path, monkeypatch):
    now = myt(2026, 12, 18, 3, 0)
    assert wake.should_skip(now) is False                         # no plan
    open(wake.plan_path(), "w").write("{not json")
    assert wake.should_skip(now) is False                         # unreadable
    wake.save(wake.build([], {}, now - timedelta(hours=25)))
    assert wake.should_skip(now) is False                         # too old
    wake.save(wake.build([], {}, now))
    assert wake.should_skip(now) is True
    monkeypatch.setenv("SCHEDULER_WAKE_PLAN_OFF", "1")
    assert wake.should_skip(now) is False                         # switched off


# ------------------------------------------------------------------ portal + runner
def test_claim_idle_without_database(env, on, monkeypatch):
    add_schedule(schedule_type="weekly", live_date=None, weekdays=[0, 1, 2, 3, 6],
                 live_start=time(22, 30), live_end=time(0, 30), lead_minutes=0)
    monkeypatch.setattr(portal, "now_utc", lambda: myt(2026, 12, 18, 9, 0))
    first = env.post("/api/scheduler/runner/claim", headers=RUNNER_H, json={}).json
    assert "idle" not in first and json.load(open(wake.plan_path()))["awake"]

    def no_db():
        raise AssertionError("database touched")
    monkeypatch.setitem(portal._deps, "db", no_db)
    second = env.post("/api/scheduler/runner/claim", headers=RUNNER_H, json={}).json
    assert second["idle"] is True and second["operations"] == []


def test_report_and_schedule_edits_drop_the_plan(env, on, device):
    wake.save(wake.build([], {}, datetime.now(timezone.utc)))
    env.post("/api/scheduler/runner/report", headers=RUNNER_H,
             json={"operation_id": "x", "claim_token": "y", "status": "dry_run"})
    assert open(wake.plan_path())            # a rejected report changes nothing
    sid = add_schedule()
    r = env.post(f"/api/scheduler/v1/schedules/{sid}/active", headers=device, json={"active": False})
    assert r.status_code == 200
    with pytest.raises(OSError):
        open(wake.plan_path())


def test_runner_stops_when_idle():
    calls = []

    class P:
        def post(self, path, body):
            calls.append(path)
            return 200, {"idle": True, "operations": []}
    assert runner.run(P(), True, "t") == 0
    assert calls == ["/api/scheduler/runner/claim"]
