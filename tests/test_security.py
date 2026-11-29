"""Regression tests for the security review fixes."""
import io
import zipfile

from openpyxl import Workbook

from app import importer, notify
from app.utils import csv_safe

from .conftest import ADMIN_PW, Client, login_as
from .test_sound_import import add_event, add_item, db_of, sent, setup_sound, upload


# --- redirects and login -----------------------------------------------------------------------

def test_login_next_cannot_leave_the_site(admin, app):
    for target in ("//evil.example/", "/\\evil.example", "/\\/evil.example", "/\tevil",
                   "https://evil.example/"):
        c = Client(app)
        r = c.c.post("/login", query_string={"next": target}, data={"username": "admin", "password": ADMIN_PW,
                                                     "csrf_token": c.token()})
        assert r.status_code == 302
        assert r.headers["Location"] in ("/", "http://localhost/"), target
    c = Client(app)
    r = c.c.post("/login?next=/items/", data={"username": "admin", "password": ADMIN_PW,
                                               "csrf_token": c.token()})
    assert r.headers["Location"].endswith("/items/")


def test_language_switch_next_is_checked(admin):
    r = admin.post("/language/en", {"next": "/\\evil.example"})
    assert "evil" not in r.headers["Location"]


def test_security_headers(admin):
    r = admin.get("/")
    assert r.headers["X-Frame-Options"] == "DENY"
    assert "object-src 'none'" in r.headers["Content-Security-Policy"]
    assert "camera=(self)" in r.headers["Permissions-Policy"]
    assert r.headers["Cache-Control"] == "private, no-store"


def test_forwarded_host_is_not_trusted(app):
    app.config["BASE_URL"] = ""
    c = Client(app)
    c.post("/setup", {"username": "admin", "full_name": "A", "password": ADMIN_PW,
                      "password2": ADMIN_PW, "language": "en"})
    page = c.get("/profile", headers={"X-Forwarded-Host": "evil.example"}).get_data(as_text=True)
    assert "evil.example" not in page


# --- email / WhatsApp ----------------------------------------------------------------------

def test_email_must_be_one_valid_address(admin):
    r = admin.post("/profile", {"action": "details", "full_name": "Admin Person",
                                "email": "me@example.com, victim@example.com"})
    assert r.status_code == 302
    page = admin.get("/profile").get_data(as_text=True)
    assert "victim@example.com" not in page
    r = admin.post("/people/new", {"username": "x", "full_name": "X", "role": "member",
                                   "email": "a@b.sk\nBcc: c@d.sk"})
    assert "valid email" in r.get_data(as_text=True)
    assert admin.post("/profile", {"action": "details", "full_name": "Admin Person",
                                   "email": "ok@example.com"}).status_code == 302


def test_subject_cannot_add_headers(monkeypatch):
    seen = {}

    class FakeSMTP:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self, **kw):
            pass

        def send_message(self, msg):
            seen["msg"] = msg

    monkeypatch.setattr(notify.smtplib, "SMTP", FakeSMTP)
    cfg = {"SMTP_HOST": "h", "SMTP_FROM": "from@example.com", "SMTP_STARTTLS": True}
    notify.send_email(cfg, "to@example.com", "Hi\r\nBcc: evil@example.com", "body")
    assert "Bcc" not in seen["msg"] or seen["msg"]["Bcc"] is None
    assert seen["msg"]["Subject"] == "Hi Bcc: evil@example.com"
    users = [{"username": "u", "language": "en", "notify_email": 1, "email": "bad, x@y.sk",
              "notify_whatsapp": 0, "phone": ""}]
    # an invalid stored address is reported, not crashed on
    assert notify.deliver(cfg, users, lambda lang: ("s", "b"))[0][2] == "invalid email address"


# --- technician shortcut ---------------------------------------------------------------------

def _accepted(app, admin):
    tech, leader, mic, cable, event_id, tech_id = setup_sound(app, admin)
    leader.post(f"/sound/request/{event_id}", {"technician_id": str(tech_id)})
    rid = db_of(app).execute("SELECT id FROM tech_requests").fetchone()[0]
    tech.post(f"/sound/{rid}/respond", {"action": "accept"})
    return tech, leader, mic, cable, event_id, tech_id, rid


def test_technician_auto_approval_only_around_the_event(admin, app):
    tech, leader, mic, cable, event_id, tech_id, rid = _accepted(app, admin)
    # a month-long "booking for the event" needs a manager
    tech.post("/reservations/new", {"item_id": str(mic), "quantity": "1", "event_id": str(event_id),
                                    "start_at": "2026-12-01T10:00", "end_at": "2026-12-31T10:00"})
    tech.post("/reservations/new", {"item_id": str(mic), "quantity": "1", "event_id": str(event_id),
                                    "start_at": "2026-12-12T16:00", "end_at": "2026-12-12T22:00"})
    statuses = [r[0] for r in db_of(app).execute("SELECT status FROM reservations ORDER BY id")]
    assert statuses == ["pending", "approved"]

    # the equipment page refuses times far from the event
    tech.post(f"/sound/{rid}/equipment", {"start_at": "2026-12-01T10:00",
                                           "end_at": "2026-12-31T10:00", f"qty_{cable}": "2"})
    assert db_of(app).execute("SELECT COUNT(*) FROM reservations").fetchone()[0] == 2

    # moving an approved booking to other dates or another event sends it back for approval
    res_id = db_of(app).execute("SELECT id FROM reservations WHERE status = 'approved'").fetchone()[0]
    other = add_event(admin, title="Other", date="2027-01-20")
    tech.post(f"/reservations/{res_id}/edit", {"item_id": str(mic), "quantity": "1",
                                               "event_id": str(other),
                                               "start_at": "2027-01-20T10:00",
                                               "end_at": "2027-01-20T12:00"})
    assert db_of(app).execute("SELECT status FROM reservations WHERE id = ?",
                              (res_id,)).fetchone()[0] == "pending"


def test_former_technician_loses_the_shortcut(admin, app):
    tech, leader, mic, cable, event_id, tech_id, rid = _accepted(app, admin)
    admin.post(f"/people/{tech_id}/edit", {"full_name": "tom", "role": "member", "active": "on",
                                           "language": "en"})
    tech = login_as(app, admin, "tom2", "member")  # fresh client; old session was ended
    db = db_of(app)
    db.execute("UPDATE tech_requests SET technician_id = (SELECT id FROM users WHERE username='tom2')")
    db.commit()
    assert tech.get(f"/sound/{rid}/equipment").status_code == 403
    tech.post("/reservations/new", {"item_id": str(mic), "quantity": "1", "event_id": str(event_id),
                                    "start_at": "2026-12-12T16:00", "end_at": "2026-12-12T22:00"})
    assert db_of(app).execute("SELECT status FROM reservations").fetchone()[0] == "pending"


def test_member_cannot_switch_booking_to_non_reservable_item(admin, app):
    member = login_as(app, admin, "mia", "member")
    ok = add_item(admin, "Projector")
    locked = admin.post("/items/new", {"name": "Chalice", "quantity": "1", "condition": "good"})
    locked = int(locked.headers["Location"].rstrip("/").split("/")[-1])
    member.post("/reservations/new", {"item_id": str(ok), "quantity": "1",
                                      "start_at": "2026-12-01T10:00", "end_at": "2026-12-01T12:00"})
    res_id = db_of(app).execute("SELECT id FROM reservations").fetchone()[0]
    member.post(f"/reservations/{res_id}/edit", {"item_id": str(locked), "quantity": "1",
                                                 "start_at": "2026-12-01T10:00",
                                                 "end_at": "2026-12-01T12:00"})
    assert db_of(app).execute("SELECT item_id FROM reservations").fetchone()[0] == ok


# --- import / export -------------------------------------------------------------------------

def test_csv_export_neutralises_formulas_and_reimport_restores_them(admin, app):
    item = add_item(admin, "=HYPERLINK(\"http://evil\",\"x\")")
    text = admin.get("/items/export.csv").get_data(as_text=True)
    assert "'=HYPERLINK" in text
    assert csv_safe("-5") == "'-5" and csv_safe(-5) == -5 and csv_safe("Mic") == "Mic"
    location = upload(admin, "inventory.csv", text.encode("utf-8"))
    admin.post(location)
    assert db_of(app).execute("SELECT name FROM items WHERE id = ?", (item,)).fetchone()[0] \
        .startswith("=HYPERLINK")
    assert db_of(app).execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1


def test_import_limits(admin, app):
    big = b"name\n" + b"x\n" * (importer.MAX_READ_ROWS + 5)
    r = admin.post("/items/import/", {"file": (io.BytesIO(big), "big.csv")},
                   content_type="multipart/form-data", follow_redirects=True)
    assert "more than 5000 rows" in r.get_data(as_text=True)

    r = admin.post("/items/import/", {"file": (io.BytesIO(b"name\n" + b"a" * (11 << 20)), "huge.csv")},
                   content_type="multipart/form-data", follow_redirects=True)
    assert "larger than 10 MB" in r.get_data(as_text=True)

    # an .xlsx that claims to unpack into gigabytes is refused before parsing
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/worksheets/sheet1.xml", b"\0" * (importer.MAX_XLSX_UNPACKED + 1))
    r = admin.post("/items/import/", {"file": (io.BytesIO(buf.getvalue()), "bomb.xlsx")},
                   content_type="multipart/form-data", follow_redirects=True)
    assert "could not be read" in r.get_data(as_text=True)

    # a normal workbook still works
    wb = Workbook()
    wb.active.append(["name", "quantity"])
    wb.active.append(["Mic", 2])
    out = io.BytesIO()
    wb.save(out)
    assert "/items/import/" in upload(admin, "ok.xlsx", out.getvalue())


def test_decompression_bomb_photo_is_rejected(admin, app):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("1", (9000, 9000)).save(buf, "PNG")  # 81 MP, a few kB
    item = add_item(admin, "Mixer")
    r = admin.post(f"/items/{item}/photos", {"photos": (io.BytesIO(buf.getvalue()), "bomb.png")},
                   content_type="multipart/form-data", follow_redirects=True)
    assert r.status_code == 200 and "not a supported image" in r.get_data(as_text=True)
    assert db_of(app).execute("SELECT COUNT(*) FROM photos").fetchone()[0] == 0


def test_calendar_escapes_lone_carriage_return(admin, app):
    from app.views.calendar import esc
    assert "\r" not in esc("a\rBEGIN:VEVENT")


def test_phone_sync_needs_a_changed_password(admin, app):
    from .conftest import make_user
    temp = make_user(admin, "newbie", "member")
    c = Client(app)
    c.login("newbie", temp)
    r = c.c.post("/m/sync", json={"entries": []}, headers={"X-CSRF-Token": c.token()})
    assert r.status_code == 403
