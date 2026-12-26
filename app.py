import difflib
import io
import os
import re
import secrets
import shutil
import tempfile
import zipfile
import sqlite3
from contextlib import closing
from datetime import datetime

import pandas as pd
from xml.sax.saxutils import escape as esc, quoteattr

from flask import Flask, Response, abort, g, has_request_context, jsonify, request, send_file
from PIL import Image, ImageOps

from ocr import read_text, pick_lang
from parser import GSTIN_RE, find_date, parse_bill
from items import num as item_num, parse_items, init_items, save_items, items_blueprint
from auth import init_auth, admin_if_shared, inject_nav, SEPARATE
from backup import register_backup_page, start_auto_backup
from license import init_license
from phone import init_phone
from theme import init_theme

import pytesseract

# Windows default path; override with TESSERACT_CMD env var if needed
_tess = os.environ.get("TESSERACT_CMD", r"C:\Program Files\Tesseract-OCR\tesseract.exe")
if os.path.exists(_tess):
    pytesseract.pytesseract.tesseract_cmd = _tess

BASE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(BASE, "bills.db")
COLS = ["kind", "doc", "vendor", "category", "gstin", "bill_no", "date", "cgst", "sgst", "igst", "gst_total", "total",
        "transport", "lr_no", "lr_date", "freight", "received", "received_date", "irn", "eway_no", "pos"]
EWAY_LIMIT = 50000  # goods worth more than this need an e-way bill when moved
SIGNED = {"cgst", "sgst", "igst", "gst_total", "total"}  # amounts that change sign in a return
NUM_COLS = {"cgst", "sgst", "igst", "gst_total", "total", "freight"}
ALLOWED_LANGS = {"eng", "tam", "eng+tam"}  # what the UI may request
KIND_WHERE = "COALESCE(kind,'purchase')=?"

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024  # 25 MB per upload
init_theme(app)  # same look on every page
init_license(app, BASE)  # licence key check, runs before login
init_phone(app, BASE)  # other devices only when the admin allows it
init_auth(app, BASE)  # login for every page and API; admin pages at /admin
register_backup_page(app, BASE)
start_auto_backup(BASE)  # daily copy of all databases


def kind_of(value):
    """Anything except 'sales' is a purchase."""
    return "sales" if str(value or "").strip() == "sales" else "purchase"


def doc_of(value):
    """'return' = credit note / debit note. Anything else is a normal bill."""
    return "return" if str(value or "").strip() == "return" else "bill"


def absolute(r):
    """A return row with plain positive amounts (used for Tally)."""
    return dict(r, **{k: abs(r[k]) for k in SIGNED if r[k] is not None})


def negate_items(items):
    out = []
    for it in items or []:
        it = dict(it)
        for k in ("qty", "amount"):
            if it.get(k) not in (None, ""):
                it[k] = -abs(item_num(it[k]))
        out.append(it)
    return out


def kind_arg():
    """?kind=sales|purchase from the query string."""
    return kind_of(request.args.get("kind"))


def db_path():
    """Admin uses bills.db. With CUSTOMER_DATA=separate (default) each customer gets a private file."""
    u = g.get("user") if has_request_context() else None
    if SEPARATE and u and u["role"] == "customer":
        folder = os.path.join(BASE, "data")
        os.makedirs(folder, exist_ok=True)
        return os.path.join(folder, f"bills_{u['id']}.db")
    return DB


def db():
    c = sqlite3.connect(db_path())
    c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE IF NOT EXISTS bills(id INTEGER PRIMARY KEY AUTOINCREMENT,
        vendor TEXT, category TEXT, gstin TEXT, bill_no TEXT, date TEXT, cgst REAL, sgst REAL, igst REAL,
        gst_total REAL, total REAL, saved_at TEXT)""")
    if "category" not in {r[1] for r in c.execute("PRAGMA table_info(bills)")}:
        c.execute("ALTER TABLE bills ADD COLUMN category TEXT")  # upgrade old database
    have = {r[1] for r in c.execute("PRAGMA table_info(bills)")}
    for col in ("transport", "lr_no", "lr_date", "freight", "received", "received_date", "tally_at", "photo", "doc", "irn", "eway_no", "pos"):
        if col not in have:  # lorry receipt fields
            c.execute(f"ALTER TABLE bills ADD COLUMN {col} {'REAL' if col == 'freight' else 'TEXT'}")
    if "kind" not in have:
        c.execute("ALTER TABLE bills ADD COLUMN kind TEXT DEFAULT 'purchase'")  # old bills = purchase
    c.execute("""CREATE TABLE IF NOT EXISTS vendor_rules(key TEXT PRIMARY KEY, vendor TEXT,
        gstin TEXT, category TEXT, updated_at TEXT)""")
    c.execute("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS vendor_phones(gstin TEXT PRIMARY KEY, phone TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, who TEXT, action TEXT, detail TEXT)")
    init_items(c)
    return c


def note_change(action, detail):
    """Words for the activity log, used when a function has its own variable called g."""
    g.audit = (action, detail)


def limit_problem(c, adding):
    """Customers may have a monthly bill limit set by the admin."""
    limit = (g.get("user") or {}).get("bill_limit")
    if not limit:
        return ""
    used = c.execute("SELECT COUNT(*) FROM bills WHERE saved_at LIKE ?", (datetime.now().strftime("%Y-%m") + "%",)).fetchone()[0]
    return f"Monthly limit of {limit} bills is reached ({used} saved). Ask the admin to raise it." if used + adding > limit else ""


def audit_row(c, action, detail=""):
    """One line in the activity log of this database: who did what, and when."""
    u = g.get("user") if has_request_context() else None
    c.execute("INSERT INTO audit(at,who,action,detail) VALUES(?,?,?,?)",
              (datetime.now().isoformat(timespec="seconds"), u["username"] if u else "", action, detail[:500]))


def norm(s):
    return re.sub(r"[^0-9a-z\u0b80-\u0bff]", "", (s or "").lower())


def rule_key(r):
    """Customers (sales) and vendors (purchase) are remembered separately."""
    return ("S:" if kind_of(r.get("kind")) == "sales" else "") + norm(r.get("vendor"))


def learn(c, r, now):
    """Remember vendor name, valid GSTIN and category from a bill the person checked."""
    vendor = (r.get("vendor") or "").strip()
    if not norm(vendor):
        return
    key = rule_key(r)
    g = (r.get("gstin") or "").strip().upper()
    g = g if GSTIN_RE.fullmatch(g) else ""
    c.execute("""INSERT INTO vendor_rules(key,vendor,gstin,category,updated_at) VALUES(?,?,?,?,?)
        ON CONFLICT(key) DO UPDATE SET vendor=excluded.vendor,
        gstin=COALESCE(NULLIF(excluded.gstin,''), vendor_rules.gstin),
        category=COALESCE(NULLIF(excluded.category,''), vendor_rules.category),
        updated_at=excluded.updated_at""", (key, vendor, g, (r.get("category") or "").strip(), now))


def apply_rules(c, row):
    """Fill vendor / GSTIN / category from learned vendors. Returns (row, learned?)."""
    sales = kind_of(row.get("kind")) == "sales"
    rules = [dict(r) for r in c.execute("SELECT * FROM vendor_rules")
             if r["key"].startswith("S:") == sales]
    hit, g = None, (row.get("gstin") or "").strip().upper()
    if g:
        hit = next((r for r in rules if r["gstin"] and r["gstin"] == g), None)
    if not hit and norm(row.get("vendor")):
        by_key = {r["key"]: r for r in rules}
        m = difflib.get_close_matches(rule_key(row), list(by_key), n=1, cutoff=0.85)
        hit = by_key[m[0]] if m else None
    if not hit:
        return row, False
    row = dict(row, vendor=hit["vendor"])
    if hit["gstin"]:
        row["gstin"] = hit["gstin"]
    if hit["category"]:
        row["category"] = hit["category"]
    return row, True


def bill_gst(r):
    """GST total of a bill; add up the parts when the total is empty."""
    if r["gst_total"] is not None:
        return r["gst_total"]
    return sum(r[k] or 0 for k in ("cgst", "sgst", "igst"))


def clean(key, value):
    """Empty -> None. Amount columns -> float ('₹1,234.50' also works). kind -> purchase | sales."""
    if key == "kind":
        return kind_of(value)
    if key == "doc":
        return doc_of(value)
    text = "" if value is None else str(value).strip()
    if not text:
        return None
    if key in NUM_COLS:
        return float(text.replace(",", "").replace("₹", ""))
    return text


GSTIN_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def gstin_checksum_ok(g):
    """The 15th character of a GSTIN is a check digit over the first 14."""
    if len(g) != 15 or any(ch not in GSTIN_CHARS for ch in g):
        return False
    total = 0
    for i, ch in enumerate(g[:14]):
        p = GSTIN_CHARS.index(ch) * (1 if i % 2 == 0 else 2)
        total += p // 36 + p % 36
    return GSTIN_CHARS[(36 - total % 36) % 36] == g[14]


def my_gstin(c):
    """Your own GSTIN; its first two digits are your state code."""
    r = c.execute("SELECT value FROM settings WHERE key='my_gstin'").fetchone()
    return r["value"] if r else ""


def state_warnings(gstin, mine, cgst, sgst, igst):
    """Same state -> CGST + SGST. Other state -> IGST."""
    if not mine or not gstin_checksum_ok(gstin):
        return []
    if gstin == mine:
        return ["This is your own GSTIN. Enter the other party's GSTIN"]
    same = gstin[:2] == mine[:2]
    if same and igst:
        return ["Same state: expected CGST + SGST, but IGST is filled"]
    if not same and (cgst or sgst):
        return ["Other state: expected IGST, but CGST/SGST is filled"]
    return []


def validate(row, mine=""):
    """Warnings for the person to check. They never block saving."""
    n, warns = {}, []
    for k in NUM_COLS:
        try:
            n[k] = clean(k, row.get(k))
        except ValueError:
            n[k] = None
            warns.append(f"{k} is not a number")
    c, s_, i, gst, total = (n[k] for k in ("cgst", "sgst", "igst", "gst_total", "total"))
    parts = sum(x or 0 for x in (c, s_, i))
    if (c or s_) and abs((c or 0) - (s_ or 0)) > 1:
        warns.append("CGST and SGST are not equal")
    if i and (c or s_):
        warns.append("Both IGST and CGST/SGST are filled")
    if gst is not None and parts and abs(parts - gst) > 1:
        warns.append("GST total does not match CGST + SGST + IGST")
    tax = gst if gst is not None else parts
    if total is None:
        warns.append("Total is missing")
    elif tax and tax >= total:
        warns.append("GST is not less than the total")
    g = str(row.get("gstin") or "").strip().upper()
    if g and not gstin_checksum_ok(g):
        warns.append("GSTIN looks wrong (check digit does not match)")
    warns += state_warnings(g, mine, c, s_, i)
    warns += transport_warnings(row, total)
    return warns


def transport_warnings(row, total):
    """E-way bill, IRN and place of supply checks. Only for sales; they never block saving."""
    if kind_of(row.get("kind")) != "sales":
        return []
    warns = []
    eway = re.sub(r"\s", "", str(row.get("eway_no") or ""))
    irn = str(row.get("irn") or "").strip()
    pos = str(row.get("pos") or "").strip()
    if eway and not re.fullmatch(r"\d{12}", eway):
        warns.append("E-way bill number must be 12 digits")
    if irn and not re.fullmatch(r"[0-9a-fA-F]{64}", irn):
        warns.append("IRN must be 64 characters (0-9, a-f)")
    if pos and not re.fullmatch(r"(0[1-9]|[1-2]\d|3[0-8]|97|99)", pos):
        warns.append("Place of supply must be a 2 digit state code, like 33 for Tamil Nadu")
    if doc_of(row.get("doc")) == "bill" and total and total > EWAY_LIMIT and not eway:
        warns.append(f"Bill is above Rs {EWAY_LIMIT:,}: an e-way bill is needed if goods are moved")
    return warns


def find_duplicate(c, row):
    """Same bill number from the same GSTIN (or vendor name, if either has no GSTIN), within the same kind."""
    no = inv_key(row.get("bill_no"))
    if not no:
        return None
    g = str(row.get("gstin") or "").strip().upper()
    vendor = norm(row.get("vendor"))
    day = find_date(row.get("date") or "")
    for b in c.execute(f"SELECT * FROM bills WHERE {KIND_WHERE}", (kind_of(row.get("kind")),)):
        if inv_key(b["bill_no"]) != no or doc_of(b["doc"]) != doc_of(row.get("doc")):
            continue  # a credit note may use the same number as a bill
        bg = (b["gstin"] or "").strip().upper()
        same = g == bg if g and bg else bool(vendor) and vendor == norm(b["vendor"])
        old = find_date(b["date"] or "")
        # bill numbers restart every financial year (April to March)
        if same and not (day and old and fin_year(day) != fin_year(old)):
            return b["id"]
    return None


def fin_year(day):
    return int(day[:4]) - (int(day[5:7]) < 4)


def file_text(f, lang):
    """OCR an image, or every page of a PDF."""
    if not (f.filename or "").lower().endswith(".pdf"):
        return read_text(ImageOps.exif_transpose(Image.open(f.stream)), lang=lang)
    import pypdfium2 as pdfium  # pip install pypdfium2
    pdf = pdfium.PdfDocument(f.read())
    try:
        if len(pdf) > 10:
            raise ValueError("PDF has more than 10 pages")
        pages = []
        for p in pdf:
            t = p.get_textpage().get_text_range().replace("\r", "")
            if len(t.strip()) < 50:  # scanned page, needs OCR
                t = read_text(p.render(scale=300 / 72).to_pil(), lang=lang)
            pages.append(t)
        return "\n".join(pages)
    finally:
        pdf.close()


def process_file(f, lang):
    text = file_text(f, lang)
    parsed = parse_bill(text)
    row = {}
    for k in COLS:
        v = parsed.get(k)
        row[k] = None if v is None or pd.isna(v) else v
    row["kind"] = kind_of(request.form.get("kind"))
    row["doc"] = doc_of(request.form.get("doc"))
    with closing(db()) as c:
        row, learned = apply_rules(c, row)
        dup = find_duplicate(c, row)
        mine = my_gstin(c)
    return dict(file=f.filename, row=row, text=text, lang=pick_lang(lang), learned=learned,
                warnings=validate(row, mine), duplicate_of=dup, items=parse_items(text))


def req_lang():
    """Optional form field "lang" = eng | tam | eng+tam. Default is English."""
    lang = request.form.get("lang", "eng").strip().lower()
    return lang if lang in ALLOWED_LANGS else "eng"


@app.route("/")
def index():
    with open(os.path.join(BASE, "index.html"), encoding="utf-8") as fh:
        return Response(inject_nav(fh.read(), g.user), mimetype="text/html")


@app.post("/api/read")
def read_bill():
    f = request.files.get("file")
    if not f:
        return jsonify(error="No file selected"), 400

    try:
        return jsonify(process_file(f, req_lang()))
    except Exception as e:
        app.logger.exception("OCR failed")
        return jsonify(error=f"Could not read the bill: {e}"), 422


@app.post("/api/read-bulk")
def read_bulk():
    """Several files in form field "files". One bad file does not stop the rest."""
    files = request.files.getlist("files")
    if not files:
        return jsonify(error="No files selected"), 400
    lang, results = req_lang(), []
    for f in files:
        try:
            results.append(process_file(f, lang))
        except Exception as e:
            app.logger.exception("OCR failed")
            results.append({"file": f.filename, "error": f"Could not read the bill: {e}"})
    return jsonify(results=results)


@app.post("/api/save")
def save():
    data = request.get_json(silent=True) or {}
    rows = data.get("rows") or []
    if not rows:
        return jsonify(error="No bills to save"), 400

    now = datetime.now().isoformat(timespec="seconds")
    values, ids = [], []
    for i, r in enumerate(rows, 1):
        r["kind"] = clean("kind", r.get("kind"))
        r["doc"] = clean("doc", r.get("doc"))
        try:
            v = [clean(k, r.get(k)) for k in COLS]
            if r["doc"] == "return":  # a return takes away from sales / purchases, so it is stored with a minus sign
                v = [-abs(x) if k in SIGNED and x is not None else x for k, x in zip(COLS, v)]
            values.append(v + [now])
        except ValueError:
            return jsonify(error=f"Row {i}: enter numbers only in amount fields"), 400

    with closing(db()) as c, c:
        c.execute("BEGIN IMMEDIATE")  # no other save between the check and the insert
        problem = limit_problem(c, len(rows))
        if problem:
            return jsonify(error=problem), 403
        if data.get("force") is not True:
            dups, seen = [], []
            for i, r in enumerate(rows, 1):
                g, no = str(r.get("gstin") or "").strip().upper(), inv_key(r.get("bill_no"))
                key = (r["kind"], r["doc"], g or norm(r.get("vendor")), no, find_date(r.get("date") or ""))
                if find_duplicate(c, r) or (no and key[1] and key in seen):
                    dups.append(i)
                seen.append(key)
            if dups:
                return jsonify(error=f"Duplicate bill in row(s): {', '.join(map(str, dups))}",
                               duplicates=dups), 409
        sql = f"INSERT INTO bills({','.join(COLS)},saved_at) VALUES({','.join('?' * (len(COLS) + 1))})"
        for i, (r, v) in enumerate(zip(rows, values), 1):
            bill_id = c.execute(sql, v).lastrowid
            ids.append(bill_id)
            try:
                save_items(c, bill_id, negate_items(r.get("items")) if r["doc"] == "return" else r.get("items"))
            except (ValueError, AttributeError, TypeError):
                c.rollback()  # save nothing if any item is bad
                return jsonify(error=f"Row {i}: check the item values"), 400
            learn(c, r, now)
    shown = [f"#{i} {r.get('vendor') or '?'} {r.get('bill_no') or ''} Rs {r.get('total') or ''}" for i, r in zip(ids, rows)]
    note_change("Returns saved" if rows[0]["doc"] == "return" else "Bills saved",
                f"{len(ids)} {rows[0]['kind']}: " + "; ".join(shown[:5]) + (f" (+{len(shown) - 5} more)" if len(shown) > 5 else ""))
    return jsonify(saved=len(values), ids=ids)


@app.get("/api/bills")
def bills():
    with closing(db()) as c:
        rows = [dict(r) for r in c.execute(f"SELECT * FROM bills WHERE {KIND_WHERE} ORDER BY id DESC",
                                           (kind_arg(),))]
    return jsonify(
        rows=rows,
        total=sum(r["total"] or 0 for r in rows),
        gst_total=sum(bill_gst(r) for r in rows))


@app.delete("/api/bills/<int:bill_id>")
@admin_if_shared
def delete_bill(bill_id):
    with closing(db()) as c, c:
        old = c.execute("SELECT vendor, bill_no, date, total, doc FROM bills WHERE id=?", (bill_id,)).fetchone()
        c.execute("DELETE FROM bills WHERE id=?", (bill_id,))
        c.execute("DELETE FROM bill_items WHERE bill_id=?", (bill_id,))
    if old:
        g.audit = ("Return deleted" if old["doc"] == "return" else "Bill deleted",
                   f"#{bill_id} {old['vendor'] or '?'} {old['bill_no'] or ''} {old['date'] or ''} Rs {old['total']}")
    return jsonify(ok=True)


@app.put("/api/bills/<int:bill_id>")
def update_bill(bill_id):
    data = request.get_json(silent=True) or {}
    cols = [k for k in COLS if k not in ("kind", "doc") and k in data]  # only what the screen sent
    if not cols:
        return jsonify(ok=True)
    try:
        vals = [clean(k, data.get(k)) for k in cols]
    except ValueError:
        return jsonify(error="Enter numbers only in amount fields"), 400
    with closing(db()) as c, c:
        old = c.execute("SELECT * FROM bills WHERE id=?", (bill_id,)).fetchone()
        if not old:
            return jsonify(error="Bill not found"), 404
        c.execute(f"UPDATE bills SET {','.join(k + '=?' for k in cols)} WHERE id=?", vals + [bill_id])
        changes = []
        for k, v in zip(cols, vals):
            was = old[k]
            same = abs((was or 0) - (v or 0)) < 0.005 if k in NUM_COLS else str(was or "") == str(v or "")
            if not same:
                changes.append(f"{k}: {'' if was is None else was} -> {'' if v is None else v}")
        g.audit = ("Bill edited", f"#{bill_id} " + ("; ".join(changes) or "no change"))
        learn(c, dict(zip(cols, vals), kind=old["kind"]), datetime.now().isoformat(timespec="seconds"))
    return jsonify(ok=True)


PHOTO_RE = re.compile(r"\d+_[0-9a-f]{8}\.(jpg|pdf)")  # the only file names we ever create


def photo_folder(db_file):
    """One folder per database, so customers never see each other's bills."""
    return os.path.join(BASE, "photos", os.path.splitext(os.path.basename(db_file))[0])


def photo_dir():
    return photo_folder(db_path())


def shrink(f):
    """(bytes, extension). Photos are resized to save space; PDFs are kept as they are."""
    if (f.filename or "").lower().endswith(".pdf"):
        data = f.read()
        if not data.startswith(b"%PDF"):
            raise ValueError("Not a PDF file")
        return data, "pdf"
    img = ImageOps.exif_transpose(Image.open(f.stream)).convert("RGBA")
    img.thumbnail((1600, 1600))
    flat = Image.new("RGB", img.size, "white")
    flat.paste(img, mask=img)
    buf = io.BytesIO()
    flat.save(buf, "JPEG", quality=75)
    return buf.getvalue(), "jpg"


@app.post("/api/bills/<int:bill_id>/photo")
def put_photo(bill_id):
    f = request.files.get("file")
    if not f:
        return jsonify(error="No file selected"), 400
    with closing(db()) as c:
        old = c.execute("SELECT photo FROM bills WHERE id=?", (bill_id,)).fetchone()
    if not old:
        return jsonify(error="Bill not found"), 404
    if old["photo"] and not SEPARATE and g.user["role"] != "admin":
        return jsonify(error="Only the admin can replace a photo"), 403
    try:
        data, ext = shrink(f)
    except Exception:
        return jsonify(error="Choose a jpg, png or pdf file"), 400
    name = f"{bill_id}_{secrets.token_hex(4)}.{ext}"  # new name each time; old files are never overwritten
    os.makedirs(photo_dir(), exist_ok=True)
    with open(os.path.join(photo_dir(), name), "wb") as fh:
        fh.write(data)
    with closing(db()) as c, c:
        c.execute("UPDATE bills SET photo=? WHERE id=?", (name, bill_id))
    g.audit = ("Bill photo saved", f"bill #{bill_id}")
    return jsonify(ok=True, photo=name)


@app.get("/api/bills/<int:bill_id>/photo")
def get_photo(bill_id):
    with closing(db()) as c:
        r = c.execute("SELECT photo FROM bills WHERE id=?", (bill_id,)).fetchone()
    name = (r["photo"] if r else "") or ""
    path = os.path.join(photo_dir(), name)
    if not PHOTO_RE.fullmatch(name) or not os.path.isfile(path):
        return jsonify(error="No photo for this bill"), 404
    return send_file(path)


def copy_db(src_path, dst_path):
    src, dst = sqlite3.connect(src_path), sqlite3.connect(dst_path)
    src.backup(dst)
    src.close()
    dst.close()


def backup_zip(db_file):
    """bills.db and every bill photo of this one database in a zip. A temporary file, so big backups stay out of memory."""
    out = tempfile.TemporaryFile()
    with tempfile.TemporaryDirectory() as d, zipfile.ZipFile(out, "w") as z:
        tmp = os.path.join(d, "b.db")
        copy_db(db_file, tmp)
        z.write(tmp, "bills.db", compress_type=zipfile.ZIP_DEFLATED)
        folder = photo_folder(db_file)
        for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
            if PHOTO_RE.fullmatch(name):
                z.write(os.path.join(folder, name), "photos/" + name)  # already compressed
    out.seek(0)
    return out


@app.get("/api/backup")
@admin_if_shared
def backup():
    db().close()  # makes sure the database file exists
    return send_file(backup_zip(db_path()), as_attachment=True, mimetype="application/zip",
                     download_name=f"chittai_backup_{datetime.now():%Y%m%d_%H%M}.zip")


@app.get("/admin/<int:user_id>/backup")
def customer_backup(user_id):
    """Admin only (auth.py blocks /admin for everyone else): one customer's data and photos."""
    path = os.path.join(BASE, "data", f"bills_{user_id}.db")
    with closing(sqlite3.connect(os.path.join(BASE, "users.db"))) as u:
        who = u.execute("SELECT username FROM accounts WHERE id=? AND role='customer'", (user_id,)).fetchone()
    if not SEPARATE or not who or not os.path.isfile(path):
        abort(404)
    return send_file(backup_zip(path), as_attachment=True, mimetype="application/zip",
                     download_name=f"{re.sub(r'[^A-Za-z0-9_.-]', '_', who[0])}_backup_{datetime.now():%Y%m%d}.zip")


def is_valid_backup(path):
    chk = None
    try:
        chk = sqlite3.connect(path)
        return chk.execute("PRAGMA integrity_check").fetchone()[0] == "ok" and bool(chk.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='bills'").fetchone())
    except sqlite3.DatabaseError:
        return False
    finally:
        if chk:
            chk.close()


@app.post("/api/restore")
@admin_if_shared
def restore():
    request.max_content_length = 2 * 1024 ** 3  # a backup with photos is bigger than one bill upload
    f = request.files.get("file")
    if not f:
        return jsonify(error="Choose a backup file (.zip or .db)"), 400
    with tempfile.TemporaryDirectory() as d:
        tmp, z, photos = os.path.join(d, "up.db"), None, []
        try:
            if (f.filename or "").lower().endswith(".zip"):
                zpath = os.path.join(d, "up.zip")
                f.save(zpath)
                z = zipfile.ZipFile(zpath)
                if "bills.db" not in z.namelist() or sum(i.file_size for i in z.infolist()) > 4 * 1024 ** 3:
                    raise ValueError("not a backup")
                with z.open("bills.db") as src, open(tmp, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                photos = [n for n in z.namelist() if n.startswith("photos/") and PHOTO_RE.fullmatch(n[7:])]
            else:
                f.save(tmp)
            if not is_valid_backup(tmp):
                raise ValueError("not a backup")
        except (zipfile.BadZipFile, ValueError):
            if z:
                z.close()
            return jsonify(error="This is not a valid Chittai backup file"), 400
        db().close()
        safety = os.path.join(os.path.dirname(db_path()), f"bills_before_restore_{datetime.now():%Y%m%d_%H%M%S}.db")
        copy_db(db_path(), safety)  # keep the current data just in case
        copy_db(tmp, db_path())
        if photos:
            os.makedirs(photo_dir(), exist_ok=True)
            for n in photos:
                with z.open(n) as src, open(os.path.join(photo_dir(), n[7:]), "wb") as dst:
                    shutil.copyfileobj(src, dst)
        if z:
            z.close()
    with closing(db()) as c:  # also upgrades older backups
        n = c.execute("SELECT COUNT(*) FROM bills").fetchone()[0]
    return jsonify(restored=n, safety_copy=os.path.basename(safety), photos=len(photos))


@app.get("/api/dashboard")
def dashboard():
    with closing(db()) as c:
        rows = [dict(r) for r in c.execute(f"SELECT * FROM bills WHERE {KIND_WHERE}", (kind_arg(),))]
    groups = {"month": {}, "category": {}, "vendor": {}}
    for r in rows:
        keys = {"month": (find_date(r["date"] or "") or r["saved_at"] or "")[:7],
                "category": r["category"] or "Uncategorised",
                "vendor": r["vendor"] or "Unknown"}
        for kind, name in keys.items():
            g = groups[kind].setdefault(name, {"name": name, "bills": 0, "total": 0.0, "gst": 0.0})
            gst = r["gst_total"]
            if gst is None:
                gst = sum(r[k] or 0 for k in ("cgst", "sgst", "igst"))
            g["bills"] += 1
            g["total"] = round(g["total"] + (r["total"] or 0), 2)
            g["gst"] = round(g["gst"] + gst, 2)
    by_spend = lambda d: sorted(d.values(), key=lambda g: -g["total"])
    return jsonify(months=sorted(groups["month"].values(), key=lambda g: g["name"]),
                   categories=by_spend(groups["category"]),
                   vendors=by_spend(groups["vendor"])[:10])


@app.get("/api/gst-net")
def gst_net():
    """Output GST (sales) minus input GST (purchase). Negative = credit to carry forward."""
    month = (request.args.get("month") or "").strip()
    out = {"purchase": 0.0, "sales": 0.0}
    with closing(db()) as c:
        for r in c.execute("SELECT * FROM bills"):
            day = find_date(r["date"] or "") or (r["saved_at"] or "")[:10]
            if month and day[:7] != month:
                continue
            out[kind_of(r["kind"])] += bill_gst(r)
    return jsonify(input_gst=round(out["purchase"], 2), output_gst=round(out["sales"], 2),
                   net_payable=round(out["sales"] - out["purchase"], 2))


@app.post("/api/check")
def check():
    """Re-check a row after the person edits it."""
    row = request.get_json(silent=True) or {}
    with closing(db()) as c:
        return jsonify(warnings=validate(row, my_gstin(c)), duplicate_of=find_duplicate(c, row))


@app.get("/api/my-gstin")
def get_my_gstin():
    with closing(db()) as c:
        return jsonify(gstin=my_gstin(c))


@app.post("/api/my-gstin")
@admin_if_shared
def set_my_gstin():
    value = str((request.get_json(silent=True) or {}).get("gstin") or "").strip().upper()
    if not gstin_checksum_ok(value):
        return jsonify(error="Enter a valid GSTIN"), 400
    with closing(db()) as c, c:
        c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('my_gstin',?)", (value,))
    return jsonify(ok=True, gstin=value)


def filter_bills(df):
    """Same search and date range as the Saved bills screen (?q=&from=&to=)."""
    q = (request.args.get("q") or "").strip().lower()
    start, end = request.args.get("from", ""), request.args.get("to", "")
    keep = []
    for r in df.fillna("").to_dict("records"):
        day = find_date(str(r["date"])) or str(r["saved_at"])[:10]
        text = [str(r[k]).lower() for k in ("vendor", "category", "gstin", "bill_no", "transport", "lr_no")]
        keep.append((not q or any(q in t for t in text))
                    and (not start or day >= start) and (not end or day <= end))
    return df[pd.Series(keep, index=df.index, dtype=bool)]


@app.get("/api/excel")
def excel():
    with closing(db()) as c:
        df = pd.read_sql(f"SELECT * FROM bills WHERE {KIND_WHERE} ORDER BY id DESC", c, params=(kind_arg(),))
    df = filter_bills(df)
    if df.empty:
        return jsonify(error="No bills to download"), 404
    buf = io.BytesIO()
    month = df["date"].fillna("").map(find_date).str[:7]
    month = month.where(month != "", df["saved_at"].fillna("").str[:7])
    amounts = df[["cgst", "sgst", "igst", "gst_total"]].apply(pd.to_numeric, errors="coerce")
    gst = amounts["gst_total"].fillna(amounts[["cgst", "sgst", "igst"]].sum(axis=1))
    summary = (df.assign(month=month, gst_total=gst).groupby("month")
               .agg(bills=("id", "count"), cgst=("cgst", "sum"), sgst=("sgst", "sum"),
                    igst=("igst", "sum"), gst_total=("gst_total", "sum"), total=("total", "sum"))
               .reset_index())
    with pd.ExcelWriter(buf, engine="openpyxl") as w:  # needs openpyxl
        df.to_excel(w, sheet_name="Bills", index=False)
        summary.to_excel(w, sheet_name="GST Summary", index=False)
    buf.seek(0)
    return send_file(
        buf, as_attachment=True, download_name=f"{kind_arg()}_bills.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


def inv_key(s):
    return re.sub(r"[^A-Z0-9]", "", str(s or "").upper()).lstrip("0")


def _num(x):
    v = pd.to_numeric(str(x).replace(",", ""), errors="coerce")
    return None if pd.isna(v) else float(v)


def portal_rows(f):
    """Invoices from a GSTR-2B Excel/CSV (B2B sheet; header may span two rows)."""
    if (f.filename or "").lower().endswith(".csv"):
        sheets = {"csv": pd.read_csv(f.stream, header=None, dtype=str)}
    else:
        sheets = pd.read_excel(f.stream, sheet_name=None, header=None, dtype=str)
    for name in sorted(sheets, key=lambda n: (n.strip().lower() != "b2b", n)):
        df = sheets[name].fillna("")
        for r in range(min(len(df), 30)):
            cells = [str(x).lower() for x in df.iloc[r]]
            if not any("gstin" in x for x in cells):
                continue
            nxt = [str(x).lower() for x in df.iloc[r + 1]] if r + 1 < len(df) else []
            two = any(w in x for x in nxt for w in ("invoice", "tax", "value", "date"))
            heads = [(a + " " + b).strip() for a, b in zip(cells, nxt)] if two else cells

            def col(*keys):
                return next((i for i, h in enumerate(heads) if any(k in h for k in keys)), None)
            ci = {"g": col("gstin"), "no": col("invoice number", "invoice no"), "val": col("invoice value"),
                  "igst": col("integrated"), "cgst": col("central"), "sgst": col("state"), "name": col("trade", "legal")}
            if ci["g"] is None or ci["no"] is None:
                continue
            out = []
            for i in range(r + (2 if two else 1), len(df)):
                row = df.iloc[i]
                g = str(row.iloc[ci["g"]]).strip().upper()
                if not GSTIN_RE.fullmatch(g):
                    continue
                gst = sum((_num(row.iloc[ci[k]]) or 0) for k in ("igst", "cgst", "sgst") if ci[k] is not None)
                out.append({"gstin": g, "no": str(row.iloc[ci["no"]]).strip(), "gst": round(gst, 2),
                            "value": _num(row.iloc[ci["val"]]) if ci["val"] is not None else None,
                            "name": str(row.iloc[ci["name"]]).strip() if ci["name"] is not None else ""})
            if out:
                return out
    return []


@app.post("/api/reconcile")
def reconcile():
    f = request.files.get("file")
    if not f:
        return jsonify(error="Choose the GSTR-2B Excel file first"), 400
    try:
        portal = portal_rows(f)
    except Exception as e:
        return jsonify(error=f"Could not read the file: {e}"), 422
    if not portal:
        return jsonify(error="No invoice table found. Use the GSTR-2B Excel (B2B sheet)."), 422

    month = (request.form.get("month") or "").strip()
    with closing(db()) as c:  # GSTR-2B is about purchases only
        bills = [dict(r) for r in c.execute("SELECT * FROM bills WHERE COALESCE(kind,'purchase')='purchase' AND COALESCE(doc,'bill')='bill' ORDER BY id")]
    if month:
        bills = [b for b in bills if (find_date(b["date"] or "") or (b["saved_at"] or "")[:10])[:7] == month]

    close = lambda a, b: a is None or b is None or abs(a - b) <= 1
    used, res = set(), {"matched": [], "mismatch": [], "missing_in_2b": [], "missing_in_books": []}
    risk = 0.0
    for b in bills:
        g = (b["gstin"] or "").strip().upper()
        bgst = b["gst_total"] if b["gst_total"] is not None else round(sum(b[k] or 0 for k in ("cgst", "sgst", "igst")), 2)
        rec = {"vendor": b["vendor"], "gstin": g, "bill_no": b["bill_no"], "date": b["date"], "total": b["total"],
               "gst": bgst, "p_no": "", "p_total": None, "p_gst": None, "note": ""}
        key = inv_key(b["bill_no"])
        cand = [i for i, p in enumerate(portal) if i not in used and p["gstin"] == g and key and inv_key(p["no"]) == key]
        if not cand and g:
            cand = [i for i, p in enumerate(portal) if i not in used and p["gstin"] == g
                    and p["value"] is not None and b["total"] is not None and abs(p["value"] - b["total"]) <= 1]
            rec["note"] = "Bill number differs" if cand else ""
        if not cand:
            rec["note"] = rec["note"] or ("No GSTIN on bill" if not g else "Vendor may not have filed")
            res["missing_in_2b"].append(rec)
            risk += bgst or 0
            continue
        used.add(cand[0])
        p = portal[cand[0]]
        rec.update(p_no=p["no"], p_total=p["value"], p_gst=p["gst"])
        diffs = [t for t, ok in (("total differs", close(b["total"], p["value"])), ("GST differs", close(bgst, p["gst"]))) if not ok]
        if diffs:
            rec["note"] = ", ".join(diffs)
            res["mismatch"].append(rec)
        else:
            res["matched"].append(rec)
    for i, p in enumerate(portal):
        if i not in used:
            res["missing_in_books"].append({"vendor": p["name"], "gstin": p["gstin"], "bill_no": "", "date": "", "total": None,
                                            "gst": None, "p_no": p["no"], "p_total": p["value"], "p_gst": p["gst"],
                                            "note": "Not entered in your bills"})
    # one WhatsApp reminder per vendor; a wrong or empty GSTIN is our own entry problem, so leave it out
    with closing(db()) as c:
        phones = dict(c.execute("SELECT gstin, phone FROM vendor_phones").fetchall())
        mine = my_gstin(c)
    vendors = {}
    for r in res["missing_in_2b"]:
        if gstin_checksum_ok(r["gstin"]):
            v = vendors.setdefault(r["gstin"], {"gstin": r["gstin"], "vendor": r["vendor"] or "",
                                                "phone": phones.get(r["gstin"], ""), "bills": []})
            v["bills"].append({k: r[k] for k in ("bill_no", "date", "total", "gst")})
    return jsonify(**res, counts={k: len(v) for k, v in res.items()}, itc_at_risk=round(risk, 2),
                   reminders=list(vendors.values()), month=month, my_gstin=mine)


def wa_number(text):
    """Indian mobile -> 91XXXXXXXXXX. Empty stays empty. None = not a mobile number."""
    d = re.sub(r"[\s()+-]", "", str(text or ""))
    if not d:
        return ""
    m = re.fullmatch(r"(?:91|0)?([6-9][0-9]{9})", d)
    return "91" + m.group(1) if m else None


@app.post("/api/vendor-phone")
def vendor_phone():
    data = request.get_json(silent=True) or {}
    gstin = str(data.get("gstin") or "").strip().upper()
    phone = wa_number(data.get("phone"))
    if not gstin_checksum_ok(gstin):
        return jsonify(error="Vendor GSTIN is not valid"), 400
    if phone is None:
        return jsonify(error="Enter a 10 digit mobile number"), 400
    with closing(db()) as c, c:
        if phone:
            c.execute("INSERT OR REPLACE INTO vendor_phones VALUES(?,?)", (gstin, phone))
        else:
            c.execute("DELETE FROM vendor_phones WHERE gstin=?", (gstin,))
    return jsonify(ok=True, phone=phone)


def tally_taxes(r, mine):
    """CGST / SGST / IGST amounts for one voucher. None = the split is not clear, so do not export."""
    parts = {k: round(r[k], 2) for k in ("cgst", "sgst", "igst") if r[k]}
    gst = r["gst_total"]
    if not gst or (parts and abs(sum(parts.values()) - gst) <= 1):
        return parts
    if parts:
        return None  # parts are filled but do not add up to the GST total
    # only the GST total is known: decide from the two state codes
    party = (r["gstin"] or "").strip().upper()
    if not (gstin_checksum_ok(mine) and gstin_checksum_ok(party)) or party == mine:
        return None
    if party[:2] != mine[:2]:
        return {"igst": round(gst, 2)}
    half = round(gst / 2, 2)
    return {"cgst": half, "sgst": round(gst - half, 2)}


@app.get("/api/tally")
def tally_xml():
    """Purchase or sales vouchers (?kind=) as Tally import XML. Ledger names come from the query string."""
    q = request.args
    kind = kind_arg()
    sales = kind == "sales"
    vname = "Sales" if sales else "Purchase"
    side = "Output" if sales else "Input"
    main = (q.get("purchase") or vname).strip()  # purchase / sales ledger
    taxes_cfg = {"cgst": (q.get("cgst") or f"{side} CGST").strip(),
                 "sgst": (q.get("sgst") or f"{side} SGST").strip(),
                 "igst": (q.get("igst") or f"{side} IGST").strip()}
    heads = {"cgst": "Central Tax", "sgst": "State Tax", "igst": "Integrated Tax"}
    with closing(db()) as c:
        rows = [dict(r) for r in c.execute(f"SELECT * FROM bills WHERE {KIND_WHERE} ORDER BY id", (kind,))]
        mine = my_gstin(c)
    if q.get("all") != "1":
        rows = [r for r in rows if not r["tally_at"]]  # skip already exported
    exported = []

    def entry(name, amount, debit):
        """Tally: debit = ISDEEMEDPOSITIVE Yes with a negative amount, credit = No with a positive amount."""
        return (f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>{esc(name)}</LEDGERNAME>"
                f"<ISDEEMEDPOSITIVE>{'Yes' if debit else 'No'}</ISDEEMEDPOSITIVE>"
                f"<AMOUNT>{-amount if debit else amount:.2f}</AMOUNT></ALLLEDGERENTRIES.LIST>")

    def ledger(name, parent, extra=""):
        return (f'<TALLYMESSAGE xmlns:UDF="TallyUDF"><LEDGER NAME={quoteattr(name)} ACTION="Create">'
                f"<NAME.LIST><NAME>{esc(name)}</NAME></NAME.LIST><PARENT>{parent}</PARENT>{extra}"
                "</LEDGER></TALLYMESSAGE>")

    vouchers, vendors, used_tax, skipped, unclear = [], {}, set(), 0, 0
    for r in rows:
        ret = doc_of(r["doc"]) == "return"
        if ret:
            r = absolute(r)  # amounts are stored with a minus sign
        vtype = ("Credit Note" if sales else "Debit Note") if ret else vname
        date = find_date(r["date"] or "").replace("-", "")
        vendor = (r["vendor"] or "").strip()
        total = r["total"]
        if not (date and vendor and total):
            skipped += 1
            continue
        taxes = tally_taxes(r, mine)
        if taxes is None:
            skipped += 1
            unclear += 1
            continue
        taxable = round(total - sum(taxes.values()), 2)
        if taxable <= 0:
            skipped += 1
            continue
        exported.append(r["id"])
        vendors.setdefault(vendor, (r["gstin"] or "").strip())
        used_tax.update(taxes)
        no = (r["bill_no"] or "").strip() or f"B{r['id']}"
        # purchase: party credit, purchase + input tax debit.  sales: party debit, sales + output tax credit.
        party_debit = sales != ret  # a return turns every line round
        body = entry(vendor, total, debit=party_debit) + entry(main, taxable, debit=not party_debit)
        body += "".join(entry(taxes_cfg[k], v, debit=not party_debit) for k, v in taxes.items())
        vouchers.append(
            f'<TALLYMESSAGE xmlns:UDF="TallyUDF"><VOUCHER VCHTYPE="{vtype}" ACTION="Create" '
            'OBJVIEW="Accounting Voucher View">'
            f"<DATE>{date}</DATE><VOUCHERTYPENAME>{vtype}</VOUCHERTYPENAME>"
            f"<VOUCHERNUMBER>{esc(no)}</VOUCHERNUMBER><REFERENCE>{esc(no)}</REFERENCE>"
            f"<PARTYLEDGERNAME>{esc(vendor)}</PARTYLEDGERNAME><NARRATION>Chittai</NARRATION>"
            f"{body}</VOUCHER></TALLYMESSAGE>")

    if not vouchers:
        why = f" {unclear} bill(s) need CGST/SGST/IGST filled." if unclear else ""
        return jsonify(error="No new bills with vendor, date and total to export." + why), 400

    masters = []
    if q.get("masters", "1") == "1":
        masters.append(ledger(main, "Sales Accounts" if sales else "Purchase Accounts"))
        for k in used_tax:
            masters.append(ledger(taxes_cfg[k], "Duties &amp; Taxes",
                                  f"<TAXTYPE>GST</TAXTYPE><GSTDUTYHEAD>{heads[k]}</GSTDUTYHEAD>"))
        for name, gstin in vendors.items():
            masters.append(ledger(name, "Sundry Debtors" if sales else "Sundry Creditors",
                                  "<ISBILLWISEON>Yes</ISBILLWISEON>" + (f"<PARTYGSTIN>{esc(gstin)}</PARTYGSTIN>" if gstin else "")))

    xml = ('<?xml version="1.0" encoding="UTF-8"?><ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>'
           "<BODY><IMPORTDATA><REQUESTDESC><REPORTNAME>Vouchers</REPORTNAME></REQUESTDESC><REQUESTDATA>"
           + "".join(masters + vouchers) + "</REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>")
    now = datetime.now().isoformat(timespec="seconds")
    with closing(db()) as c, c:
        c.executemany("UPDATE bills SET tally_at=? WHERE id=?", [(now, i) for i in exported])
        audit_row(c, "Tally export", f"{len(exported)} {kind} voucher(s)")
    return Response(xml, mimetype="application/xml", headers={
        "Content-Disposition": f"attachment; filename=tally_{kind}_vouchers.xml",
        "X-Exported": str(len(vouchers)), "X-Skipped": str(skipped), "X-Unclear": str(unclear)})


AUDIT_SKIP = {"/api/read", "/api/read-bulk", "/api/check", "/api/reconcile"}
AUDIT_NAMES = {
    ("POST", "/api/payables/pay"): "Payment added",
    ("POST", "/api/payables/pay-party"): "Payment added (split over bills)",
    ("DELETE", "/api/payables/payment/#"): "Payment removed",
    ("POST", "/api/payables/due"): "Due date changed",
    ("POST", "/api/payables/terms"): "Credit terms changed",
    ("POST", "/api/payables/opening"): "Old bills marked as paid",
    ("DELETE", "/api/payables/opening"): "Old bills un-marked",
    ("PUT", "/api/bills/#/items"): "Bill items edited",
    ("POST", "/api/my-gstin"): "Own GSTIN set",
    ("POST", "/api/vendor-phone"): "Vendor phone saved",
    ("POST", "/api/restore"): "Backup restored",
    ("POST", "/api/account/password"): "Password changed",
}


@app.after_request
def log_changes(resp):
    """Every successful change goes into the activity log. Handlers set g.audit when they know more."""
    if (request.method in ("POST", "PUT", "DELETE") and request.path.startswith("/api/") and resp.status_code < 400
            and request.path not in AUDIT_SKIP and g.get("user")):
        action, detail = g.get("audit") or (None, None)
        if not action:
            action = AUDIT_NAMES.get((request.method, re.sub(r"\d+", "#", request.path)), f"{request.method} {request.path}")
            data = request.get_json(silent=True)
            bits = [f"{k}={v}" for k, v in (request.view_args or {}).items()]
            if isinstance(data, dict):
                bits += [f"{k}={data[k]}" for k in ("bill_id", "amount", "paid_on", "mode", "due_date", "credit_days",
                                                    "key", "before", "gstin", "phone") if data.get(k) not in (None, "")]
            detail = ", ".join(bits)
        try:
            with closing(db()) as c, c:
                audit_row(c, action, detail)
        except sqlite3.Error:
            app.logger.exception("Activity log failed")
    return resp


@app.get("/api/audit")
@admin_if_shared
def audit_list():
    with closing(db()) as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM audit ORDER BY id DESC LIMIT 500")]
    return jsonify(rows=rows)


from payables import payables_blueprint
app.register_blueprint(payables_blueprint(db, norm))
app.register_blueprint(items_blueprint(db))

from gstreport import gst_report_blueprint
app.register_blueprint(gst_report_blueprint(db))

from gstr1 import gstr1_blueprint
app.register_blueprint(gstr1_blueprint(db))

from expenses import expenses_blueprint
app.register_blueprint(expenses_blueprint(db))

from ledger import ledger_blueprint
app.register_blueprint(ledger_blueprint(db, norm, inject_nav, BASE))

if __name__ == "__main__":
    # Listens on the network; phone.py refuses other devices until the admin turns phone access on.
    host = os.environ.get("HOST", "0.0.0.0")
    app.run(host=host, port=5000, debug=False)