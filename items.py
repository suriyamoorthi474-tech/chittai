"""Item lines (name, HSN, qty, unit, rate, GST %, amount) read from OCR text, their storage and reports."""
import re
from contextlib import closing

from flask import Blueprint, jsonify, request

from parser import find_date

NUM = r"(?:\d{1,3}(?:,\d{2,3})+|\d+)(?:\.\d+)?"
UNITS = (r"nos?|pcs?|box(?:es)?|cases?|pkts?|packets?|reams?|sheets?|kgs?|gms?|rolls?|sets?|ltrs?|"
         r"bundles?|bags?|gross|doz(?:en)?s?|mtrs?|tins?|cans?|drums?|cartons?")
LINE = re.compile(
    rf"^\s*(?:\d{{1,3}}[.)]?\s+)?(?P<name>.*?[A-Za-z஀-௿].*?)\s+"
    rf"(?:(?P<hsn>\d{{4}}|\d{{6}}|\d{{8}})\s+)?"
    rf"(?P<qty>{NUM})\s*(?P<unit>(?:{UNITS})\b\.?)?\s+"
    rf"(?:(?:₹|Rs\.?)\s*)?(?P<rate>{NUM})\s+"
    rf"(?:(?P<gst>\d{{1,2}}(?:\.\d+)?)\s*%\s+)?"   # optional GST % column (now kept)
    rf"(?:(?:₹|Rs\.?)\s*)?(?P<amount>{NUM})\s*$", re.I)
UNIT_NAMES = {"no": "nos", "pc": "pcs", "boxes": "box", "cases": "case", "pkts": "pkt", "packet": "pkt",
              "packets": "pkt", "reams": "ream", "sheet": "sheets", "kgs": "kg", "gms": "gm", "rolls": "roll",
              "sets": "set", "ltrs": "ltr", "bundles": "bundle", "bags": "bag", "doz": "dozen",
              "dozens": "dozen", "dozs": "dozen", "mtrs": "mtr", "tins": "tin", "cans": "can",
              "drums": "drum", "cartons": "carton"}
GST_SLABS = {0.0, 0.1, 0.25, 1.5, 3.0, 5.0, 12.0, 18.0, 28.0, 40.0}  # 12 and 28 stay for old bills  # the only GST rates that exist
HSN_RE = re.compile(r"\d{2,8}")


def num(s):
    return float(str(s).replace(",", "").replace("₹", "").strip())


def unit_name(u):
    """'Kgs.' and 'kg' are the same unit."""
    u = str(u or "").strip().rstrip(".").lower()
    return UNIT_NAMES.get(u, u)


def rate_of(value):
    """GST % as a float, or None when empty. Raises ValueError if it is not a real GST slab."""
    if value in (None, ""):
        return None
    r = num(str(value).replace("%", ""))
    if r not in GST_SLABS:
        raise ValueError("GST rate must be 0, 0.1, 0.25, 1.5, 3, 5, 12, 18, 28 or 40")
    return r


def parse_items(text):
    """Keep only lines where qty x rate matches the amount."""
    out = []
    for line in (text or "").splitlines():
        m = LINE.match(line.replace("|", " "))
        if not m:
            continue
        qty, rate, amount = (num(m[k]) for k in ("qty", "rate", "amount"))
        if qty <= 0 or abs(qty * rate - amount) > 1:
            continue
        try:
            gst_rate = rate_of(m["gst"])
        except ValueError:
            gst_rate = None  # OCR misread: leave blank for the person to fill
        out.append({"name": m["name"].strip(" -:"), "hsn": m["hsn"] or "",
                    "qty": qty, "unit": unit_name(m["unit"]),
                    "rate": rate, "gst_rate": gst_rate, "amount": amount})
    return out


def init_items(c):
    c.execute("""CREATE TABLE IF NOT EXISTS bill_items(id INTEGER PRIMARY KEY AUTOINCREMENT,
        bill_id INTEGER, name TEXT, hsn TEXT, qty REAL, unit TEXT, rate REAL, amount REAL)""")
    if "gst_rate" not in {r[1] for r in c.execute("PRAGMA table_info(bill_items)")}:
        c.execute("ALTER TABLE bill_items ADD COLUMN gst_rate REAL")  # upgrade old database


def save_items(c, bill_id, items):
    """Replace the items of one bill. Raises ValueError on a bad number, HSN or GST rate."""
    rows = []
    for it in items or []:
        name = str(it.get("name") or "").strip()
        if not name:
            continue
        q, r, a = (num(it[k]) if it.get(k) not in (None, "") else None for k in ("qty", "rate", "amount"))
        if a is None and q is not None and r is not None:
            a = round(q * r, 2)  # fill the amount when left empty
        hsn = str(it.get("hsn") or "").strip()
        if hsn and not HSN_RE.fullmatch(hsn):
            raise ValueError("HSN must be 2 to 8 digits")
        rows.append((bill_id, name, hsn, q, unit_name(it.get("unit")), r, rate_of(it.get("gst_rate")), a))
    c.execute("DELETE FROM bill_items WHERE bill_id=?", (bill_id,))  # only after every row is valid
    c.executemany("INSERT INTO bill_items(bill_id,name,hsn,qty,unit,rate,gst_rate,amount) VALUES(?,?,?,?,?,?,?,?)", rows)


def month_items(c, kind, month):
    """Item rows (with bill kind / doc / date) of one kind, optionally one month (yyyy-mm)."""
    rows = c.execute("""SELECT i.*, b.date AS bill_date, b.saved_at, COALESCE(b.doc,'bill') AS doc
        FROM bill_items i JOIN bills b ON b.id=i.bill_id WHERE COALESCE(b.kind,'purchase')=?""", (kind,))
    out = []
    for r in rows:
        day = find_date(r["bill_date"] or "") or (r["saved_at"] or "")[:10]
        if not month or day[:7] == month:
            out.append(dict(r))
    return out


def items_blueprint(db):
    bp = Blueprint("items", __name__)

    @bp.get("/api/bills/<int:bill_id>/items")
    def get_items(bill_id):
        with closing(db()) as c:
            rows = c.execute("SELECT * FROM bill_items WHERE bill_id=? ORDER BY id", (bill_id,))
            return jsonify(items=[dict(r) for r in rows])

    @bp.put("/api/bills/<int:bill_id>/items")
    def put_items(bill_id):
        data = request.get_json(silent=True) or {}
        if not isinstance(data.get("items"), list):
            return jsonify(error="items list is required"), 400
        try:
            with closing(db()) as c, c:
                if not c.execute("SELECT 1 FROM bills WHERE id=?", (bill_id,)).fetchone():
                    return jsonify(error="Bill not found"), 404
                save_items(c, bill_id, data["items"])
        except (ValueError, AttributeError, TypeError) as e:
            return jsonify(error=str(e) if isinstance(e, ValueError) else "Check the item values"), 400
        return jsonify(ok=True)

    @bp.get("/api/items/summary")
    def summary():
        """Total qty and amount per item and unit."""
        with closing(db()) as c:
            rows = c.execute("""SELECT MIN(i.name) AS name, i.unit, COUNT(*) AS times, SUM(i.qty) AS qty,
                SUM(i.amount) AS amount, MIN(i.rate) AS min_rate, MAX(i.rate) AS max_rate
                FROM bill_items i JOIN bills b ON b.id=i.bill_id
                GROUP BY LOWER(i.name), i.unit ORDER BY amount DESC""")
            return jsonify(items=[dict(r) for r in rows])

    @bp.get("/api/items/rates")
    def rates():
        """Rate history of one item across vendors: /api/items/rates?q=art paper"""
        q = (request.args.get("q") or "").strip()
        if len(q) < 2:
            return jsonify(error="Type at least 2 letters"), 400
        with closing(db()) as c:
            rows = c.execute("""SELECT i.name, i.unit, i.qty, i.rate, b.vendor, b.date, b.bill_no, b.id AS bill_id
                FROM bill_items i JOIN bills b ON b.id=i.bill_id
                WHERE instr(LOWER(i.name), LOWER(?)) > 0 ORDER BY b.id DESC LIMIT 100""", (q,))
            return jsonify(history=[dict(r) for r in rows])

    @bp.get("/api/items/gst-rate-summary")
    def gst_rate_summary():
        """Taxable value per GST rate: ?kind=sales&month=2026-12. Item amounts are taken as before-tax."""
        kind = "sales" if request.args.get("kind") == "sales" else "purchase"
        month = (request.args.get("month") or "").strip()
        groups = {}
        with closing(db()) as c:
            for r in month_items(c, kind, month):
                key = r["gst_rate"]  # None = rate not filled yet
                g = groups.setdefault(key, {"gst_rate": key, "lines": 0, "taxable": 0.0, "tax": 0.0})
                g["lines"] += 1
                g["taxable"] = round(g["taxable"] + (r["amount"] or 0), 2)
                g["tax"] = round(g["tax"] + (r["amount"] or 0) * (key or 0) / 100, 2)
        rows = sorted(groups.values(), key=lambda g: (g["gst_rate"] is None, g["gst_rate"] or 0))
        return jsonify(rows=rows, missing_rate=groups.get(None, {}).get("lines", 0))

    @bp.get("/api/items/hsn-summary")
    def hsn_summary():
        """HSN summary as GSTR-1 wants it: per HSN + unit + rate. ?kind=sales&month=2026-12"""
        kind = "sales" if request.args.get("kind") == "sales" else "purchase"
        month = (request.args.get("month") or "").strip()
        groups = {}
        with closing(db()) as c:
            for r in month_items(c, kind, month):
                key = (r["hsn"] or "", r["unit"] or "", r["gst_rate"])
                g = groups.setdefault(key, {"hsn": key[0], "unit": key[1], "gst_rate": key[2],
                                            "qty": 0.0, "taxable": 0.0, "tax": 0.0})
                g["qty"] = round(g["qty"] + (r["qty"] or 0), 3)
                g["taxable"] = round(g["taxable"] + (r["amount"] or 0), 2)
                g["tax"] = round(g["tax"] + (r["amount"] or 0) * (key[2] or 0) / 100, 2)
        rows = sorted(groups.values(), key=lambda g: (g["hsn"] == "", g["hsn"], g["gst_rate"] or 0))
        return jsonify(rows=rows, missing_hsn=sum(1 for g in rows if not g["hsn"]),
                       missing_rate=sum(1 for g in rows if g["gst_rate"] is None))

    return bp