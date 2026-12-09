"""Item lines (name, HSN, qty, unit, rate, amount) read from OCR text, their storage and reports."""
import re
from contextlib import closing

from flask import Blueprint, jsonify, request

NUM = r"(?:\d{1,3}(?:,\d{2,3})+|\d+)(?:\.\d+)?"
UNITS = (r"nos?|pcs?|box(?:es)?|cases?|pkts?|packets?|reams?|sheets?|kgs?|gms?|rolls?|sets?|ltrs?|"
         r"bundles?|bags?|gross|doz(?:en)?s?|mtrs?|tins?|cans?|drums?|cartons?")
LINE = re.compile(
    rf"^\s*(?:\d{{1,3}}[.)]?\s+)?(?P<name>.*?[A-Za-z஀-௿].*?)\s+"
    rf"(?:(?P<hsn>\d{{4}}|\d{{6}}|\d{{8}})\s+)?"
    rf"(?P<qty>{NUM})\s*(?P<unit>(?:{UNITS})\b\.?)?\s+"
    rf"(?:(?:₹|Rs\.?)\s*)?(?P<rate>{NUM})\s+"
    rf"(?:\d{{1,2}}(?:\.\d+)?\s*%\s+)?"          # optional GST % column
    rf"(?:(?:₹|Rs\.?)\s*)?(?P<amount>{NUM})\s*$", re.I)
UNIT_NAMES = {"no": "nos", "pc": "pcs", "boxes": "box", "cases": "case", "pkts": "pkt", "packet": "pkt",
              "packets": "pkt", "reams": "ream", "sheet": "sheets", "kgs": "kg", "gms": "gm", "rolls": "roll",
              "sets": "set", "ltrs": "ltr", "bundles": "bundle", "bags": "bag", "doz": "dozen",
              "dozens": "dozen", "dozs": "dozen", "mtrs": "mtr", "tins": "tin", "cans": "can",
              "drums": "drum", "cartons": "carton"}


def num(s):
    return float(str(s).replace(",", "").replace("₹", "").strip())


def unit_name(u):
    """'Kgs.' and 'kg' are the same unit."""
    u = str(u or "").strip().rstrip(".").lower()
    return UNIT_NAMES.get(u, u)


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
        out.append({"name": m["name"].strip(" -:"), "hsn": m["hsn"] or "",
                    "qty": qty, "unit": unit_name(m["unit"]),
                    "rate": rate, "amount": amount})
    return out


def init_items(c):
    c.execute("""CREATE TABLE IF NOT EXISTS bill_items(id INTEGER PRIMARY KEY AUTOINCREMENT,
        bill_id INTEGER, name TEXT, hsn TEXT, qty REAL, unit TEXT, rate REAL, amount REAL)""")


def save_items(c, bill_id, items):
    """Replace the items of one bill. Raises ValueError on a bad number."""
    rows = []
    for it in items or []:
        name = str(it.get("name") or "").strip()
        if not name:
            continue
        q, r, a = (num(it[k]) if it.get(k) not in (None, "") else None for k in ("qty", "rate", "amount"))
        if a is None and q is not None and r is not None:
            a = round(q * r, 2)  # fill the amount when left empty
        rows.append((bill_id, name, str(it.get("hsn") or "").strip(), q, unit_name(it.get("unit")), r, a))
    c.execute("DELETE FROM bill_items WHERE bill_id=?", (bill_id,))  # only after every row is valid
    c.executemany("INSERT INTO bill_items(bill_id,name,hsn,qty,unit,rate,amount) VALUES(?,?,?,?,?,?,?)", rows)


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
        except (ValueError, AttributeError, TypeError):
            return jsonify(error="Check the item values"), 400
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

    return bp