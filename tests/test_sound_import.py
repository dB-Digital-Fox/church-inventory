import io
import os
import pathlib

from openpyxl import Workbook, load_workbook

from app.db import connect, init_db

from .conftest import login_as

EXAMPLES = pathlib.Path(__file__).resolve().parent.parent / "examples" / "import"


def db_of(app):
    return connect(app.config["DATABASE"])


def add_item(c, name, quantity=1, category="Audio"):
    r = c.post("/items/new", {"name": name, "quantity": str(quantity), "condition": "good",
                              "reservable": "on", "category": category})
    assert r.status_code == 302
    return int(r.headers["Location"].rstrip("/").split("/")[-1])


def add_event(c, title="Youth worship night", date="2026-12-12", start="18:00", end="20:00"):
    r = c.post("/events/new", {"title": title, "type_id": "6", "event_date": date,
                               "start_time": start, "end_time": end, "location": "Church"})
    assert r.status_code == 302, r.get_data(as_text=True)
    return int(r.headers["Location"].rstrip("/").split("/")[-1])


def sent(app):
    return app.extensions.setdefault("sent_notifications", [])


# --- roles ----------------------------------------------------------------------------------

def test_new_roles_can_be_given(admin, app):
    login_as(app, admin, "tom", "technician")
    login_as(app, admin, "bea", "band_leader")
    roles = {r["username"]: r["role"] for r in db_of(app).execute("SELECT username, role FROM users")}
    assert roles["tom"] == "technician" and roles["bea"] == "band_leader"
    page = admin.get("/people/").get_data(as_text=True)
    assert "sound technician" in page and "band leader" in page


def test_old_database_gets_new_roles(tmp_path):
    """A database from before this version keeps its people and accepts the new roles."""
    path = str(tmp_path / "old.db")
    conn = connect(path)
    with open(os.path.join(os.path.dirname(__file__), "schema_v01.sql"), encoding="utf-8") as f:
        conn.executescript(f.read())
    now = "2026-01-01T00:00:00Z"
    conn.execute("INSERT INTO users (username, full_name, role, password_hash, ical_token, created_at,"
                 " updated_at) VALUES ('a', 'A', 'admin', 'x', 't', ?, ?)", (now, now))
    conn.commit()
    conn.close()
    init_db(path)
    init_db(path)
    conn = connect(path)
    conn.execute("UPDATE users SET role = 'technician' WHERE id = 1")
    assert conn.execute("SELECT username FROM users WHERE id = 1").fetchone()[0] == "a"
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    cols = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
    assert {"supplier", "invoice_number"} <= cols
    # references from other tables still point at "users", not at a temporary copy
    for (sql,) in conn.execute("SELECT sql FROM sqlite_master WHERE sql LIKE '%REFERENCES%'"):
        assert "users_new" not in sql and "users_old" not in sql


# --- sound technician requests ---------------------------------------------------------------

def setup_sound(app, admin):
    tech = login_as(app, admin, "tom", "technician")
    leader = login_as(app, admin, "bea", "band_leader")
    mic = add_item(admin, "Vocal mic", 4)
    cable = add_item(admin, "XLR cable", 10)
    event_id = add_event(leader)
    tech_id = db_of(app).execute("SELECT id FROM users WHERE username = 'tom'").fetchone()[0]
    return tech, leader, mic, cable, event_id, tech_id


def test_band_leader_requests_technician_who_accepts_and_books(admin, app):
    tech, leader, mic, cable, event_id, tech_id = setup_sound(app, admin)
    page = leader.get(f"/events/{event_id}").get_data(as_text=True)
    assert "Ask the sound technician" in page

    sent(app).clear()
    r = leader.post(f"/sound/request/{event_id}", {"technician_id": str(tech_id),
                                                    "needs": "4 vocal mics"})
    assert r.status_code == 302
    assert [m[0] for m in sent(app)] == ["tom"]
    assert "Sound technician needed" in sent(app)[0][1] and "4 vocal mics" in sent(app)[0][2]
    rid = db_of(app).execute("SELECT id FROM tech_requests").fetchone()[0]

    # a second open request for the same event is refused
    leader.post(f"/sound/request/{event_id}", {"technician_id": str(tech_id)})
    assert db_of(app).execute("SELECT COUNT(*) FROM tech_requests").fetchone()[0] == 1

    # only the technician the request went to can answer
    assert leader.post(f"/sound/{rid}/respond", {"action": "accept"}).status_code == 403
    page = tech.get("/").get_data(as_text=True)
    assert "Sound technician requests" in page and "Youth worship night" in page

    sent(app).clear()
    r = tech.post(f"/sound/{rid}/respond", {"action": "accept", "note": "See you at 17:00"})
    assert r.headers["Location"].endswith(f"/sound/{rid}/equipment")
    assert [m[0] for m in sent(app)] == ["bea"] and "accepted" in sent(app)[0][1]
    people = [r[0] for r in db_of(app).execute(
        "SELECT user_id FROM event_participants WHERE event_id = ?", (event_id,))]
    assert tech_id in people

    page = tech.get(f"/sound/{rid}/equipment").get_data(as_text=True)
    assert "Vocal mic" in page and 'value="2026-12-12T17:00"' in page and "2026-12-12T21:00" in page
    assert leader.get(f"/sound/{rid}/equipment").status_code == 403

    sent(app).clear()
    r = tech.post(f"/sound/{rid}/equipment", {"start_at": "2026-12-12T17:00",
                                               "end_at": "2026-12-12T21:00",
                                               f"qty_{mic}": "4", f"qty_{cable}": "6"})
    assert r.status_code == 302
    rows = db_of(app).execute("SELECT item_id, quantity, status, user_id, event_id FROM reservations"
                              " ORDER BY item_id").fetchall()
    assert [(r[0], r[1], r[2], r[3], r[4]) for r in rows] == [
        (mic, 4, "approved", tech_id, event_id), (cable, 6, "approved", tech_id, event_id)]
    assert {m[0] for m in sent(app)} == {"admin"}  # managers hear about the booking

    sent(app).clear()
    tech.post(f"/sound/{rid}/done", {"note": "All set"})
    assert [m[0] for m in sent(app)] == ["bea"]
    assert "Vocal mic ×4" in sent(app)[0][2] and "XLR cable ×6" in sent(app)[0][2]
    assert db_of(app).execute("SELECT booking_done FROM tech_requests").fetchone()[0] == 1
    actions = [r[0] for r in db_of(app).execute(
        "SELECT action FROM audit_log WHERE entity = 'tech_request' ORDER BY id")]
    assert actions == ["create", "accept", "booking_done"]


def test_technician_booking_that_clashes_waits_for_approval(admin, app):
    tech, leader, mic, cable, event_id, tech_id = setup_sound(app, admin)
    admin.post("/reservations/new", {"item_id": str(mic), "quantity": "3",
                                     "start_at": "2026-12-12T16:00", "end_at": "2026-12-12T22:00"})
    leader.post(f"/sound/request/{event_id}", {"technician_id": str(tech_id)})
    rid = db_of(app).execute("SELECT id FROM tech_requests").fetchone()[0]
    tech.post(f"/sound/{rid}/respond", {"action": "accept"})
    page = tech.get(f"/sound/{rid}/equipment").get_data(as_text=True)
    assert "1 of 4" in page
    tech.post(f"/sound/{rid}/equipment", {"start_at": "2026-12-12T17:00", "end_at": "2026-12-12T21:00",
                                          f"qty_{mic}": "2", f"qty_{cable}": "2"})
    status = dict(db_of(app).execute("SELECT item_id, status FROM reservations WHERE event_id = ?",
                                     (event_id,)).fetchall())
    assert status == {mic: "pending", cable: "approved"}

    # the normal reservation form also approves the technician's own non-clashing booking
    r = tech.post("/reservations/new", {"item_id": str(cable), "quantity": "1", "event_id": str(event_id),
                                        "start_at": "2026-12-12T17:00", "end_at": "2026-12-12T21:00"})
    new_id = int(r.headers["Location"].split("/")[-1])
    assert db_of(app).execute("SELECT status FROM reservations WHERE id = ?",
                              (new_id,)).fetchone()[0] == "approved"
    assert tech.get(f"/reservations/{new_id}/edit").status_code == 200


def test_decline_withdraw_and_cancel(admin, app):
    tech, leader, mic, cable, event_id, tech_id = setup_sound(app, admin)
    leader.post(f"/sound/request/{event_id}", {"technician_id": str(tech_id)})
    rid = db_of(app).execute("SELECT id FROM tech_requests").fetchone()[0]
    sent(app).clear()
    tech.post(f"/sound/{rid}/respond", {"action": "decline", "note": "Away that weekend"})
    assert sent(app)[0][0] == "bea" and "declined" in sent(app)[0][1]
    assert "Away that weekend" in sent(app)[0][2]
    assert tech.post(f"/sound/{rid}/equipment", {}).status_code == 403

    # after a decline a new request can be sent; accept, then withdraw
    leader.post(f"/sound/request/{event_id}", {"technician_id": str(tech_id)})
    rid2 = db_of(app).execute("SELECT MAX(id) FROM tech_requests").fetchone()[0]
    tech.post(f"/sound/{rid2}/respond", {"action": "accept"})
    sent(app).clear()
    tech.post(f"/sound/{rid2}/respond", {"action": "decline", "note": "Ill"})
    assert "cancelled" in sent(app)[0][1]
    assert tech_id not in [r[0] for r in db_of(app).execute(
        "SELECT user_id FROM event_participants WHERE event_id = ?", (event_id,))]

    # the band leader cancels a pending request; the technician is told
    leader.post(f"/sound/request/{event_id}", {"technician_id": str(tech_id)})
    rid3 = db_of(app).execute("SELECT MAX(id) FROM tech_requests").fetchone()[0]
    assert tech.post(f"/sound/{rid3}/cancel").status_code == 403
    sent(app).clear()
    leader.post(f"/sound/{rid3}/cancel")
    assert sent(app)[0][0] == "tom" and "cancelled" in sent(app)[0][1]
    statuses = [r[0] for r in db_of(app).execute("SELECT status FROM tech_requests ORDER BY id")]
    assert statuses == ["declined", "declined", "cancelled"]


def test_who_may_request(admin, app):
    member = login_as(app, admin, "mem", "member")
    tech = login_as(app, admin, "tom", "technician")
    event_id = add_event(member)
    tech_id = db_of(app).execute("SELECT id FROM users WHERE username = 'tom'").fetchone()[0]
    assert member.post(f"/sound/request/{event_id}", {"technician_id": str(tech_id)}).status_code == 403
    assert tech.post(f"/sound/request/{event_id}", {"technician_id": str(tech_id)}).status_code == 403
    assert admin.post(f"/sound/request/{event_id}", {"technician_id": str(tech_id)}).status_code == 302
    # a person without the technician role can't be picked
    admin.post(f"/sound/{1}/cancel")
    mem_id = db_of(app).execute("SELECT id FROM users WHERE username = 'mem'").fetchone()[0]
    admin.post(f"/sound/request/{event_id}", {"technician_id": str(mem_id)})
    assert db_of(app).execute("SELECT COUNT(*) FROM tech_requests WHERE technician_id = ?",
                              (mem_id,)).fetchone()[0] == 0
    assert member.get("/sound/").status_code == 403
    for c in (admin, tech):
        assert c.get("/sound/").status_code == 200


def test_daily_sound_reminders(admin, app):
    from app.views.sound import daily_reminders
    tech, leader, mic, cable, event_id, tech_id = setup_sound(app, admin)
    other = add_event(leader, "Concert", date="2026-12-13")
    leader.post(f"/sound/request/{event_id}", {"technician_id": str(tech_id)})
    leader.post(f"/sound/request/{other}", {"technician_id": str(tech_id)})
    tech.post("/sound/1/respond", {"action": "accept"})
    with app.test_request_context():
        db = db_of(app)
        out = [(u["username"],) + build("en") for u, build in daily_reminders(db, "2026-12-11")]
    subjects = sorted((who, subject) for who, subject, _body in out)
    assert ("tom", "Reminder: you do the sound tomorrow") in subjects
    assert ("tom", "Waiting for your answer: sound for Concert") in subjects
    assert ("bea", "No answer yet from the sound technician") in subjects
    body = next(b for w, s, b in out if s.startswith("Reminder"))
    assert "No equipment is booked yet" in body


def test_sound_pages_render(admin, app):
    tech, leader, mic, cable, event_id, tech_id = setup_sound(app, admin)
    leader.post(f"/sound/request/{event_id}", {"technician_id": str(tech_id)})
    for lang in ("en", "sk"):
        for c in (admin, tech, leader):
            c.post(f"/language/{lang}", {"next": "/"})
            for url in ("/", "/sound/", f"/events/{event_id}"):
                r = c.get(url)
                assert r.status_code == 200, (lang, url)
    tech.post("/sound/1/respond", {"action": "accept"})
    assert tech.get("/sound/1/equipment?category=Audio").status_code == 200


# --- imports ---------------------------------------------------------------------------------

def upload(c, name, data, **common):
    form = {"file": (io.BytesIO(data), name)}
    form.update(common)
    r = c.post("/items/import/", form, content_type="multipart/form-data")
    assert r.status_code == 302, r.get_data(as_text=True)
    return r.headers["Location"]


def test_import_csv_preview_then_commit(admin, app):
    data = ("Názov;Množstvo;Cena za ks (EUR);Výrobné číslo;Dátum\n"
            "Shure SM58;4;99,90 €;;14.3.2026\n"
            "Stand;;12;;\n"
            ";2;5;;\n"
            "Mixer;1;1 234,50;S123;2026-03-14\n").encode("utf-8")
    location = upload(admin, "invoice.csv", data, supplier="Muziker", invoice_number="FV-1")
    assert "/items/import/" in location
    page = admin.get(location).get_data(as_text=True)
    assert "The name is missing." in page and "Shure SM58" in page
    assert db_of(app).execute("SELECT COUNT(*) FROM items").fetchone()[0] == 0  # nothing saved yet

    r = admin.post(location)
    assert r.status_code == 302
    rows = {r["name"]: r for r in db_of(app).execute("SELECT * FROM items")}
    assert set(rows) == {"Shure SM58", "Stand", "Mixer"}
    assert rows["Shure SM58"]["quantity"] == 4 and rows["Shure SM58"]["unit_value"] == 99.9
    assert rows["Shure SM58"]["purchase_date"] == "2026-03-14"
    assert rows["Stand"]["quantity"] == 1 and rows["Stand"]["condition"] == "good"
    assert rows["Mixer"]["unit_value"] == 1234.5 and rows["Mixer"]["serial_number"] == "S123"
    assert all(r["supplier"] == "Muziker" and r["invoice_number"] == "FV-1" for r in rows.values())
    actions = [r[0] for r in db_of(app).execute("SELECT action FROM audit_log WHERE entity = 'item' ORDER BY id")]
    assert actions.count("create") == 3 and actions[-1] == "import"
    # the preview can't be used twice
    admin.post(location)
    assert db_of(app).execute("SELECT COUNT(*) FROM items").fetchone()[0] == 3


def test_import_xlsx_with_title_rows_and_total(admin, app):
    wb = Workbook()
    ws = wb.active
    ws.append(["Faktúra FV2026-0142"])
    ws.append(["Dodávateľ: Muziker"])
    ws.append([])
    ws.append(["Item", "Qty", "Total", "Invoice date", "Unknown column"])
    from datetime import datetime
    ws.append(["DI box", 2, 59.8, datetime(2026, 2, 1), "x"])
    buf = io.BytesIO()
    wb.save(buf)
    location = upload(admin, "invoice.xlsx", buf.getvalue())
    page = admin.get(location).get_data(as_text=True)
    assert "Unknown column" in page and "worked out from the total" in page
    admin.post(location)
    item = db_of(app).execute("SELECT * FROM items").fetchone()
    assert (item["name"], item["quantity"], item["unit_value"], item["purchase_date"]) == \
        ("DI box", 2, 29.9, "2026-02-01")


def test_import_txt_names_and_tabs(admin, app):
    upload_url = upload(admin, "list.txt", "Chalice\nPaten\n\nCandle holder\n".encode("cp1250"))
    admin.post(upload_url)
    upload_url = upload(admin, "tabs.txt", "name\tquantity\tlocation\nChair\t40\tHall\n".encode())
    admin.post(upload_url)
    names = sorted(r[0] for r in db_of(app).execute("SELECT name FROM items"))
    assert names == ["Candle holder", "Chair", "Chalice", "Paten"]
    assert db_of(app).execute("SELECT quantity, location FROM items WHERE name = 'Chair'"
                              ).fetchone()[:] == (40, "Hall")


def test_import_updates_only_filled_cells(admin, app):
    item_id = add_item(admin, "Projector", 1, category="AV")
    admin.post(f"/items/{item_id}/edit", {"name": "Projector", "quantity": "1", "condition": "good",
                                          "category": "AV", "serial_number": "P-1"})
    data = f"id,name,supplier,unit_value,serial_number\n{item_id},,Alza,489,\n999,,x,,\n".encode()
    location = upload(admin, "later.csv", data)
    page = admin.get(location).get_data(as_text=True)
    assert "No item with id 999." in page
    admin.post(location)
    item = db_of(app).execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    assert (item["name"], item["supplier"], item["unit_value"], item["serial_number"],
            item["category"]) == ("Projector", "Alza", 489.0, "P-1", "AV")
    change = db_of(app).execute("SELECT changes FROM audit_log WHERE entity = 'item' AND action ="
                                " 'update' ORDER BY id DESC").fetchone()[0]
    assert "Alza" in change and "Projector" not in change


def test_export_then_reimport_changes_nothing(admin, app):
    add_item(admin, "Bell", 2)
    exported = admin.get("/items/export.csv").get_data()
    location = upload(admin, "inventory.csv", exported)
    page = admin.get(location).get_data(as_text=True)
    assert "nothing to change" in page


def test_import_rejects_bad_files(admin, app):
    for name, data in (("a.xls", b"\xd0\xcf"), ("a.pdf", b"%PDF"), ("a.csv", b""),
                       ("a.csv", b"foo;bar\n1;2\n")):
        r = admin.post("/items/import/", {"file": (io.BytesIO(data), name)},
                       content_type="multipart/form-data")
        assert r.headers["Location"].endswith("/items/import/")
    member = login_as(app, admin, "mem", "member")
    assert member.get("/items/import/").status_code == 403


def test_templates_and_pages(admin, app):
    for lang in ("en", "sk"):
        admin.post(f"/language/{lang}", {"next": "/"})
        assert admin.get("/items/import/").status_code == 200
    csv_text = admin.get("/items/import/template.csv").get_data(as_text=True)
    assert csv_text.lstrip("﻿").startswith("name;quantity;category")
    wb = load_workbook(io.BytesIO(admin.get("/items/import/template.xlsx").get_data()))
    assert len(wb.sheetnames) == 2


def test_example_files_import_cleanly(admin, app):
    files = sorted(p for p in EXAMPLES.iterdir() if p.suffix in (".csv", ".xlsx", ".txt"))
    assert len(files) >= 5
    for path in files:
        if "update" in path.name:
            continue
        location = upload(admin, path.name, path.read_bytes())
        page = admin.get(location).get_data(as_text=True)
        assert "s-rejected" not in page, path.name
        assert "new items" in page
