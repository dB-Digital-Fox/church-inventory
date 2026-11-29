"""Sound technician requests.

A band leader (or a manager) asks a sound technician to run the sound for an event. The technician
accepts or declines. After accepting, the technician books the equipment for the event in one go
and tells the band leader when the booking is complete. Everyone involved gets a message at each
step and a reminder before the event.
"""
from datetime import datetime, timedelta

from flask import (Blueprint, abort, current_app, flash, g, redirect, render_template, request,
                   url_for)

from .. import audit
from ..auth import can, login_required, require
from ..db import get_db, transaction
from ..i18n import _, translate as tr
from ..notify import notify
from ..utils import fmt_local, now_local, parse_local_dt, to_int
from .events import load as load_event, participant_names
from .reservations import BASE_SQL as RES_SQL, annotate_clashes, find_clashes, managers

bp = Blueprint("sound", __name__, url_prefix="/sound")

ACTIVE = ("pending", "accepted")
STATUSES = ("pending", "accepted", "declined", "cancelled")

REQ_SQL = ("SELECT q.*, e.title AS event_title, e.event_date, e.start_time, e.end_time,"
           " e.location, e.archived AS event_archived, rb.full_name AS requester_name,"
           " t.full_name AS technician_name"
           " FROM tech_requests q JOIN events e ON e.id = q.event_id"
           " JOIN users rb ON rb.id = q.requested_by JOIN users t ON t.id = q.technician_id ")


def technicians(db):
    return db.execute("SELECT * FROM users WHERE active = 1 AND role = 'technician'"
                      " ORDER BY full_name").fetchall()


def load(db, rid):
    row = db.execute(REQ_SQL + "WHERE q.id = ?", (rid,)).fetchone()
    if row is None:
        abort(404)
    return row


def event_requests(db, event_id):
    return db.execute(REQ_SQL + "WHERE q.event_id = ? ORDER BY q.id DESC", (event_id,)).fetchall()


def active_request(db, event_id):
    return db.execute(REQ_SQL + "WHERE q.event_id = ? AND q.status IN ('pending','accepted')"
                      " ORDER BY q.id DESC LIMIT 1", (event_id,)).fetchone()


def is_event_technician(db, event_id, user_id):
    """True when this person, still a sound technician, accepted to do the sound for this event."""
    if not event_id or not user_id:
        return False
    return db.execute("SELECT 1 FROM tech_requests q JOIN users u ON u.id = q.technician_id"
                      " JOIN events e ON e.id = q.event_id"
                      " WHERE q.event_id = ? AND q.technician_id = ? AND q.status = 'accepted'"
                      " AND u.role = 'technician' AND u.active = 1 AND e.archived = 0",
                      (event_id, user_id)).fetchone() is not None


def booking_window(event_date):
    """Equipment for an event may be booked from the day before it to the day after it.

    Bookings a technician makes for their event are approved without a manager, so this keeps
    that shortcut to the event itself (not a whole month "for the event").
    """
    day = datetime.strptime(event_date, "%Y-%m-%d")
    return ((day - timedelta(days=1)).strftime("%Y-%m-%dT00:00"),
            (day + timedelta(days=2)).strftime("%Y-%m-%dT00:00"))


def within_event_window(db, event_id, start, end):
    event = db.execute("SELECT event_date FROM events WHERE id = ?", (event_id or 0,)).fetchone()
    if event is None or not start or not end:
        return False
    earliest, latest = booking_window(event["event_date"])
    return earliest <= start and end <= latest


def can_cancel(row):
    return (row["status"] in ACTIVE and g.user is not None
            and (row["requested_by"] == g.user["id"] or can("reservation.manage")))


def can_book(row):
    """The technician who accepted, or a manager helping out, can book the equipment."""
    if row["status"] != "accepted" or row["event_archived"] or g.user is None:
        return False
    if can("reservation.manage"):
        return True
    return row["technician_id"] == g.user["id"] and can("sound.respond")


def for_user(db, user, upcoming_only=False):
    """Requests this person deals with: sent to them, sent by them, or all for managers."""
    where, params = [], []
    if upcoming_only:
        where.append("e.event_date >= ? AND e.archived = 0 AND q.status IN ('pending','accepted')")
        params.append(now_local().strftime("%Y-%m-%d"))
    if not can("reservation.manage", user):
        where.append("(q.technician_id = ? OR q.requested_by = ?)")
        params += [user["id"], user["id"]]
    sql = REQ_SQL + ("WHERE " + " AND ".join(where) if where else "")
    order = " ORDER BY e.event_date, e.start_time" if upcoming_only \
        else " ORDER BY e.event_date DESC, q.id DESC"
    return db.execute(sql + order + " LIMIT 300", params).fetchall()


def event_bookings(db, event_id):
    return annotate_clashes(db, db.execute(
        RES_SQL + "WHERE r.event_id = ? AND r.status IN ('pending','approved','checked_out')"
        " ORDER BY i.name COLLATE NOCASE", (event_id,)).fetchall())


def _link(endpoint, **kw):
    base = current_app.config["BASE_URL"].rstrip("/") or request.host_url.rstrip("/")
    return f"{base}{url_for(endpoint, **kw)}"


def summary(row, lang=None):
    when = fmt_local(row["event_date"]) + (f" {row['start_time']}" if row["start_time"] else "")
    if row["end_time"]:
        when += f"–{row['end_time']}"
    return f"{row['event_title']}, {when}" + (f" · {row['location']}" if row["location"] else "")


def equipment_lines(bookings, lang=None):
    return "\n".join(f"• {b['item_name']} ×{b['quantity']}"
                     + (" (" + tr("waiting for approval", lang) + ")" if b["status"] == "pending"
                        else "") for b in bookings)


def _send(users, build):
    users = [u for u in users if u is not None and u["id"] != g.user["id"]]
    if users:
        notify(current_app._get_current_object(), users, build)


def _user(db, uid):
    return db.execute("SELECT * FROM users WHERE id = ? AND active = 1", (uid,)).fetchone()


@bp.route("/")
@login_required
def index():
    if not (can("sound.request") or can("sound.respond") or can("reports.view")):
        abort(403)
    db = get_db()
    return render_template("sound/index.html", upcoming=for_user(db, g.user, upcoming_only=True),
                           everything=for_user(db, g.user), technicians=technicians(db))


@bp.route("/request/<int:event_id>", methods=["POST"])
@require("sound.request")
def create(event_id):
    db = get_db()
    event = load_event(db, event_id)
    back = url_for("events.detail", event_id=event_id) + "#sound"
    if event["archived"]:
        abort(400)
    tech = db.execute("SELECT * FROM users WHERE id = ? AND active = 1 AND role = 'technician'",
                      (to_int(request.form.get("technician_id")) or 0,)).fetchone()
    if tech is None:
        flash(_("Choose a sound technician."), "error")
        return redirect(back)
    if active_request(db, event_id):
        flash(_("There is already an open sound request for this event."), "error")
        return redirect(back)
    needs = request.form.get("needs", "").strip()[:2000]
    now = audit.utcnow()
    with transaction(db):
        cur = db.execute(
            "INSERT INTO tech_requests (event_id, requested_by, technician_id, status, needs,"
            " created_at, created_by, updated_at, updated_by)"
            " VALUES (?, ?, ?, 'pending', ?, ?, ?, ?, ?)",
            (event_id, g.user["id"], tech["id"], needs, now, g.user["id"], now, g.user["id"]))
        rid = cur.lastrowid
        audit.record(db, "create", "tech_request", rid,
                     summary=f"{event['title']} — {tech['full_name']}",
                     after={"event_id": event_id, "technician_id": tech["id"], "needs": needs,
                            "status": "pending"})
    row = load(db, rid)
    link = _link("events.detail", event_id=event_id) + "#sound"
    _send([tech], lambda lang: (
        tr("Sound technician needed: {event}", lang, event=row["event_title"]),
        tr("{who} asks you to do the sound for:", lang, who=row["requester_name"]) + "\n"
        + summary(row, lang) + (f"\n{needs}" if needs else "") + "\n"
        + tr("Please accept or decline:", lang) + " " + link))
    flash(_("Request sent to {name}.", name=tech["full_name"]), "success")
    return redirect(back)


def _set_participant(db, event_id, user_id, present):
    """Keep the event's 'who took part' list in step with the technician's answer (audited)."""
    before = participant_names(db, event_id)
    if present:
        db.execute("INSERT OR IGNORE INTO event_participants (event_id, user_id) VALUES (?, ?)",
                   (event_id, user_id))
    else:
        db.execute("DELETE FROM event_participants WHERE event_id = ? AND user_id = ?",
                   (event_id, user_id))
    after = participant_names(db, event_id)
    if before != after:
        event = db.execute("SELECT title FROM events WHERE id = ?", (event_id,)).fetchone()
        audit.record(db, "update", "event", event_id, summary=event["title"],
                     before={"participants": before}, after={"participants": after})


@bp.route("/<int:rid>/respond", methods=["POST"])
@require("sound.respond")
def respond(rid):
    db = get_db()
    row = load(db, rid)
    back = url_for("events.detail", event_id=row["event_id"]) + "#sound"
    if row["technician_id"] != g.user["id"]:
        abort(403)
    action = request.form.get("action")
    allowed = {"accept": ({"pending"}, "accepted"), "decline": ({"pending", "accepted"}, "declined")}
    if action not in allowed:
        abort(400)
    if row["status"] not in allowed[action][0] or row["event_archived"]:
        flash(_("This action is not possible in the current state."), "error")
        return redirect(back)
    status = allowed[action][1]
    note = request.form.get("note", "").strip()[:2000]
    with transaction(db):
        db.execute("UPDATE tech_requests SET status = ?, response_note = ?, responded_at = ?,"
                   " updated_at = ?, updated_by = ? WHERE id = ?",
                   (status, note, audit.utcnow(), audit.utcnow(), g.user["id"], rid))
        audit.record(db, action, "tech_request", rid,
                     summary=f"{row['event_title']} — {row['technician_name']}",
                     before={"status": row["status"], "response_note": row["response_note"]},
                     after={"status": status, "response_note": note})
        _set_participant(db, row["event_id"], g.user["id"], status == "accepted")
    link = _link("events.detail", event_id=row["event_id"]) + "#sound"
    was_accepted = row["status"] == "accepted"
    if status == "accepted":
        subject = "Sound technician accepted: {event}"
        line = "{who} will do the sound for:"
    elif was_accepted:
        subject = "Sound technician cancelled: {event}"
        line = "{who} can no longer do the sound for:"
    else:
        subject = "Sound technician declined: {event}"
        line = "{who} cannot do the sound for:"
    _send([_user(db, row["requested_by"])], lambda lang: (
        tr(subject, lang, event=row["event_title"]),
        tr(line, lang, who=row["technician_name"]) + "\n" + summary(row, lang)
        + (f"\n{note}" if note else "") + "\n" + link))
    if status == "accepted":
        flash(_("Accepted. Now book the equipment for the event."), "success")
        return redirect(url_for("sound.equipment", rid=rid))
    flash(_("Answer sent."), "success")
    return redirect(back)


@bp.route("/<int:rid>/cancel", methods=["POST"])
@login_required
def cancel(rid):
    db = get_db()
    row = load(db, rid)
    if not can_cancel(row):
        abort(403)
    with transaction(db):
        db.execute("UPDATE tech_requests SET status = 'cancelled', updated_at = ?, updated_by = ?"
                   " WHERE id = ?", (audit.utcnow(), g.user["id"], rid))
        audit.record(db, "cancel", "tech_request", rid,
                     summary=f"{row['event_title']} — {row['technician_name']}",
                     before={"status": row["status"]}, after={"status": "cancelled"})
        if row["status"] == "accepted":
            _set_participant(db, row["event_id"], row["technician_id"], False)
    link = _link("events.detail", event_id=row["event_id"]) + "#sound"
    who = g.user["full_name"]
    _send([_user(db, row["technician_id"])], lambda lang: (
        tr("Sound request cancelled: {event}", lang, event=row["event_title"]),
        tr("{who} no longer needs a sound technician for:", lang, who=who) + "\n"
        + summary(row, lang) + "\n" + link))
    flash(_("Request cancelled."), "success")
    return redirect(url_for("events.detail", event_id=row["event_id"]) + "#sound")


def default_window(row):
    """From an hour before the event (sound check) to an hour after it ends."""
    day = row["event_date"]
    try:
        start = datetime.strptime(f"{day}T{row['start_time'] or '09:00'}", "%Y-%m-%dT%H:%M")
        start -= timedelta(hours=1)
        if row["end_time"]:
            end = datetime.strptime(f"{day}T{row['end_time']}", "%Y-%m-%dT%H:%M") + timedelta(hours=1)
        else:
            end = start + timedelta(hours=4)
    except ValueError:
        return f"{day}T08:00", f"{day}T22:00"
    if end <= start:
        end = start + timedelta(hours=4)
    return start.strftime("%Y-%m-%dT%H:%M"), end.strftime("%Y-%m-%dT%H:%M")


def bookable_items(db, category=""):
    sql = ("SELECT * FROM items WHERE archived = 0 AND reservable = 1 AND kind = 'item'"
           " AND quantity > 0")
    params = []
    if category:
        sql += " AND category = ?"
        params.append(category)
    return db.execute(sql + " ORDER BY category COLLATE NOCASE, name COLLATE NOCASE",
                      params).fetchall()


@bp.route("/<int:rid>/equipment", methods=["GET", "POST"])
@login_required
def equipment(rid):
    """Book several pieces of equipment for the event in one form."""
    db = get_db()
    row = load(db, rid)
    if not can_book(row):
        abort(403)
    start, end = default_window(row)
    if request.method == "POST":
        start = parse_local_dt(request.form.get("start_at", "")) or ""
        end = parse_local_dt(request.form.get("end_at", "")) or ""
    category = request.args.get("category", request.form.get("category", ""))
    items = bookable_items(db, category)
    if request.method == "POST":
        if not start or not end or end <= start:
            flash(_("Enter a valid start and end.") + " " + _("The end must be after the start."),
                  "error")
            return redirect(url_for("sound.equipment", rid=rid, category=category))
        earliest, latest = booking_window(row["event_date"])
        if start < earliest or end > latest:
            flash(_("Equipment for this event can be booked from {start} to {end}. For other times "
                    "use a normal reservation.", start=fmt_local(earliest), end=fmt_local(latest)),
                  "error")
            return redirect(url_for("sound.equipment", rid=rid, category=category))
        wanted = []
        by_id = {i["id"]: i for i in bookable_items(db)}
        for key, value in request.form.items():
            if not key.startswith("qty_"):
                continue
            item = by_id.get(to_int(key[4:]))
            qty = to_int(value, 0, minimum=0)
            if item and qty:
                wanted.append((item, min(qty, item["quantity"])))
        if not wanted:
            flash(_("Enter a quantity for at least one item."), "error")
            return redirect(url_for("sound.equipment", rid=rid, category=category))
        made, clashes = [], []
        now = audit.utcnow()
        purpose = _("Sound") + ": " + row["event_title"]
        with transaction(db):
            for item, qty in wanted:
                clash = find_clashes(db, item["id"], start, end, qty)["clash"]
                status = "pending" if clash else "approved"
                cur = db.execute(
                    "INSERT INTO reservations (item_id, user_id, event_id, quantity, start_at, end_at,"
                    " purpose, status, created_at, created_by, updated_at, updated_by) VALUES"
                    " (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (item["id"], row["technician_id"], row["event_id"], qty, start, end, purpose,
                     status, now, g.user["id"], now, g.user["id"]))
                audit.record(db, "create", "reservation", cur.lastrowid,
                             summary=f"{item['name']} ×{qty} — {row['technician_name']}"
                                     + (" [CLASH]" if clash else ""),
                             after={"item_id": item["id"], "user_id": row["technician_id"],
                                    "event_id": row["event_id"], "quantity": qty,
                                    "start_at": start, "end_at": end, "purpose": purpose,
                                    "status": status})
                made.append((item["name"], qty))
                if clash:
                    clashes.append((item["name"], qty))
        link = _link("events.detail", event_id=row["event_id"]) + "#sound"
        who = g.user["full_name"]  # messages are built in a background thread, without g

        def build(lang):
            body = tr("{who} booked equipment for:", lang, who=who) + "\n" \
                + summary(row, lang) + "\n" + "\n".join(f"• {n} ×{q}" for n, q in made)
            if clashes:
                body += "\n⚠ " + tr("These clash with other reservations and wait for approval:",
                                    lang) + "\n" + "\n".join(f"• {n} ×{q}" for n, q in clashes)
            return tr("Equipment booked for {event}", lang, event=row["event_title"]), body + "\n" + link
        _send(managers(db), build)
        if clashes:
            flash(_("{n} items clash with other reservations. They wait for a manager's approval.",
                    n=len(clashes)), "warning")
        flash(_("{n} items booked.", n=len(made)), "success")
        return redirect(url_for("sound.equipment", rid=rid, category=category))

    rows = []
    for item in items:
        info = find_clashes(db, item["id"], start, end, 0)
        rows.append({"item": item, "available": info["available"]})
    cats = [r[0] for r in db.execute(
        "SELECT DISTINCT category FROM items WHERE archived = 0 AND reservable = 1 AND kind = 'item'"
        " AND category != '' ORDER BY category COLLATE NOCASE")]
    return render_template("sound/equipment.html", req=row, rows=rows, start=start, end=end,
                           cats=cats, category=category,
                           bookings=event_bookings(db, row["event_id"]))


@bp.route("/<int:rid>/done", methods=["POST"])
@login_required
def done(rid):
    """The technician says the booking is complete; the band leader gets the list."""
    db = get_db()
    row = load(db, rid)
    if not can_book(row):
        abort(403)
    bookings = event_bookings(db, row["event_id"])
    note = request.form.get("note", "").strip()[:2000]
    with transaction(db):
        db.execute("UPDATE tech_requests SET booking_done = 1, updated_at = ?, updated_by = ?"
                   " WHERE id = ?", (audit.utcnow(), g.user["id"], rid))
        audit.record(db, "booking_done", "tech_request", rid,
                     summary=f"{row['event_title']} — {len(bookings)}",
                     before={"booking_done": row["booking_done"]}, after={"booking_done": 1})
    link = _link("events.detail", event_id=row["event_id"]) + "#sound"
    _send([_user(db, row["requested_by"])], lambda lang: (
        tr("Equipment ready for {event}", lang, event=row["event_title"]),
        tr("{who} booked this equipment for:", lang, who=row["technician_name"]) + "\n"
        + summary(row, lang) + "\n" + (equipment_lines(bookings, lang) or "—")
        + (f"\n{note}" if note else "") + "\n" + link))
    flash(_("The band leader has been told the equipment is booked."), "success")
    return redirect(url_for("events.detail", event_id=row["event_id"]) + "#sound")


# --- daily reminders (called from the scheduler) ----------------------------------------------

def daily_reminders(db, today):
    """Return (user_row, build) pairs for the scheduler to deliver.

    - technician: the day before an accepted event (with the equipment list, or a nudge to book it)
    - technician: an unanswered request for an event in the next 3 days
    - band leader: still no answer two days before the event
    """
    out = []
    day = datetime.strptime(today, "%Y-%m-%d")
    tomorrow = (day + timedelta(days=1)).strftime("%Y-%m-%d")
    in_two = (day + timedelta(days=2)).strftime("%Y-%m-%d")
    in_three = (day + timedelta(days=3)).strftime("%Y-%m-%d")
    base = current_app.config.get("BASE_URL", "").rstrip("/")

    def link(r):
        return f"\n{base}/events/{r['event_id']}#sound" if base else ""

    def person(uid):
        return db.execute("SELECT * FROM users WHERE id = ? AND active = 1", (uid,)).fetchone()

    rows = db.execute(REQ_SQL + "WHERE e.archived = 0 AND q.status IN ('pending','accepted')"
                      " AND e.event_date BETWEEN ? AND ?", (tomorrow, in_three)).fetchall()
    for r in rows:
        if r["status"] == "accepted" and r["event_date"] == tomorrow:
            bookings = event_bookings(db, r["event_id"])
            tech = person(r["technician_id"])
            if tech:
                out.append((tech, lambda lang, r=r, b=bookings: (
                    tr("Reminder: you do the sound tomorrow", lang),
                    summary(r, lang) + "\n"
                    + (equipment_lines(b, lang) if b
                       else "⚠ " + tr("No equipment is booked yet.", lang)) + link(r))))
        elif r["status"] == "pending":
            tech = person(r["technician_id"])
            if tech:
                out.append((tech, lambda lang, r=r: (
                    tr("Waiting for your answer: sound for {event}", lang, event=r["event_title"]),
                    tr("{who} asks you to do the sound for:", lang, who=r["requester_name"]) + "\n"
                    + summary(r, lang) + link(r))))
            if r["event_date"] == in_two:
                leader = person(r["requested_by"])
                if leader:
                    out.append((leader, lambda lang, r=r: (
                        tr("No answer yet from the sound technician", lang),
                        tr("{who} has not answered yet for:", lang, who=r["technician_name"]) + "\n"
                        + summary(r, lang) + link(r))))
    return out
