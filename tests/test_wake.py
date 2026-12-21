"""Wake plan: the portal database sleeps outside LIVE windows, 00:30-06:55 MYT is fixed
sleep time, and no ON/OFF is ever skipped."""
import json
from datetime import date, datetime, time, timedelta, timezone

import pytest

from affiliate_scheduler import portal, runner, wake
from test_affiliate_scheduler import RUNNER_TOKEN, add_schedule, device, env  # noqa: F401  (fixtures)
import app as _portal_app
portal_db = _portal_app.db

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
def light(plan, when):
    return any(datetime.fromisoformat(a) <= when < datetime.fromisoformat(b) for a, b in plan.get("light", []))


def test_live_is_light_and_only_on_off_and_tail_use_the_database():
    now = myt(2026, 12, 17, 20, 0)                     # Thursday
    plan = wake.build([nightly()], {}, now)
    assert not awake(plan, myt(2026, 12, 17, 22, 20)) and not light(plan, myt(2026, 12, 17, 22, 20))
    assert light(plan, myt(2026, 12, 17, 22, 26))      # 5 min before ON: stats only
    assert awake(plan, myt(2026, 12, 17, 22, 29))      # the ON itself uses the database
    # Once the ON is reported done, the LIVE itself no longer needs the database ...
    on_ = "s32-2026-12-17-2230-0030-ENABLE"
    plan = wake.build([nightly()], {on_: ("succeeded", 1, None)}, myt(2026, 12, 17, 22, 31))
    assert light(plan, myt(2026, 12, 17, 23, 30)) and not awake(plan, myt(2026, 12, 17, 23, 30))
    # ... until the OFF at 00:30 and the final-stats tail after it.
    assert awake(plan, myt(2026, 12, 18, 0, 29)) and awake(plan, myt(2026, 12, 18, 0, 40))


def test_mode_needs_the_approved_list_for_light(on):
    on_ = "s32-2026-12-17-2230-0030-ENABLE"
    now = myt(2026, 12, 17, 23, 0)
    wake.save(wake.build([nightly()], {on_: ("succeeded", 1, None)}, now))
    assert wake.mode(now) == "db"                      # no approved list in the plan: fail open
    wake.save(wake.build([nightly()], {on_: ("succeeded", 1, None)}, now, approved={"1": "tashafrh"}))
    assert wake.mode(now) == "light" and wake.plan_approved(now) == {"1": "tashafrh"}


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


def _no_db(monkeypatch):
    def no_db():
        raise AssertionError("database touched")
    monkeypatch.setitem(portal._deps, "db", no_db)


def test_light_claim_and_stats_never_touch_the_database(env, on, device, monkeypatch):
    from test_affiliate_scheduler import APPROVED
    now = myt(2026, 12, 17, 23, 0)
    monkeypatch.setattr(portal, "now_utc", lambda: now)
    on_ = "s32-2026-12-17-2230-0030-ENABLE"
    wake.save(wake.build([nightly()], {on_: ("succeeded", 1, None)}, now, approved={APPROVED: "tashafrh"}))
    real_db = portal._deps["db"]
    _no_db(monkeypatch)
    c = env.post("/api/scheduler/runner/claim", headers=RUNNER_H, json={}).json
    assert c["light"] is True and c["operations"] == [] and c["approved"] == {APPROVED: "tashafrh"}
    r = env.post("/api/scheduler/runner/stats", headers=RUNNER_H,
                 json={"campaign_id": APPROVED, "stats": {"gmv": 12.5, "is_live": True}, "error": ""})
    assert r.status_code == 200 and r.json["light"] is True
    bad = env.post("/api/scheduler/runner/stats", headers=RUNNER_H, json={"campaign_id": "999", "stats": None})
    assert bad.status_code == 400
    monkeypatch.setitem(portal._deps, "db", real_db)   # the app may read the database; it shows the file figures
    with portal_db() as conn:
        conn.execute("INSERT INTO sched_campaigns (campaign_id, campaign_name, state, advertiser_id) "
                     "VALUES (%s, 'tashafrh', 'approved', %s) ON CONFLICT (campaign_id) DO UPDATE SET state='approved'",
                     (APPROVED, portal.ADVERTISER_ID))
    out = env.get("/api/scheduler/v1/stats", headers=device).json["campaigns"]
    mine = [x for x in out if x["campaign_id"] == APPROVED][0]
    assert mine["stats"]["gmv"] == 12.5 and mine["fetched_at"].startswith("2026-12-17T15:00")


def test_token_is_served_from_the_cache_without_the_database(env, on, monkeypatch):
    now = myt(2026, 12, 17, 23, 0)
    monkeypatch.setattr(portal, "now_utc", lambda: now)
    wake.token_cache_put({"token_enc": portal.enc("tok-123"), "mcp_url": "https://business-api.tiktok.com/mcp",
                          "expires_at": (now + timedelta(minutes=50)).isoformat()})
    _no_db(monkeypatch)
    r = env.post("/api/scheduler/runner/tiktok-token", headers=RUNNER_H, json={}).json
    assert r["access_token"] == "tok-123"
    wake.token_cache_put({"token_enc": portal.enc("old"), "mcp_url": "x",
                          "expires_at": (now + timedelta(minutes=5)).isoformat()})   # nearly expired: not used
    touched = []
    monkeypatch.setitem(portal._deps, "db", lambda: touched.append(1) or (_ for _ in ()).throw(RuntimeError("db")))
    env.post("/api/scheduler/runner/tiktok-token", headers=RUNNER_H, json={})
    assert touched                                                  # went to the database for a fresh token


def test_runner_light_skips_discovery_and_history():
    calls = []

    class P:
        def post(self, path, body):
            calls.append(path)
            if path.endswith("/claim"):
                return 200, {"light": True, "operations": [], "approved": {}}
            return 503, {"error": "x", "message": "no token in test"}
    assert runner.run(P(), True, "t") == 0
    assert "/api/scheduler/runner/campaigns" not in calls and "/api/scheduler/runner/history-coverage" not in calls


def test_app_reads_come_from_the_cache_until_something_changes(env, on, device, monkeypatch):
    wake.reads_clear()
    sid = add_schedule()
    urls = ["/api/scheduler/v1/status", "/api/scheduler/v1/schedules", "/api/scheduler/v1/campaigns",
            "/api/scheduler/v1/stats", "/api/scheduler/v1/executions?limit=5"]
    first = {u: env.get(u, headers=device) for u in urls}
    assert all(r.status_code == 200 for r in first.values())
    real_db = portal._deps["db"]
    _no_db(monkeypatch)
    for u in urls:                                       # opening the app again: no database at all
        r = env.get(u, headers=device)
        assert r.status_code == 200, u
        if u.endswith("schedules"):
            assert r.json["schedules"] == first[u].json["schedules"]
    bad = env.get("/api/scheduler/v1/status", headers={"Authorization": "Bearer " + "z" * 40})
    assert bad.status_code == 500 or bad.status_code == 401   # unknown device still goes to the database
    monkeypatch.setitem(portal._deps, "db", real_db)
    r = env.post(f"/api/scheduler/v1/schedules/{sid}/active", headers=device, json={"active": False})
    assert r.status_code == 200                          # a change clears the saved copy ...
    after = env.get("/api/scheduler/v1/schedules", headers=device).json["schedules"]
    assert [s for s in after if s["id"] == sid][0]["active"] is False   # ... so the app sees it at once


def test_idle_claim_keeps_the_app_cache(env, on, device, monkeypatch):
    wake.reads_clear()
    now = myt(2026, 12, 18, 3, 0)
    monkeypatch.setattr(portal, "now_utc", lambda: now)
    wake.save(wake.build([], {}, now))
    env.get("/api/scheduler/v1/status", headers=device)
    assert wake.reads_get("/api/scheduler/v1/status?", now) is not None
    assert env.post("/api/scheduler/runner/claim", headers=RUNNER_H, json={}).json["idle"] is True
    assert wake.reads_get("/api/scheduler/v1/status?", now) is not None
