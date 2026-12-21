"""Wake plan: lets the portal database sleep outside LIVE windows.

Neon's free plan gives 100 compute hours a month and only suspends the database after
5 minutes with no queries. The scheduler runs every 5 minutes, so without this the
database never sleeps. The runner keeps its 5-minute cadence; this module decides when a
claim may be answered "idle" WITHOUT touching the database.

Awake (claims go to the database as before):
  * every ON/OFF operation that is not finished, from 2 minutes before it is due until
    it is reported or its window closes. These are never cut short, so a campaign
    ON/OFF is never skipped, sleep window or not;
  * around each LIVE, from 5 minutes before the campaign turns on until 10 minutes
    after the LIVE ends, so LIVE stats keep updating every 5 minutes (one run after the
    end still collects the final figures);
  * two short refresh slots a day (07:00 and 18:00 MYT) for sales history, the morning
    report figures, the TikTok login and new-affiliate detection.

Trimmed 21 Dec 2026 (Gideon): lead 10->5 min, tail 15->10 min, the 12:00 slot dropped,
so the portal database fits Neon's free 100 CU-hours (about 400 hours at 0.25 CU) a month.

Fixed sleep window 00:30-06:55 MYT (Gideon, 18 Dec 2026): the LIVE lead/tail time and
the refresh slots never fall inside it. Only an unfinished ON/OFF can wake it there, for
example the 00:30 OFF of a 22:30-00:30 LIVE, and the database sleeps once that is done.

Fail-open: if the plan file is missing, unreadable or older than its life, the claim goes
to the database exactly as it did before this module existed, and a new plan is written.
Set SCHEDULER_WAKE_PLAN_OFF=1 on the portal to switch the whole thing off.
"""
import json
import os
import tempfile
from datetime import datetime, time, timedelta

from affiliate_scheduler import timing

MYT = timing.MYT
SLEEP_START = time(0, 30)
SLEEP_END = time(6, 55)
LEAD = timedelta(minutes=5)
TAIL = timedelta(minutes=10)
SLACK = timedelta(minutes=2)
REFRESH_SLOTS = (time(7, 0), time(18, 0))
REFRESH_LEN = timedelta(minutes=10)
PLAN_LIFE = timedelta(hours=24)
DONE = ("succeeded", "dry_run", "rejected", "missed", "skipped_overlap")


def enabled():
    return os.environ.get("SCHEDULER_WAKE_PLAN_OFF", "").strip() not in ("1", "true", "yes")


def plan_path():
    return os.environ.get("SCHEDULER_WAKE_PLAN") or os.path.join(tempfile.gettempdir(),
                                                                 "gd_scheduler_wake.json")


def _days(start, end):
    d = start.astimezone(MYT).date() - timedelta(days=1)
    last = end.astimezone(MYT).date() + timedelta(days=1)
    while d <= last:
        yield d
        d += timedelta(days=1)


def sleep_spans(start, end):
    return [(datetime.combine(d, SLEEP_START, MYT), datetime.combine(d, SLEEP_END, MYT))
            for d in _days(start, end)]


def _clip(span, sleeps):
    """The parts of span that fall outside every sleep window."""
    parts = [span]
    for s0, s1 in sleeps:
        out = []
        for a, b in parts:
            if b <= s0 or a >= s1:
                out.append((a, b))
                continue
            if a < s0:
                out.append((a, s0))
            if b > s1:
                out.append((s1, b))
        parts = out
    return parts


def _finished(state, now, max_attempts, stale):
    if not state:
        return False
    status, attempts, claimed_at = state
    if status in DONE:
        return True
    if (attempts or 0) >= max_attempts:   # claim_due will not try it again
        return status == "failed" or (status == "claimed" and claimed_at is not None
                                      and now - claimed_at > stale)
    return False


def build(scheds, status_of, now, max_attempts=3, stale=timedelta(minutes=10)):
    """scheds: rows as claim_due reads them; status_of: operation_id -> (status, attempts,
    claimed_at). Pure, so it is easy to test."""
    horizon = now + PLAN_LIFE
    sleeps = sleep_spans(now, horizon + timedelta(days=1))
    spans = []
    for s in scheds:
        live_sched = s["active"] and not s["deleted_at"]
        ops = {}
        for when in (now, now + timedelta(days=1)):     # cover the whole plan life
            for op in timing.operations(s, when):
                ops[op.operation_id] = op
        for op in ops.values():
            if not live_sched:
                enable_id = op.operation_id.rsplit("-", 1)[0] + "-ENABLE"
                if op.operation != "DISABLE" or (status_of.get(enable_id) or ("",))[0] not in ("succeeded", "dry_run"):
                    continue
            if not _finished(status_of.get(op.operation_id), now, max_attempts, stale):
                spans.append((op.due_at - SLACK, op.valid_until))         # never clipped
            if live_sched and op.operation == "ENABLE":
                spans += _clip((op.window_start - LEAD, op.window_end + TAIL), sleeps)
    for d in _days(now, horizon):
        for slot in REFRESH_SLOTS:
            start = datetime.combine(d, slot, MYT)
            spans += _clip((start, start + REFRESH_LEN), sleeps)
    merged = []
    for a, b in sorted(x for x in spans if x[1] > now and x[0] < horizon):
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return {"built_at": now.isoformat(), "valid_until": horizon.isoformat(),
            "awake": [[a.isoformat(), b.isoformat()] for a, b in merged]}


def save(plan):
    path = plan_path()
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix=".wake-")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(plan, f)
        os.replace(tmp, path)      # atomic, so the other gunicorn worker never reads half a file
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def invalidate():
    try:
        os.remove(plan_path())
    except OSError:
        pass


def should_skip(now):
    """True only when a fresh plan says nothing needs the database right now."""
    if not enabled():
        return False
    try:
        with open(plan_path()) as f:
            plan = json.load(f)
        if not (datetime.fromisoformat(plan["built_at"]) - SLACK <= now
                < datetime.fromisoformat(plan["valid_until"])):
            return False
        return not any(datetime.fromisoformat(a) <= now < datetime.fromisoformat(b)
                       for a, b in plan["awake"])
    except (OSError, ValueError, KeyError, TypeError):
        return False
