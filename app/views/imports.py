"""Import inventory from CSV, Excel and text files, with a preview before anything is saved."""
import io
import json
import os
import secrets
import time

from flask import (Blueprint, Response, abort, current_app, flash, g, redirect, render_template,
                   request, url_for)

from .. import audit, importer, xlsx
from ..auth import require
from ..db import get_db, transaction
from ..i18n import _
from ..utils import SafeCsvWriter, parse_date

bp = Blueprint("imports", __name__, url_prefix="/items/import")

KEEP_SECONDS = 24 * 3600

FILE_ERRORS = {
    "empty": "The file is empty.",
    "xlsx": "The Excel file could not be read. Save it again as .xlsx and retry.",
    "xls": "Old Excel files (.xls) are not supported. In Excel choose Save as → Excel Workbook (.xlsx), or CSV.",
    "type": "Upload a .csv, .xlsx or .txt file.",
    "header": "No header row was found. The first row should name the columns, e.g. name; quantity; category.",
    "too_many": "The file has more than 5000 rows. Split it into smaller files.",
    "too_big": "The file is larger than 10 MB. Split it into smaller files.",
}


def _dir():
    path = os.path.join(current_app.config["DATA_DIR"], "imports")
    os.makedirs(path, exist_ok=True)
    return path


def _cleanup():
    now = time.time()
    for name in os.listdir(_dir()):
        full = os.path.join(_dir(), name)
        try:
            if now - os.path.getmtime(full) > KEEP_SECONDS:
                os.remove(full)
        except OSError:
            pass


def _path(token):
    if not token or not token.replace("-", "").replace("_", "").isalnum():
        abort(404)
    return os.path.join(_dir(), f"{token}.json")


def _load(token):
    try:
        with open(_path(token), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        flash(_("This preview has expired. Upload the file again."), "error")
        return None
    if data.get("user_id") != g.user["id"]:
        abort(403)
    return data


def field_label(field):
    labels = {
        "id": _("Inventory number"), "name": _("Name"), "quantity": _("Quantity"),
        "category": _("Category"), "location": _("Location"), "serial_number": _("Serial number"),
        "purchase_date": _("Acquired on"), "unit_value": _("Value of one piece (€)"),
        "total_value": _("Line total (€)"), "supplier": _("Supplier"),
        "invoice_number": _("Invoice number"), "condition": _("Condition"),
        "description": _("Description / notes"), "kind": _("Type of record"),
        "acquisition": _("How it was acquired"), "donor": _("Donor (if donated)"),
        "useful_life_years": _("Useful life (years, 0 = not depreciated)"),
        "reservable": _("Can be reserved / borrowed"), "purchase_value": _("Price note / invoice"),
    }
    return labels.get(field, field)


def column_groups():
    return [
        (_("Required"), importer.REQUIRED),
        (_("Recommended"), importer.RECOMMENDED),
        (_("From the invoice (optional)"), importer.FROM_INVOICE),
        (_("Can be added later"), importer.LATER),
    ]


@bp.route("/", methods=["GET", "POST"])
@require("items.import")
def upload():
    if request.method == "POST":
        fs = request.files.get("file")
        if not fs or not fs.filename:
            flash(_("Choose a file."), "error")
            return redirect(url_for("imports.upload"))
        common = {k: request.form.get(k, "").strip() for k in importer.COMMON_FIELDS}
        if common["purchase_date"] and not parse_date(common["purchase_date"]):
            common["purchase_date"] = ""
        try:
            rows = importer.read_file(fs.filename, fs.read(importer.MAX_FILE_BYTES + 1))
            mapping, records, notes = importer.to_records(rows)
        except importer.ImportError_ as exc:
            flash(_(FILE_ERRORS.get(str(exc), FILE_ERRORS["type"])), "error")
            return redirect(url_for("imports.upload"))
        if not records:
            flash(_("The file has a header but no rows."), "error")
            return redirect(url_for("imports.upload"))
        _cleanup()
        token = secrets.token_urlsafe(16)
        with open(_path(token), "w", encoding="utf-8") as f:
            json.dump({"user_id": g.user["id"], "filename": os.path.basename(fs.filename)[:200],
                       "mapping": mapping, "records": records, "notes": notes, "common": common},
                      f, ensure_ascii=False, default=str)
        return redirect(url_for("imports.preview", token=token))
    return render_template("imports/upload.html", groups=column_groups(), field_label=field_label,
                           aliases=importer.COLUMNS)


@bp.route("/<token>")
@require("items.import")
def preview(token):
    data = _load(token)
    if data is None:
        return redirect(url_for("imports.upload"))
    rows = importer.validate(get_db(), data["records"], data["common"])
    counts = {a: sum(1 for r in rows if r["action"] == a) for a in ("create", "update", "skip")}
    counts["errors"] = sum(1 for r in rows if r["errors"])
    counts["warnings"] = sum(1 for r in rows if r["warnings"])
    shown = [f for f in ("name", "quantity", "category", "location", "serial_number",
                         "purchase_date", "unit_value", "supplier", "invoice_number", "condition")]
    return render_template("imports/preview.html", token=token, data=data, rows=rows,
                           counts=counts, shown=shown, field_label=field_label,
                           ignored=[h for h, f in data["mapping"] if not f and h],
                           common=[(k, v) for k, v in data["common"].items() if v])


@bp.route("/<token>", methods=["POST"])
@require("items.import")
def commit(token):
    data = _load(token)
    if data is None:
        return redirect(url_for("imports.upload"))
    db = get_db()
    created = updated = 0
    with transaction(db):
        # Validated again inside the transaction, so the result matches the database right now.
        rows = importer.validate(db, data["records"], data["common"])
        now = audit.utcnow()
        source = f"import: {data['filename']}"
        for r in rows:
            values = r["data"]
            if r["action"] == "create":
                cols = list(values)
                cur = db.execute(
                    f"INSERT INTO items ({', '.join(cols)}, created_at, created_by, updated_at,"
                    f" updated_by) VALUES ({', '.join(':' + c for c in cols)}, :now, :uid, :now, :uid)",
                    dict(values, now=now, uid=g.user["id"]))
                audit.record(db, "create", "item", cur.lastrowid,
                             summary=f"{values['name']} ({source})", after=values)
                created += 1
            elif r["action"] == "update":
                item = db.execute("SELECT * FROM items WHERE id = ?", (r["item_id"],)).fetchone()
                sets = ", ".join(f"{c} = :{c}" for c in values)
                db.execute(f"UPDATE items SET {sets}, updated_at = :now, updated_by = :uid"
                           " WHERE id = :id", dict(values, now=now, uid=g.user["id"], id=item["id"]))
                audit.record(db, "update", "item", item["id"],
                             summary=f"{values.get('name', item['name'])} ({source})",
                             before={k: item[k] for k in values}, after=values)
                updated += 1
        skipped = len(rows) - created - updated
        audit.record(db, "import", "item", None,
                     summary=f"{data['filename']}: +{created}, ~{updated}, -{skipped}", changes={})
    try:
        os.remove(_path(token))
    except OSError:
        pass
    flash(_("Import finished: {c} added, {u} updated, {s} skipped.", c=created, u=updated,
            s=skipped), "success")
    return redirect(url_for("items.index"))


EXAMPLE_ROWS = [
    ["Shure SM58", 4, "Audio", "Sound cabinet", "", "2026-03-14", "99,00", "Muziker", "FV2026-0142",
     "good", ""],
    ["XLR cable 10 m", 12, "Audio", "Sound cabinet", "", "2026-03-14", "8,90", "Muziker",
     "FV2026-0142", "", ""],
    ["Behringer X32 Compact", 1, "Audio", "Choir loft", "S1234567890", "", "", "", "", "",
     "price and invoice can be added later"],
]


@bp.route("/template.csv")
@require("items.import")
def template_csv():
    out = io.StringIO()
    w = SafeCsvWriter(out, delimiter=";")
    w.writerow(importer.TEMPLATE_COLUMNS)
    w.writerows(EXAMPLE_ROWS)
    return Response("﻿" + out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=inventory-import.csv"})


@bp.route("/template.xlsx")
@require("items.import")
def template_xlsx():
    wb = xlsx.new_workbook()
    xlsx.sheet(wb, _("Inventory"), list(importer.TEMPLATE_COLUMNS), EXAMPLE_ROWS, first=True)
    help_rows = []
    for title, fields in column_groups():
        for f in fields:
            help_rows.append([importer.COLUMNS[f][0], title, field_label(f),
                              ", ".join(importer.COLUMNS[f][1:6])])
    xlsx.sheet(wb, _("Columns"), [_("Column"), _("Needed?"), _("Meaning"), _("Also understood")],
               help_rows)
    return xlsx.response(wb, "inventory-import.xlsx")
