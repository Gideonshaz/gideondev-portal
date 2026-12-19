"""Gate Pass temporary approver cover: a safe front screen for the SharePoint list GatePassApproverCover.

The portal only writes rows into the list the kiosk already reads (v1.0.26). Nothing about the kiosk,
the other lists or Power Automate changes. The rules below mirror the kiosk (ApproverDirectory.vb), so a
cover saved here is one the kiosk will actually apply:

  - Approver and StandIn are approver NAMES that exist in GatePassApprovers.
  - StandIn has a valid email, is not the approver, and is not the HR / fallback mailbox.
  - FromDate <= ToDate.
  - Only one cover may be in effect for an approver on any day (the kiosk ignores ALL covers when two overlap).

Rows are never deleted. "End" moves ToDate to yesterday; a cover that has not started is cancelled by
setting ToDate one day before FromDate, which the kiosk rejects as invalid (so it is never applied).

SharePoint date-only columns hold local midnight (Malaysia, UTC+8) as UTC, e.g. 15 Feb 2027 is stored as
"2027-02-14T16:00:00Z". We write the same shape the SharePoint UI writes.

Settings (environment variables, same values as the kiosk's appsettings.json):
  GATEPASS_TENANT_ID, GATEPASS_CLIENT_ID, GATEPASS_CLIENT_SECRET, GATEPASS_SITE_URL
  GATEPASS_HR_EMAIL, GATEPASS_FALLBACK_EMAIL     mailboxes that may never be a stand-in
  GATEPASS_WRITE=on                               without it, nothing is written (preview mode)
"""
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

APPROVERS_LIST = "GatePassApprovers"
COVER_LIST = "GatePassApproverCover"
STAFF_LIST = "GatePassStaffApprovers"
MYT = timezone(timedelta(hours=8))
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
GRAPH = "https://graph.microsoft.com/v1.0"


class CoverError(Exception):
    """A rule was broken. The message is shown to the user as is."""


def today_myt():
    return datetime.now(MYT).date()


def configured():
    return all(os.environ.get(k) for k in
               ("GATEPASS_TENANT_ID", "GATEPASS_CLIENT_ID", "GATEPASS_CLIENT_SECRET", "GATEPASS_SITE_URL"))


def write_enabled():
    return os.environ.get("GATEPASS_WRITE", "").strip().lower() in ("on", "1", "true", "yes")


def blocked_mailboxes():
    return {e.strip().lower() for e in (os.environ.get("GATEPASS_HR_EMAIL", ""),
                                        os.environ.get("GATEPASS_FALLBACK_EMAIL", "")) if e.strip()}


# ------------------------------------------------------------------ dates
def parse_sp_date(value):
    """SharePoint value -> local date. Same logic as the kiosk's ParseDate."""
    if not value:
        return None
    s = str(value).strip()
    if "T" in s:
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(MYT).date()
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


def sp_date(d):
    """Local date -> the UTC instant SharePoint stores for that day's midnight in Malaysia."""
    return (d - timedelta(days=1)).isoformat() + "T16:00:00Z"


def parse_form_date(value):
    try:
        return date.fromisoformat((value or "").strip())
    except ValueError:
        return None


def nice(d):
    return d.strftime("%-d %b %Y") if d else "?"


# ------------------------------------------------------------------ SharePoint access (Microsoft Graph)
class GraphStore:
    def __init__(self):
        self._token = None
        self._token_exp = 0
        self._site = None
        self._lists = {}

    def _call(self, method, url, body=None, token=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", "Bearer " + (token or self.token()))
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            raise CoverError(f"SharePoint refused the request (HTTP {e.code}). Nothing was changed.") from None
        except OSError:
            raise CoverError("Could not reach SharePoint. Check the connection and try again.") from None
        return json.loads(raw) if raw else {}

    def token(self):
        if self._token and time.time() < self._token_exp - 120:
            return self._token
        body = urllib.parse.urlencode({
            "client_id": os.environ["GATEPASS_CLIENT_ID"],
            "client_secret": os.environ["GATEPASS_CLIENT_SECRET"],
            "scope": "https://graph.microsoft.com/.default",
            "grant_type": "client_credentials"}).encode()
        url = f"https://login.microsoftonline.com/{os.environ['GATEPASS_TENANT_ID']}/oauth2/v2.0/token"
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=body, method="POST"), timeout=20) as r:
                tok = json.loads(r.read())
        except (urllib.error.HTTPError, OSError):
            raise CoverError("Could not sign in to Microsoft 365 for Gate Pass. Nothing was changed.") from None
        self._token = tok["access_token"]
        self._token_exp = time.time() + int(tok.get("expires_in", 3600))
        return self._token

    def site(self):
        if not self._site:
            u = urllib.parse.urlparse(os.environ["GATEPASS_SITE_URL"])
            self._site = self._call("GET", f"{GRAPH}/sites/{u.hostname}:{u.path.rstrip('/')}")["id"]
        return self._site

    def list_id(self, name):
        if name not in self._lists:
            lists = self._call("GET", f"{GRAPH}/sites/{self.site()}/lists?$select=id,displayName")["value"]
            for l in lists:
                self._lists[l["displayName"]] = l["id"]
            if name not in self._lists:
                raise CoverError(f"The SharePoint list {name} was not found.")
        return self._lists[name]

    def rows(self, name):
        url = f"{GRAPH}/sites/{self.site()}/lists/{self.list_id(name)}/items?$expand=fields&$top=500"
        out = []
        while url:
            r = self._call("GET", url)
            out += [dict(x["fields"], id=str(x["id"])) for x in r["value"]]
            url = r.get("@odata.nextLink")
        return out

    def create(self, name, fields):
        return str(self._call("POST", f"{GRAPH}/sites/{self.site()}/lists/{self.list_id(name)}/items",
                              {"fields": fields})["id"])

    def update(self, name, item_id, fields):
        self._call("PATCH", f"{GRAPH}/sites/{self.site()}/lists/{self.list_id(name)}/items/{item_id}/fields",
                   fields)


_store = None


def store():
    """The SharePoint connection. Tests replace this with a fake."""
    global _store
    if _store is None:
        _store = GraphStore()
    return _store


def set_store(s):
    global _store
    _store = s


# ------------------------------------------------------------------ reading
def _active(v):
    return str(v or "").strip().lower() not in ("no", "false", "0")


def approvers():
    """{UPPER NAME: {"name", "email", "department"}} for active approvers."""
    out = {}
    for r in store().rows(APPROVERS_LIST):
        name = (r.get("ApproverName") or r.get("Title") or "").strip()
        if name and _active(r.get("Active")):
            out[name.upper()] = dict(name=name, email=(r.get("Email") or "").strip(),
                                     department=(r.get("Department") or "").strip())
    return out


def status_of(c, today):
    if c["to"] < c["from"]:
        return "cancelled"
    if c["to"] < today:
        return "ended"
    if c["from"] > today:
        return "upcoming"
    return "active"


def covers(today=None):
    today = today or today_myt()
    out = []
    for r in store().rows(COVER_LIST):
        f, t = parse_sp_date(r.get("FromDate")), parse_sp_date(r.get("ToDate"))
        c = dict(id=r["id"], title=r.get("Title") or "", approver=(r.get("Approver") or "").strip(),
                 standin=(r.get("StandIn") or "").strip(), note=r.get("Note") or "", **{"from": f, "to": t})
        c["status"] = status_of(c, today) if f and t else "invalid"
        out.append(c)
    order = {"active": 0, "upcoming": 1, "invalid": 2, "ended": 3, "cancelled": 4}
    out.sort(key=lambda c: (order[c["status"]], c["from"] or date.max))
    return out


def own_requests_note(standin, approver):
    """Staff whose own approver is the covered person: the kiosk never routes their request to themselves."""
    try:
        rows = store().rows(STAFF_LIST)
    except CoverError:
        return ""
    for r in rows:
        if (r.get("EmployeeName") or "").strip().upper() != standin.upper():
            continue
        slots = [(r.get(k) or "").strip().upper() for k in
                 ("FirstApprover", "SecondApprover", "ThirdApprover", "FourthApprover")]
        if approver.upper() in slots:
            return (f"Note: {standin}'s own gate passes will still go to {approver}, because nobody "
                    "may approve their own pass.")
    return ""


# ------------------------------------------------------------------ rules
def check(approver, standin, f, t, appr, existing, today, editing_id=None):
    """Returns (approver, standin) in their exact list spelling, or raises CoverError."""
    if not approver or not standin:
        raise CoverError("Pick both the approver who is away and the stand-in.")
    a, s = appr.get(approver.strip().upper()), appr.get(standin.strip().upper())
    if not a:
        raise CoverError(f"{approver} is not in the approver list.")
    if not s:
        raise CoverError(f"{standin} is not in the approver list. Add them to GatePassApprovers first.")
    if a["name"].upper() == s["name"].upper():
        raise CoverError("The stand-in cannot be the same person as the approver.")
    if not EMAIL_RE.match(s["email"] or ""):
        raise CoverError(f"{s['name']} has no valid email in the approver list, so approvals could not reach them.")
    if s["email"].lower() in blocked_mailboxes():
        raise CoverError("The HR or fallback mailbox cannot be a stand-in. HR always approves after the stand-in.")
    if not f or not t:
        raise CoverError("Enter both the start and the end date.")
    if t < f:
        raise CoverError("The end date is before the start date.")
    if t < today:
        raise CoverError("This cover would already be over. Pick an end date from today onwards.")
    if (t - f).days > 366:
        raise CoverError("A cover can last at most one year.")
    for c in existing:
        if c["id"] == editing_id or c["status"] in ("cancelled", "invalid"):
            continue
        if c["approver"].upper() == a["name"].upper() and c["from"] <= t and f <= c["to"]:
            raise CoverError(f"{a['name']} already has a cover from {nice(c['from'])} to {nice(c['to'])} "
                             f"(stand-in {c['standin']}). Change or end that one first.")
    return a["name"], s["name"]


def describe(approver, standin, f, t):
    return f"{standin} covers {approver}, {nice(f)} to {nice(t)}"
