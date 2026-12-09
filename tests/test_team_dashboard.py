import app as portal
from conftest import make_key, post
from test_team import team  # noqa: F401  (fixture)


def _activate(key_prefix_slug, device):
    """Attach a fake device to the newest key of the given app."""
    with portal.db() as conn:
        lid = conn.execute("""SELECT l.id FROM licenses l JOIN projects p ON p.id=l.project_id
                              WHERE p.slug=%s ORDER BY l.id DESC LIMIT 1""", (key_prefix_slug,)).fetchone()[0]
        conn.execute("INSERT INTO activations (license_id, device_id) VALUES (%s, %s)", (lid, device))
    return lid


def test_devices_only_for_assigned_apps(team, admin):
    make_key(admin, slug="gatepasskiosk")
    lid = _activate("gatepasskiosk", "KIOSK-DEVICE-AAAA")
    with portal.db() as conn:
        conn.execute("UPDATE licenses SET assigned_to='Front gate' WHERE id=%s", (lid,))
    make_key(admin, slug="gatepasshrdashboard")
    _activate("gatepasshrdashboard", "HR-SECRET-DEVICE")
    page = team.get("/projects/gatepasskiosk?tab=devices").get_data(as_text=True)
    assert "Front gate" in page
    for path in ("/", "/projects", "/activity", "/projects/gatepasskiosk?tab=devices"):
        html = team.get(path).get_data(as_text=True)
        assert "HR-SECRET" not in html and "GatePassHRDashboard" not in html


def test_dashboard_needs_team_login(client, admin):
    r = client.get("/team/dashboard")
    assert r.status_code == 302 and "/login" in r.headers["Location"]
    r = admin.get("/team/dashboard")
    assert r.status_code in (302, 403)


def test_disabled_member_loses_dashboard(team, admin):
    with portal.db() as conn:
        uid = conn.execute("SELECT id FROM team_users WHERE username='ahmad'").fetchone()[0]
    post(admin, f"/users/{uid}/active", active="0")
    r = team.get("/")
    assert r.status_code == 302 and "/login" in r.headers["Location"]
