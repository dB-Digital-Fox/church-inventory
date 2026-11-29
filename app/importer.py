"""Reading inventory from CSV, Excel (.xlsx) and delimited text files.

The importer is forgiving on purpose, because files often come from a PDF invoice converted by a
tool or by hand:

- column headers can be English or Slovak, with or without diacritics, in any order and case
  ("Názov", "nazov", "Item name", "name" all mean the item's name);
- the header row doesn't have to be the first row (invoice title lines above it are skipped);
- numbers can use a decimal comma or point and a currency sign ("1 234,50 €", "1,234.50");
- dates can be 2026-03-14, 14.3.2026, 14. 3. 2026 or 14/03/2026, or real Excel dates;
- a .txt file with one name per line and no header is a list of names.

Only the name is required. Everything else can be filled in later, by hand or by importing a file
with an "id" column (export the inventory as CSV, fill in the gaps, import it again).
"""
import csv
import io
import re
import unicodedata
from datetime import date, datetime, timedelta

from .assets import ACQUISITIONS

MAX_ROWS = 5000
# Hard limits while reading, so a small file that unpacks into millions of cells (an .xlsx is a
# zip file) can't eat the memory of a Raspberry Pi.
MAX_READ_ROWS = MAX_ROWS + 100
MAX_COLUMNS = 60
MAX_CELL = 5000
MAX_FILE_BYTES = 10 * 1024 * 1024

# canonical field -> header spellings (compared after normalising: lower case, no diacritics,
# punctuation turned into spaces). The first spelling is the one used in templates and docs.
COLUMNS = {
    "id": ["id", "item id", "id polozky"],
    "name": ["name", "item", "item name", "product", "nazov", "nazov polozky", "polozka",
             "predmet", "tovar", "artikel"],
    "quantity": ["quantity", "qty", "pcs", "pieces", "count", "mnozstvo", "pocet", "pocet ks", "ks",
                 "mn"],
    "category": ["category", "group", "kategoria", "skupina", "druh"],
    "location": ["location", "place", "room", "umiestnenie", "miesto", "miestnost", "ulozenie"],
    "serial_number": ["serial_number", "serial number", "serial", "serial no", "s n", "sn",
                      "seriove cislo", "vyrobne cislo", "v c", "vc", "imei"],
    "purchase_date": ["purchase_date", "purchase date", "date", "invoice date", "bought", "acquired",
                      "acquired on", "datum", "datum nakupu", "datum vystavenia", "datum dodania",
                      "datum nadobudnutia", "zakupene"],
    "unit_value": ["unit_value", "unit price", "price", "price per unit", "unit cost", "value",
                   "cena", "cena za ks", "cena za kus", "cena za mj", "jednotkova cena", "j cena",
                   "hodnota", "cena ks"],
    "total_value": ["total_value", "total", "total price", "line total", "amount", "sum", "spolu",
                    "celkom", "cena spolu", "cena celkom", "suma", "celkova cena"],
    "supplier": ["supplier", "vendor", "seller", "shop", "store", "dodavatel", "predajca", "obchod"],
    "invoice_number": ["invoice_number", "invoice number", "invoice", "invoice no", "invoice nr",
                       "faktura", "cislo faktury", "c faktury", "doklad", "cislo dokladu",
                       "variabilny symbol", "vs"],
    "condition": ["condition", "state", "stav"],
    "description": ["description", "notes", "note", "comment", "popis", "poznamka", "poznamky"],
    "kind": ["kind", "record type", "typ zaznamu"],
    "acquisition": ["acquisition", "acquired how", "how acquired", "nadobudnutie",
                    "sposob nadobudnutia"],
    "donor": ["donor", "donated by", "darca", "daroval"],
    "useful_life_years": ["useful_life_years", "useful life", "useful life years", "life years",
                          "zivotnost", "zivotnost roky", "doba odpisovania"],
    "reservable": ["reservable", "can be reserved", "bookable", "rezervovatelne", "da sa pozicat"],
    "purchase_value": ["purchase_value", "price note", "invoice note", "poznamka k cene"],
}

REQUIRED = ("name",)
# Shown in the docs and on the import page, in this order.
RECOMMENDED = ("quantity", "category", "location")
FROM_INVOICE = ("supplier", "invoice_number", "purchase_date", "unit_value", "total_value",
                "serial_number")
LATER = ("condition", "description", "kind", "acquisition", "donor", "useful_life_years",
         "reservable", "purchase_value")
TEMPLATE_COLUMNS = ("name", "quantity", "category", "location", "serial_number", "purchase_date",
                    "unit_value", "supplier", "invoice_number", "condition", "description")

# Values that can be applied to every row on the upload form (typical invoice header data).
COMMON_FIELDS = ("supplier", "invoice_number", "purchase_date", "category", "location")

CONDITION_WORDS = {
    "good": ["good", "new", "ok", "dobry", "dobre", "novy", "nove", "vyborny", "funkcny"],
    "fair": ["fair", "used", "worn", "zachovaly", "pouzivany", "opotrebovany", "uspokojivy"],
    "damaged": ["damaged", "poskodeny", "poskodene"],
    "broken": ["broken", "not working", "pokazeny", "nefunkcny", "rozbity"],
    "missing": ["missing", "lost", "chyba", "nezvestny", "strateny"],
}
KIND_WORDS = {"item": ["item", "vec", "predmet", "polozka"],
              "space": ["space", "room", "miestnost", "priestor"]}
ACQUISITION_WORDS = {"purchase": ["purchase", "bought", "kupa", "nakup", "kupene"],
                     "donation": ["donation", "gift", "dar", "darovane"],
                     "other": ["other", "ine", "ina"]}
YES = {"1", "yes", "y", "true", "x", "ano", "a", "ok"}
NO = {"0", "no", "n", "false", "nie"}


def norm(text):
    text = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-z0-9]+", " ", text.lower())
    return " ".join(text.split())


# Words in headers that don't change the meaning: "Cena za ks (EUR) s DPH" == "cena za ks".
NOISE = {"eur", "euro", "s", "bez", "dph", "vat", "incl", "excl", "with", "without", "v", "in",
         "the", "of", "c"}

_ALIASES = {}
for _field, _names in COLUMNS.items():
    for _name in _names:
        _ALIASES.setdefault(norm(_name), _field)


def match_column(header):
    key = norm(header)
    if not key:
        return None
    if key in _ALIASES:
        return _ALIASES[key]
    stripped = " ".join(w for w in key.split() if w not in NOISE)
    return _ALIASES.get(stripped)


# --- reading files ---------------------------------------------------------------------------

class ImportError_(ValueError):
    """A problem with the whole file (shown to the person, nothing is imported)."""


def decode(data):
    for enc in ("utf-8-sig", "cp1250"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def _delimiter(text):
    sample = "\n".join(text.splitlines()[:20])
    try:
        return csv.Sniffer().sniff(sample, delimiters=";,\t|").delimiter
    except csv.Error:
        counts = {d: sample.count(d) for d in ("\t", ";", ",", "|")}
        best = max(counts, key=counts.get)
        return best if counts[best] else None


def read_text(data):
    text = decode(data)
    if not text.strip():
        raise ImportError_("empty")
    delim = _delimiter(text)
    if delim is None:
        lines = text.splitlines()
        if len(lines) > MAX_READ_ROWS:
            raise ImportError_("too_many")
        return [[line[:MAX_CELL]] for line in lines]
    rows = []
    reader = csv.reader(io.StringIO(text), delimiter=delim)
    try:
        for row in reader:
            if len(rows) >= MAX_READ_ROWS:
                raise ImportError_("too_many")
            rows.append([c[:MAX_CELL] for c in row[:MAX_COLUMNS]])
    except csv.Error as exc:  # e.g. a field over the csv module's size limit
        raise ImportError_("type") from exc
    return rows


MAX_XLSX_UNPACKED = 200 * 1024 * 1024


def _check_zip(data):
    """Refuse an .xlsx whose parts unpack to far more than any real inventory (a "zip bomb")."""
    import zipfile
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            infos = z.infolist()
    except (zipfile.BadZipFile, ValueError) as exc:
        raise ImportError_("xlsx") from exc
    if len(infos) > 1000 or sum(i.file_size for i in infos) > MAX_XLSX_UNPACKED:
        raise ImportError_("xlsx")


def read_xlsx(data):
    from openpyxl import load_workbook
    _check_zip(data)
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001 - openpyxl raises many kinds of errors
        raise ImportError_("xlsx") from exc
    try:
        best = None
        for ws in wb.worksheets[:10]:
            rows = []
            for r in ws.iter_rows(values_only=True, max_col=MAX_COLUMNS):
                if len(rows) >= MAX_READ_ROWS:
                    raise ImportError_("too_many")
                rows.append([c[:MAX_CELL] if isinstance(c, str) else c for c in r])
            if best is None:
                best = rows
            if find_header(rows) is not None:
                return rows
        return best or []
    finally:
        wb.close()


def read_file(filename, data):
    if len(data) > MAX_FILE_BYTES:
        raise ImportError_("too_big")
    ext = (filename or "").rsplit(".", 1)[-1].lower() if "." in (filename or "") else ""
    if ext in ("xlsx", "xlsm"):
        return read_xlsx(data)
    if ext == "xls":
        raise ImportError_("xls")
    if ext in ("csv", "txt", "tsv", "tab", "text", ""):
        if data[:2] == b"PK":  # an .xlsx renamed
            return read_xlsx(data)
        return read_text(data)
    raise ImportError_("type")


def _cell_text(value):
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    text = str(value).strip()
    if len(text) > 1 and text[0] == "'" and text[1] in "=+-@":
        text = text[1:]  # our own CSV export protects such text with an apostrophe
    return text


def find_header(rows):
    """Index of the first row (of the first 25) that names an item column."""
    for i, row in enumerate(rows[:25]):
        fields = [match_column(_cell_text(c)) for c in row]
        if "name" in fields or ("description" in fields and fields.count(None) < len(fields) - 1) \
                or ("id" in fields and len([f for f in fields if f]) >= 2):
            return i
    return None


def to_records(rows):
    """rows of cells -> (mapping info, list of {field: raw value}, notes).

    mapping: list of (header text, field or None) in file order.
    """
    rows = [r for r in rows if any(_cell_text(c) for c in r)]
    if not rows:
        raise ImportError_("empty")
    notes = []
    header_at = find_header(rows)
    if header_at is None:
        if max(len(r) for r in rows) == 1 or all(len([c for c in r if _cell_text(c)]) == 1
                                                 for r in rows):
            # A plain list of names.
            names = [[next(_cell_text(c) for c in r if _cell_text(c))] for r in rows]
            return [("", "name")], [{"name": n[0]} for n in names], ["names_only"]
        raise ImportError_("header")
    header = [_cell_text(c) for c in rows[header_at]]
    fields, seen = [], set()
    for h in header:
        f = match_column(h)
        if f in seen:
            f = None  # a second "price" column etc. is ignored rather than guessed
        if f:
            seen.add(f)
        fields.append(f)
    if "name" not in seen and "description" in seen and "id" not in seen:
        fields = ["name" if f == "description" else f for f in fields]
        notes.append("description_as_name")
    mapping = list(zip(header, fields))
    records = []
    for r in rows[header_at + 1:]:
        rec = {}
        for idx, field in enumerate(fields):
            if field and idx < len(r):
                value = r[idx]
                if isinstance(value, (datetime, date)):
                    rec[field] = value.strftime("%Y-%m-%d")
                else:
                    text = _cell_text(value)
                    if text:
                        rec[field] = value if isinstance(value, (int, float)) else text
        if rec:
            records.append(rec)
    if len(records) > MAX_ROWS:
        raise ImportError_("too_many")
    return mapping, records, notes


# --- values ----------------------------------------------------------------------------------

def parse_number(value):
    """'1 234,50 €' / '1,234.50' / 12 -> float; '' -> None; raises ValueError."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = re.sub(r"[^\d,.\-]", "", str(value))
    if not re.search(r"\d", text):
        raise ValueError(value)
    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif text.count(",") == 1:
        text = text.replace(",", ".")
    elif text.count(",") > 1:
        text = text.replace(",", "")
    elif text.count(".") > 1:
        text = text.replace(".", "")
    return float(text)


DATE_FORMATS = ("%Y-%m-%d", "%d.%m.%Y", "%d.%m.%y", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d", "%Y.%m.%d",
                "%Y-%m-%d %H:%M:%S", "%d.%m.%Y %H:%M", "%d.%m.%Y %H:%M:%S")


def parse_any_date(value):
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, (int, float)) and 20000 < value < 80000:  # Excel serial day number
        return (datetime(1899, 12, 30) + timedelta(days=int(value))).strftime("%Y-%m-%d")
    text = re.sub(r"\s+", "", str(value)) if "." in str(value) else str(value).strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    raise ValueError(value)


def _word(value, table):
    key = norm(value)
    for code, words in table.items():
        if key == code or key in words:
            return code
    raise ValueError(value)


# --- validation ------------------------------------------------------------------------------

def validate(db, records, common=None):
    """Check every record against the database. Returns a list of row dicts:

    {line, action ('create'|'update'|'skip'), data (fields to write), errors, warnings, item_name}
    Row numbers count data rows from 1, so they match what people see in the preview.
    """
    from .i18n import _
    common = {k: v for k, v in (common or {}).items() if v not in (None, "")}
    existing_serials = {}
    for r in db.execute("SELECT id, name, serial_number FROM items WHERE serial_number != ''"):
        existing_serials.setdefault(r["serial_number"].strip().lower(), r)
    seen_serials = {}
    out = []
    for n, rec in enumerate(records, 1):
        rec = dict(rec)
        for k, v in common.items():
            if rec.get(k) in (None, ""):
                rec[k] = v
        errors, warnings, data = [], [], {}
        item = None
        if rec.get("id") not in (None, ""):
            try:
                item_id = int(parse_number(rec["id"]))
            except (TypeError, ValueError):
                item_id = None
            item = item_id and db.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
            if not item:
                errors.append(_("No item with id {id}.", id=rec["id"]))
        action = "update" if item else "create"

        for field in ("name", "category", "location", "serial_number", "supplier", "invoice_number",
                      "description", "donor", "purchase_value"):
            if rec.get(field) not in (None, ""):
                data[field] = str(rec[field]).strip()[:500 if field != "description" else 5000]
        if action == "create" and not data.get("name") and not errors:
            errors.append(_("The name is missing."))

        qty = None
        if rec.get("quantity") not in (None, ""):
            try:
                q = parse_number(rec["quantity"])
                if q is None or q < 0 or q != int(q):
                    raise ValueError
                qty = int(q)
                data["quantity"] = qty
            except (TypeError, ValueError):
                errors.append(_("Quantity “{v}” is not a whole number.", v=rec["quantity"]))
        elif action == "create":
            data["quantity"] = qty = 1

        try:
            unit = parse_number(rec.get("unit_value"))
            if unit is not None and unit < 0:
                raise ValueError
        except ValueError:
            unit = None
            errors.append(_("Price “{v}” is not a number.", v=rec["unit_value"]))
        try:
            total = parse_number(rec.get("total_value"))
        except ValueError:
            total = None
            warnings.append(_("Total “{v}” is not a number and was ignored.", v=rec["total_value"]))
        pieces = qty if qty is not None else (item["quantity"] if item else 1)
        if unit is None and total is not None and pieces:
            unit = total / pieces
            warnings.append(_("Price per piece worked out from the total: {v}.",
                              v=f"{unit:.2f}".replace(".", ",")))
        elif unit is not None and total is not None and pieces \
                and abs(unit * pieces - total) > max(0.05, total * 0.01):
            warnings.append(_("Price × quantity does not match the total; the price per piece was used."))
        if unit is not None:
            data["unit_value"] = round(unit, 2)

        if rec.get("purchase_date") not in (None, ""):
            try:
                data["purchase_date"] = parse_any_date(rec["purchase_date"])
            except ValueError:
                errors.append(_("Date “{v}” was not understood. Use e.g. 14.03.2026 or 2026-03-14.",
                                v=rec["purchase_date"]))

        for field, table, message in (
                ("condition", CONDITION_WORDS, _("Condition “{v}” is unknown; use good, fair, damaged, broken or missing.")),
                ("kind", KIND_WORDS, _("Type “{v}” is unknown; use item or space.")),
                ("acquisition", ACQUISITION_WORDS, _("Acquisition “{v}” is unknown; use purchase, donation or other."))):
            if rec.get(field) not in (None, ""):
                try:
                    data[field] = _word(rec[field], table)
                except ValueError:
                    warnings.append(message.format(v=rec[field]))
        if rec.get("useful_life_years") not in (None, ""):
            try:
                years = parse_number(rec["useful_life_years"])
                if years is None or years < 0:
                    raise ValueError
                data["useful_life_years"] = int(round(years))
            except ValueError:
                warnings.append(_("Useful life “{v}” is not a number and was ignored.",
                                  v=rec["useful_life_years"]))
        if rec.get("reservable") not in (None, ""):
            key = norm(rec["reservable"])
            if key in YES:
                data["reservable"] = 1
            elif key in NO:
                data["reservable"] = 0
            else:
                warnings.append(_("Reservable “{v}” should be yes or no; it was ignored.",
                                  v=rec["reservable"]))

        if action == "create":
            data.setdefault("condition", "good")
            data.setdefault("kind", "item")
            data.setdefault("reservable", 1)
            data.setdefault("useful_life_years", 0)
            data.setdefault("acquisition", "donation" if data.get("donor") else "purchase")
            for f in ("category", "location", "serial_number", "supplier", "invoice_number",
                      "description", "donor", "purchase_value", "purchase_date"):
                data.setdefault(f, "")
            data.setdefault("unit_value", None)
        if data.get("acquisition") and data["acquisition"] not in ACQUISITIONS:
            data["acquisition"] = "purchase"

        serial = (data.get("serial_number") or "").strip().lower()
        if serial:
            other = existing_serials.get(serial)
            if other and (not item or other["id"] != item["id"]):
                warnings.append(_("Serial number already used by #{id} {name}.", id=other["id"],
                                  name=other["name"]))
            if serial in seen_serials:
                warnings.append(_("Same serial number as row {n}.", n=seen_serials[serial]))
            seen_serials.setdefault(serial, n)

        if item:
            changes = {k: v for k, v in data.items() if item[k] != v}
            data = changes
            if not changes and not errors:
                action = "skip"
        out.append({"line": n, "action": "skip" if errors else action, "data": data,
                    "errors": errors, "warnings": warnings,
                    "item_id": item["id"] if item else None,
                    "item_name": (item["name"] if item else data.get("name", ""))})
    return out
