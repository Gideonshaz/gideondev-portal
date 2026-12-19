"""Gate Pass temporary approver cover screen + team managers."""
from datetime import date, timedelta

import pytest

import app as portal
import gatepass_cover as gpc
from conftest import post, token

TODAY = date(2026, 12, 19)


class FakeStore:
    def __init__(self):
        self.lists = {
            gpc.APPROVERS_LIST: [
                dict(id="1", ApproverName="LOO CHEE SAM", Email="samloo@tigges.com.my", Active="Yes"),
                dict(id="2", ApproverName="CHOW KAH FAI", Email="chow@tigges.com.my", Active="Yes"),
                dict(id="3", ApproverName="BRANDON TAN YUN HUANG", Email="mishelpdesk@tigges.com.my", Active="Yes"),
                dict(id="4", ApproverName="NO MAIL GUY", Email="", Active="Yes"),
                dict(id="5", ApproverName="HR TEAM", Email="hr@tigges.com.my", Active="Yes"),
                dict(id="6", ApproverName="OLD BOSS", Email="old@tigges.com.my", Active="No"),
            ],
            gpc.COVER_LIST: [],
            gpc.STAFF_LIST: [
                dict(id="22", EmployeeName="BRANDON TAN YUN HUANG", FirstApprover="LOO CHEE SAM",
                     SecondApprover="CHOW KAH FAI"),
            ],
        }
        self.writes = []
        self.next_id = 100

    def rows(self, name):
        return [dict(r) for r in self.lists[name]]

    def create(self, name, fields):
        self.next_id += 1
        self.lists[name].append(dict(fields, id=str(self.next_id)))
        self.writes.append(("create", name, fields))
        return str(self.next_id)

    def update(self, name, item_id, fields):
        row = next(r for r in self.lists[name] if r["id"] == item_id)
        row.update(fields)
        self.writes.append(("update", name, item_id, fields))


@pytest.fixture
def sp(monkeypatch):
    fake = FakeStore()
    gpc.set_store(fake)
    for k, v in dict(GATEPASS_TENANT_ID="t", GATEPASS_CLIENT_ID="c", GATEPASS_CLIENT_SECRET="s",
                     GATEPASS_SITE_URL="https://tiggesmy.sharepoint.com/sites/GatePass",
                     GATEPASS_HR_EMAIL="hr@tigges.com.my", GATEPASS_WRITE="on").items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(gpc, "today_myt", lambda: TODAY)
    yield fake
    gpc.set_store(None)


def add_cover(fake, approver, standin, f, t, cid):
    fake.lists[gpc.COVER_LIST].append(dict(id=cid, Title="x", Approver=approver, StandIn=standin,
                                           FromDate=gpc.sp_date(f), ToDate=gpc.sp_date(t)))


def pid(slug):
    with portal.db() as conn:
        return conn.execute("SELECT id FROM projects WHERE slug=%s", (slug,)).fetchone()[0]


def login(username, password):
    c = portal.app.test_client()
    c.environ_base["wsgi.url_scheme"] = "https"
    r = c.post("/login", data={"username": username, "password": password})
    assert r.status_code == 302
    return c


def make_user(admin, name, projects, **flags):
    r = admin.post("/users", data={"csrf": token(admin), "username": name, "password": "correct-horse-1",
                                   "project_ids": [str(pid(s)) for s in projects]})
    assert r.status_code == 302
    with portal.db() as conn:
        uid = conn.execute("SELECT id FROM team_users WHERE username=%s", (name,)).fetchone()[0]
    data = {"csrf": token(admin), "project_ids": [str(pid(s)) for s in projects]}
    data.update({k: "1" for k, v in flags.items() if v})
    admin.post(f"/users/{uid}/projects", data=data)
    return uid


def cover_post(c, **data):
    return post(c, "/projects/gatepasskiosk/cover", **data)


# ------------------------------------------------------------------ dates match the kiosk
def test_dates_round_trip_like_sharepoint():
    d = date(2027, 2, 15)
    assert gpc.sp_date(d) == "2027-02-14T16:00:00Z"
    assert gpc.parse_sp_date(gpc.sp_date(d)) == d
    assert gpc.parse_sp_date("2026-12-18T16:00:00Z") == date(2026, 12, 19)   # what the SharePoint UI stores
    assert gpc.parse_sp_date("15/02/2027") == d


# ------------------------------------------------------------------ access
def test_owner_sees_cover_tab_only_on_gate_pass(admin, sp):
    page = admin.get("/projects/gatepasskiosk?tab=cover").get_data(as_text=True)
    assert "Temporary approver cover" in page and "LOO CHEE SAM" in page
    other = admin.get("/projects/gatepasssecurity?tab=cover").get_data(as_text=True)
    assert "Temporary approver cover" not in other
    assert post(admin, "/projects/gatepasssecurity/cover", approver="LOO CHEE SAM").status_code == 404


def test_team_member_needs_cover_permission(admin, sp):
    make_user(admin, "ahmad", ["gatepasskiosk"])
    c = login("ahmad", "correct-horse-1")
    assert "Temporary approver cover" not in c.get("/projects/gatepasskiosk?tab=cover").get_data(as_text=True)
    assert cover_post(c, approver="LOO CHEE SAM", standin="CHOW KAH FAI", **{"from": "2026-12-20"},
                      to="2026-12-21").status_code == 404
    assert sp.writes == []


def test_itbastard_with_permission_can_add_cover(admin, sp):
    make_user(admin, "itbastard", ["gatepasskiosk"], gatepass_admin=True)
    c = login("itbastard", "correct-horse-1")
    assert "Temporary approver cover" in c.get("/projects/gatepasskiosk?tab=cover").get_data(as_text=True)
    r = cover_post(c, approver="CHOW KAH FAI", standin="BRANDON TAN YUN HUANG",
                   **{"from": "2027-02-15"}, to="2027-02-20", note="CNY")
    assert r.status_code == 302
    (kind, name, fields), = sp.writes
    assert name == gpc.COVER_LIST and fields["Approver"] == "CHOW KAH FAI"
    assert fields["StandIn"] == "BRANDON TAN YUN HUANG"
    assert fields["FromDate"] == "2027-02-14T16:00:00Z" and fields["ToDate"] == "2027-02-19T16:00:00Z"
    with portal.db() as conn:
        actor, action = conn.execute("SELECT actor, action FROM gatepass_audit").fetchone()
    assert (actor, action) == ("itbastard", "create")


# ------------------------------------------------------------------ rules (nothing written when refused)
@pytest.mark.parametrize("data, msg", [
    (dict(approver="LOO CHEE SAM", standin="LOO CHEE SAM", to="2026-12-21"), "same person"),
    (dict(approver="LOO CHEE SAM", standin="SOMEONE NEW", to="2026-12-21"), "not in the approver list"),
    (dict(approver="LOO CHEE SAM", standin="OLD BOSS", to="2026-12-21"), "not in the approver list"),
    (dict(approver="LOO CHEE SAM", standin="NO MAIL GUY", to="2026-12-21"), "no valid email"),
    (dict(approver="LOO CHEE SAM", standin="HR TEAM", to="2026-12-21"), "HR or fallback"),
    (dict(approver="LOO CHEE SAM", standin="CHOW KAH FAI", to="2026-12-19", frm="2026-12-20"), "before the start"),
    (dict(approver="LOO CHEE SAM", standin="CHOW KAH FAI", to="2026-12-18", frm="2026-12-10"), "already be over"),
])
def test_rules_refuse_bad_covers(admin, sp, data, msg):
    frm = data.pop("frm", "2026-12-20")
    r = cover_post(admin, **{"from": frm}, **data)
    assert r.status_code == 302
    page = admin.get(r.headers["Location"]).get_data(as_text=True)
    assert "Not saved" in page and msg in page
    assert sp.writes == []


def test_overlap_for_same_approver_refused(admin, sp):
    add_cover(sp, "LOO CHEE SAM", "CHOW KAH FAI", TODAY, TODAY + timedelta(days=1), "7")
    r = cover_post(admin, approver="loo chee sam", standin="BRANDON TAN YUN HUANG",
                   **{"from": "2026-12-20"}, to="2026-12-25")
    assert "already has a cover" in admin.get(r.headers["Location"]).get_data(as_text=True)
    assert sp.writes == []
    # a different approver over the same dates is fine
    cover_post(admin, approver="CHOW KAH FAI", standin="BRANDON TAN YUN HUANG", **{"from": "2026-12-20"}, to="2026-12-25")
    assert len(sp.writes) == 1


def test_own_requests_note_when_standin_reports_to_approver(admin, sp):
    r = cover_post(admin, approver="LOO CHEE SAM", standin="BRANDON TAN YUN HUANG",
                   **{"from": "2026-12-19"}, to="2026-12-20")
    page = admin.get(r.headers["Location"]).get_data(as_text=True)
    assert "Saved" in page and "own gate passes will still go to LOO CHEE SAM" in page


def test_test_mode_writes_nothing(admin, sp, monkeypatch):
    monkeypatch.setenv("GATEPASS_WRITE", "")
    r = cover_post(admin, approver="CHOW KAH FAI", standin="BRANDON TAN YUN HUANG",
                   **{"from": "2026-12-20"}, to="2026-12-21")
    page = admin.get(r.headers["Location"]).get_data(as_text=True)
    assert "Test mode: nothing was saved" in page and "test only" in page
    assert sp.writes == []


# ------------------------------------------------------------------ change / end (never delete)
def test_edit_and_end_active_cover(admin, sp):
    add_cover(sp, "LOO CHEE SAM", "CHOW KAH FAI", date(2026, 12, 15), date(2026, 12, 25), "7")
    post(admin, "/projects/gatepasskiosk/cover/7", standin="BRANDON TAN YUN HUANG",
         **{"from": "2026-12-15"}, to="2026-12-28", note="")
    row = sp.lists[gpc.COVER_LIST][0]
    assert row["StandIn"] == "BRANDON TAN YUN HUANG" and gpc.parse_sp_date(row["ToDate"]) == date(2026, 12, 28)
    post(admin, "/projects/gatepasskiosk/cover/7/end")
    assert gpc.parse_sp_date(row["ToDate"]) == TODAY - timedelta(days=1)
    assert len(sp.lists[gpc.COVER_LIST]) == 1   # never deleted


def test_cancel_upcoming_cover_makes_it_invalid_for_kiosk(admin, sp):
    add_cover(sp, "LOO CHEE SAM", "CHOW KAH FAI", date(2027, 2, 15), date(2027, 2, 20), "8")
    post(admin, "/projects/gatepasskiosk/cover/8/end")
    row = sp.lists[gpc.COVER_LIST][0]
    assert gpc.parse_sp_date(row["ToDate"]) < gpc.parse_sp_date(row["FromDate"])
    assert gpc.covers(TODAY)[0]["status"] == "cancelled"


def test_ended_cover_cannot_be_changed(admin, sp):
    add_cover(sp, "LOO CHEE SAM", "CHOW KAH FAI", date(2026, 12, 1), date(2026, 12, 5), "9")
    r = post(admin, "/projects/gatepasskiosk/cover/9", standin="BRANDON TAN YUN HUANG",
             **{"from": "2026-12-20"}, to="2026-12-21")
    assert "Not saved" in admin.get(r.headers["Location"]).get_data(as_text=True)
    assert sp.writes == []


# ------------------------------------------------------------------ team manager (Brandon adds members)
def test_manager_adds_members_within_own_projects_only(admin, sp):
    make_user(admin, "itbastard", ["gatepasskiosk", "gatepasssecurity"], gatepass_admin=True, can_manage_team=True)
    make_user(admin, "other", ["gatepasskiosk"])
    m = login("itbastard", "correct-horse-1")
    assert "Team" in m.get("/").get_data(as_text=True)
    assert m.get("/users").status_code == 302          # owner page stays owner only
    r = m.post("/team/members", data={"csrf": token(m), "username": "yumi", "password": "correct-horse-2",
                                      "gatepass_admin": "1",
                                      "project_ids": [str(pid("gatepasskiosk")), str(pid("gatepasshrdashboard"))]})
    assert r.status_code == 302
    with portal.db() as conn:
        ids, gp, mg, by = conn.execute("""SELECT project_ids, gatepass_admin, can_manage_team, created_by
                                          FROM team_users WHERE username='yumi'""").fetchone()
        other_id = conn.execute("SELECT id FROM team_users WHERE username='other'").fetchone()[0]
    assert ids == [pid("gatepasskiosk")] and gp and not mg and by == "itbastard"
    page = m.get("/team/members").get_data(as_text=True)
    assert "yumi" in page and "other" not in page
    assert post(m, f"/team/members/{other_id}/active", active="0").status_code == 404
    login("yumi", "correct-horse-2")


def test_manager_without_cover_cannot_grant_it(admin, sp):
    make_user(admin, "lead", ["gatepasskiosk"], can_manage_team=True)
    m = login("lead", "correct-horse-1")
    m.post("/team/members", data={"csrf": token(m), "username": "kid", "password": "correct-horse-2",
                                  "gatepass_admin": "1", "project_ids": [str(pid("gatepasskiosk"))]})
    with portal.db() as conn:
        assert conn.execute("SELECT gatepass_admin FROM team_users WHERE username='kid'").fetchone()[0] is False


def test_plain_member_has_no_team_page(admin, sp):
    make_user(admin, "ahmad", ["gatepasskiosk"])
    c = login("ahmad", "correct-horse-1")
    assert c.get("/team/members").status_code == 404
