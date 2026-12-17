"""Payables (purchase bills) and Receivables (sales bills): whom to pay / who owes us, how much, and by when.

Add to app.py, just above `if __name__ == "__main__":`

    from payables import payables_blueprint
    app.register_blueprint(payables_blueprint(db, norm))

Open /payables for purchase, /payables?kind=sales for receivables.
"""
import math
import os
import re
from contextlib import closing
from datetime import date, datetime, timedelta

from flask import Blueprint, Response, g, jsonify, request

from auth import admin_if_shared, inject_nav
from parser import find_date

BASE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DAYS = 30          # vendor / customer with no terms set
MSME_NO_AGREEMENT = 15     # MSMED Act: no written agreement
MSME_MAX = 45              # MSMED Act: outer limit with written agreement
ITC_DAYS = 180             # GST Rule 37
ITC_WARN_FROM = 150
PAID_TOLERANCE = 0.5       # round-off paise
OPENING = "Old (already paid)"

SCHEMA = """
CREATE TABLE IF NOT EXISTS payments(id INTEGER PRIMARY KEY AUTOINCREMENT,
    bill_id INTEGER NOT NULL, amount REAL NOT NULL, paid_on TEXT NOT NULL,
    mode TEXT, ref TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS bill_due(bill_id INTEGER PRIMARY KEY, due_date TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS vendor_terms(key TEXT PRIMARY KEY, credit_days INTEGER,
    msme INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS party_phones(key TEXT PRIMARY KEY, phone TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS advances(id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL,
    amount REAL NOT NULL, received_on TEXT NOT NULL, mode TEXT, ref TEXT, used INTEGER NOT NULL DEFAULT 0);
CREATE TRIGGER IF NOT EXISTS bills_delete_payables AFTER DELETE ON bills BEGIN
    DELETE FROM payments WHERE bill_id = OLD.id;
    DELETE FROM bill_due WHERE bill_id = OLD.id;
END;
"""


def iso(text):
    """'2026-12-03' -> date, anything else -> None."""
    try:
        return date.fromisoformat(str(text or "")[:10])
    except ValueError:
        return None


def kind_script(kind, prefixes, rename=False):
    """Static pages (payables.html, ledger.html) do not know about ?kind=. For sales, this small script
    adds it to their API calls, so those pages need no change."""
    if kind != "sales":
        return ""
    return ('<script>(()=>{const P=%s,f=window.fetch;window.fetch=(u,o)=>{'
            'if(typeof u==="string"&&P.some(p=>u.startsWith(p)))u+=(u.includes("?")?"&":"?")+"kind=sales";'
            'return f.call(window,u,o)}})();</script>' % str(list(prefixes)).replace("'", '"'))


def inject_kind(html, kind, prefixes, rename=None):
    script = kind_script(kind, prefixes)
    if not script:
        return html
    if rename:
        for old, new in rename.items():
            html = html.replace(old, new)
    if re.search(r"<head[^>]*>", html):
        return re.sub(r"(<head[^>]*>)", lambda m: m.group(1) + script, html, count=1)
    return script + html


def load_bills(c, norm, today, kind="purchase"):
    """Every bill of this kind with a total, plus paid amount, balance, due date and warnings.
    For sales these are receivables: the balance is what the customer still owes us."""
    sales = kind == "sales"
    paid = {r[0]: r[1] for r in c.execute("SELECT bill_id, SUM(amount) FROM payments GROUP BY bill_id")}
    override = {r[0]: r[1] for r in c.execute("SELECT bill_id, due_date FROM bill_due")}
    terms = {r["key"]: r for r in c.execute("SELECT * FROM vendor_terms")}

    out, no_total = [], 0
    for b in c.execute("SELECT * FROM bills WHERE COALESCE(kind,'purchase')=? ORDER BY id", (kind,)):
        total = b["total"]
        if total and total < 0:   # a return (credit / debit note) is in the ledger, it is not a bill to pay
            continue
        if not total or total <= 0:
            no_total += 1
            continue
        key = ("S:" if sales else "") + norm(b["vendor"])   # customers never clash with vendors
        term = terms.get(key)
        days = term["credit_days"] if term else None
        msme = bool(not sales and term and term["msme"])    # MSME rule is for what WE owe

        read_date = iso(find_date(b["date"] or ""))
        bill_date = read_date or iso(b["saved_at"]) or today
        manual = iso(override.get(b["id"]))
        if msme:
            accepted = iso(b["received_date"]) or bill_date   # goods received date, if entered
            legal = accepted + timedelta(days=min(MSME_NO_AGREEMENT if days is None else days, MSME_MAX))
            due = min(manual or legal, legal)   # cannot be pushed past the MSME limit
        else:
            due = manual or bill_date + timedelta(days=DEFAULT_DAYS if days is None else days)

        done = round(paid.get(b["id"], 0), 2)
        balance = round(total - done, 2)
        if balance <= PAID_TOLERANCE:
            balance = 0.0

        gst = b["gst_total"]
        if gst is None:
            gst = sum(b[k] or 0 for k in ("cgst", "sgst", "igst"))
        age = (today - bill_date).days
        itc = None   # input tax credit time limit: purchase bills only
        if not sales and balance and gst > 0 and (b["gstin"] or "").strip() and age >= ITC_WARN_FROM:
            itc = {"days_left": ITC_DAYS - age,
                   "amount": round(gst * min(balance / total, 1), 2)}

        out.append({
            "id": b["id"], "vendor": (b["vendor"] or "").strip() or ("(no customer name)" if sales else "(no vendor name)"),
            "key": key,
            "bill_no": b["bill_no"] or "", "bill_date": bill_date.isoformat(),
            "date_guessed": read_date is None, "total": total, "paid": done, "balance": balance,
            "due": due.isoformat(), "days_to_due": (due - today).days,
            "msme": msme, "msme_late": bool(msme and balance and today > legal), "itc": itc})
    return out, no_total


AGING = (("current", None, 0), ("d1_30", 1, 30), ("d31_60", 31, 60), ("d60_plus", 61, None))


def aging_bucket(days_to_due):
    """Days past the due date -> bucket name. Not yet due = 'current'."""
    late = -days_to_due
    for name, lo, hi in AGING:
        if lo is None:
            if late < 1:
                return name
        elif late >= lo and (hi is None or late <= hi):
            return name
    return "current"


def wa_number(text):
    """Indian mobile -> 91XXXXXXXXXX. Empty stays empty. None = not a mobile number."""
    d = re.sub(r"[\s()+-]", "", str(text or ""))
    if not d:
        return ""
    m = re.fullmatch(r"(?:91|0)?([6-9][0-9]{9})", d)
    return "91" + m.group(1) if m else None


def summarise(bills):
    open_bills = sorted((b for b in bills if b["balance"]), key=lambda b: (b["due"], b["id"]))
    vendors = {}
    aging = {name: 0.0 for name, _, _ in AGING}
    for b in open_bills:
        b["aging"] = aging_bucket(b["days_to_due"])
        aging[b["aging"]] = round(aging[b["aging"]] + b["balance"], 2)
        # bills with no name stay under one shared row
        v = vendors.setdefault(b["key"], {"key": b["key"], "vendor": b["vendor"], "balance": 0,
                                          "overdue": 0, "week": 0, "bills": 0, "next_due": b["due"],
                                          "aging": {name: 0.0 for name, _, _ in AGING}})
        v["aging"][b["aging"]] = round(v["aging"][b["aging"]] + b["balance"], 2)
        v["balance"] = round(v["balance"] + b["balance"], 2)
        v["bills"] += 1
        if b["days_to_due"] < 0:
            v["overdue"] = round(v["overdue"] + b["balance"], 2)
        elif b["days_to_due"] <= 7:
            v["week"] = round(v["week"] + b["balance"], 2)

    def total(items):
        return round(sum(b["balance"] for b in items), 2)

    return {
        "bills": open_bills,
        "vendors": sorted(vendors.values(), key=lambda v: -v["balance"]),
        "totals": {
            "outstanding": total(open_bills),
            "overdue": total(b for b in open_bills if b["days_to_due"] < 0),
            "week": total(b for b in open_bills if 0 <= b["days_to_due"] <= 7),
            "itc_risk": round(sum(b["itc"]["amount"] for b in open_bills if b["itc"]), 2)},
        "aging": aging}


def split_amount(bills, amount):
    """Fill the oldest bill first. Returns (parts, extra); extra is money left after every bill is paid."""
    parts, left = [], round(amount, 2)
    for b in sorted(bills, key=lambda b: (b["bill_date"], b["id"])):
        if left <= 0:
            break
        pay = round(min(left, b["balance"]), 2)
        left = round(left - pay, 2)
        parts.append({"id": b["id"], "bill_no": b["bill_no"], "bill_date": b["bill_date"],
                      "balance": b["balance"], "pay": pay, "after": round(b["balance"] - pay, 2)})
    return parts, left


# "One payment, many bills" button and box, added to the payables / receivables page.
SPLIT_UI = """
<button id="spOpen" type="button" style="position:fixed;right:18px;bottom:18px;z-index:50;padding:12px 18px;border:0;border-radius:99px;background:#0d9488;color:#fff;font:600 15px system-ui;cursor:pointer">&#8377; One payment, many bills</button>
<dialog id="spDlg" style="width:min(560px,95vw);border:1px solid #cbd5e1;border-radius:12px;padding:18px;font:15px system-ui;color:#0f172a;background:#fff">
  <h3 style="margin:0 0 12px">One payment, oldest bills first</h3>
  <div id="spForm" style="display:grid;gap:8px">
    <select id="spParty" aria-label="Name" style="padding:8px"></select>
    <input id="spAmount" type="number" min="0" step="0.01" placeholder="Amount" aria-label="Amount" style="padding:8px">
    <input id="spDate" type="date" aria-label="Payment date" style="padding:8px">
    <input id="spMode" placeholder="Mode (Cash / UPI / Bank)" aria-label="Mode" style="padding:8px">
    <input id="spRef" placeholder="Reference no" aria-label="Reference" style="padding:8px">
    <label style="display:flex;gap:8px;align-items:center"><input id="spAdv" type="checkbox"> Keep extra amount as advance</label>
  </div>
  <div id="spOut" style="margin:12px 0;max-height:40vh;overflow:auto;white-space:pre-line"></div>
  <button id="spShow" type="button">Show split</button>
  <button id="spSave" type="button" disabled>Save payment</button>
  <button id="spClose" type="button">Close</button>
</dialog>
<script>(()=>{
const $=id=>document.getElementById(id), money=n=>"\u20b9"+Number(n).toLocaleString("en-IN",{minimumFractionDigits:2});
const call=async(url,opt)=>{const r=await fetch(url,opt),b=await r.json().catch(()=>({}));if(!r.ok)throw new Error(b.error||"Error "+r.status);return b};
const data=dry=>({key:$("spParty").value,amount:$("spAmount").value,paid_on:$("spDate").value,mode:$("spMode").value,ref:$("spRef").value,advance:$("spAdv").checked,dry_run:dry});
const send=dry=>call("/api/payables/pay-party",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(data(dry))});
$("spForm").oninput=()=>{$("spSave").disabled=true;$("spOut").textContent=""};
$("spOpen").onclick=async()=>{
  $("spDlg").showModal();$("spForm").oninput();
  try{const d=await call("/api/payables");
    $("spDate").value=d.today;
    $("spParty").replaceChildren(...d.vendors.filter(v=>v.key&&v.key!=="S:").map(v=>new Option(v.vendor+" - "+money(v.balance),v.key)));
  }catch(e){$("spOut").textContent=e.message}
};
$("spShow").onclick=async()=>{
  try{const d=await send(true);
    $("spOut").textContent=(d.advance>0?"Advance kept: "+money(d.advance)+"\\n":"")+d.parts.map(p=>"Bill "+(p.bill_no||"#"+p.id)+" ("+p.bill_date+"): "+money(p.pay)+(p.after>0?"  |  balance "+money(p.after):"  |  fully paid")).join("\\n");
    $("spSave").disabled=false;
  }catch(e){$("spSave").disabled=true;$("spOut").textContent=e.message}
};
$("spSave").onclick=async()=>{
  $("spSave").disabled=true;
  try{await send(false);location.reload()}catch(e){$("spOut").textContent=e.message}
};
$("spClose").onclick=()=>$("spDlg").close();
})();</script>
"""


def add_split_ui(html):
    head, tag, tail = html.rpartition("</body>")
    return head + SPLIT_UI + tag + tail if tag else html + SPLIT_UI


def payables_blueprint(db, norm):
    bp = Blueprint("payables", __name__)

    def conn():
        c = db()
        c.executescript(SCHEMA)   # also upgrades a restored older backup
        return c

    def body():
        return request.get_json(silent=True) or {}

    def bad(message, code=400):
        return jsonify(error=message), code

    def kind_arg():
        return "sales" if request.args.get("kind") == "sales" else "purchase"

    def add_payment(c, bill_id, amount, paid_on, mode, ref):
        c.execute("INSERT INTO payments(bill_id,amount,paid_on,mode,ref,created_at) VALUES(?,?,?,?,?,?)",
                  (bill_id, amount, paid_on, mode, ref, datetime.now().isoformat(timespec="seconds")))

    @bp.get("/payables")
    def page():
        with open(os.path.join(BASE, "payables.html"), encoding="utf-8") as fh:
            html = fh.read()
        html = inject_kind(html, kind_arg(), ["/api/payables"],
                           rename={"Payables": "Receivables"}
                           if kind_arg() == "sales" else None)
        html = add_split_ui(html)   # after the rename, so its API address stays the same
        return Response(inject_nav(html, g.user), mimetype="text/html")  # menu bar, same as other pages

    @bp.get("/api/payables")
    def listing():
        today = date.today()
        kind = kind_arg()
        with closing(conn()) as c:
            bills, no_total = load_bills(c, norm, today, kind)
            terms = {r["key"]: {"credit_days": r["credit_days"], "msme": bool(r["msme"])}
                     for r in c.execute("SELECT * FROM vendor_terms")}
            history = [dict(r) for r in c.execute(
                """SELECT p.id, p.amount, p.paid_on, p.mode, p.ref, b.vendor, b.bill_no
                   FROM payments p JOIN bills b ON b.id = p.bill_id
                   WHERE p.mode IS NOT ? AND COALESCE(b.kind,'purchase')=?
                   ORDER BY p.id DESC LIMIT 30""", (OPENING, kind))]
            phones = dict(c.execute("SELECT key, phone FROM party_phones").fetchall())
            advances = [dict(r) for r in c.execute(
                "SELECT * FROM advances WHERE used=0 AND key LIKE ? ORDER BY id DESC",
                ("S:%" if kind == "sales" else "%",))]
            if kind != "sales":
                advances = [a for a in advances if not a["key"].startswith("S:")]
        return jsonify(**summarise(bills), terms=terms, history=history, phones=phones, advances=advances,
                       no_total=no_total, today=today.isoformat(), kind=kind)

    @bp.post("/api/payables/pay")
    def pay():
        d = body()
        try:
            bill_id = int(d.get("bill_id"))
            amount = round(float(d.get("amount")), 2)
        except (TypeError, ValueError, OverflowError):
            return bad("Enter a valid amount")
        if not math.isfinite(amount) or amount <= 0:
            return bad("Amount must be more than zero")
        paid_on = iso(d.get("paid_on") or date.today().isoformat())
        if not paid_on or paid_on > date.today():
            return bad("Payment date is invalid or in the future")
        with closing(conn()) as c, c:
            c.execute("BEGIN IMMEDIATE")   # a double click cannot pay twice
            bill = c.execute("SELECT total FROM bills WHERE id=?", (bill_id,)).fetchone()
            if not bill:
                return bad("Bill not found", 404)
            done = c.execute("SELECT COALESCE(SUM(amount),0) FROM payments WHERE bill_id=?",
                             (bill_id,)).fetchone()[0]
            balance = round((bill["total"] or 0) - done, 2)
            if amount > balance + PAID_TOLERANCE:
                return bad(f"Only {max(balance, 0):.2f} is pending on this bill")
            add_payment(c, bill_id, amount, paid_on.isoformat(),
                        str(d.get("mode") or "").strip(), str(d.get("ref") or "").strip())
        return jsonify(ok=True)

    @bp.post("/api/payables/pay-party")
    def pay_party():
        """One amount from / to one party, split over its pending bills, oldest first."""
        d = body()
        key = str(d.get("key") or "")
        if key in ("", "S:"):
            return bad("Choose a name")
        try:
            amount = round(float(d.get("amount")), 2)
        except (TypeError, ValueError, OverflowError):
            return bad("Enter a valid amount")
        if not math.isfinite(amount) or amount <= 0:
            return bad("Amount must be more than zero")
        paid_on = iso(d.get("paid_on") or date.today().isoformat())
        if not paid_on or paid_on > date.today():
            return bad("Payment date is invalid or in the future")
        with closing(conn()) as c, c:
            c.execute("BEGIN IMMEDIATE")   # balances cannot change between the split and the save
            bills, _ = load_bills(c, norm, date.today(), kind_arg())
            if (key.startswith("S:")) != (kind_arg() == "sales"):
                return bad("This name belongs to the other list", 404)
            pending = [b for b in bills if b["key"] == key and b["balance"]]
            advance = 0.0
            if not pending:
                if d.get("advance") is not True:
                    return bad("No pending bills for this name. Tick 'keep as advance' to record it", 404)
                parts, advance = [], amount
            else:
                parts, extra = split_amount(pending, amount)
                if extra > PAID_TOLERANCE:
                    if d.get("advance") is not True:
                        total = sum(b["balance"] for b in pending)
                        return bad(f"Only {total:.2f} is pending. Tick 'keep as advance' to keep "
                                   f"the extra {extra:.2f} as an advance")
                    advance = extra
                else:
                    parts[-1]["pay"] = round(parts[-1]["pay"] + extra, 2)   # keep round-off paise
            if d.get("dry_run") is not True:
                for p in parts:
                    add_payment(c, p["id"], p["pay"], paid_on.isoformat(),
                                str(d.get("mode") or "").strip(), str(d.get("ref") or "").strip())
                if advance > PAID_TOLERANCE:
                    c.execute("INSERT INTO advances(key,amount,received_on,mode,ref) VALUES(?,?,?,?,?)",
                              (key, advance, paid_on.isoformat(), str(d.get("mode") or "").strip(),
                               str(d.get("ref") or "").strip()))
        return jsonify(ok=True, parts=parts, advance=round(advance, 2))

    @bp.post("/api/payables/advance/apply")
    def apply_advance():
        """Use an unused advance on the oldest pending bills of the same name."""
        d = body()
        try:
            adv_id = int(d.get("id"))
        except (TypeError, ValueError):
            return bad("Advance not found", 404)
        with closing(conn()) as c, c:
            c.execute("BEGIN IMMEDIATE")
            adv = c.execute("SELECT * FROM advances WHERE id=? AND used=0", (adv_id,)).fetchone()
            if not adv:
                return bad("Advance not found or already used", 404)
            bills, _ = load_bills(c, norm, date.today(), "sales" if adv["key"].startswith("S:") else "purchase")
            pending = [b for b in bills if b["key"] == adv["key"] and b["balance"]]
            if not pending:
                return bad("No pending bills for this name", 404)
            parts, _ = split_amount(pending, adv["amount"])
            used = round(sum(p["pay"] for p in parts), 2)
            for p in parts:
                add_payment(c, p["id"], p["pay"], date.today().isoformat(), "Advance adjusted", f"adv#{adv_id}")
            left = round(adv["amount"] - used, 2)
            if left > PAID_TOLERANCE:
                c.execute("UPDATE advances SET amount=? WHERE id=?", (left, adv_id))
            else:
                c.execute("UPDATE advances SET used=1 WHERE id=?", (adv_id,))
        return jsonify(ok=True, applied=used, left=max(left, 0))

    @bp.post("/api/payables/phone")
    def set_phone():
        d = body()
        raw_key = str(d.get("key") or "")
        key = ("S:" + norm(raw_key[2:])) if raw_key.startswith("S:") else norm(raw_key)
        phone = wa_number(d.get("phone"))
        if not key or key == "S:":
            return bad("Choose a name")
        if phone is None:
            return bad("Enter a 10 digit mobile number")
        with closing(conn()) as c, c:
            if phone:
                c.execute("INSERT OR REPLACE INTO party_phones VALUES(?,?)", (key, phone))
            else:
                c.execute("DELETE FROM party_phones WHERE key=?", (key,))
        return jsonify(ok=True, phone=phone)

    @bp.get("/api/payables/reminders")
    def reminders():
        """One WhatsApp reminder per customer with overdue bills (sales) or per vendor (purchase)."""
        from urllib.parse import quote
        kind = kind_arg()
        with closing(conn()) as c:
            bills, _ = load_bills(c, norm, date.today(), kind)
            phones = dict(c.execute("SELECT key, phone FROM party_phones").fetchall())
            adv = {}
            for r in c.execute("SELECT key, SUM(amount) FROM advances WHERE used=0 GROUP BY key"):
                adv[r[0]] = r[1]
        late = {}
        for b in bills:
            if b["balance"] and b["days_to_due"] < 0:
                late.setdefault(b["key"], []).append(b)
        out = []
        for key, items in late.items():
            name, total = items[0]["vendor"], round(sum(b["balance"] for b in items), 2)
            lines = "\n".join(f"- Bill {b['bill_no'] or '#' + str(b['id'])} ({b['bill_date']}): Rs {b['balance']:,.2f}"
                              for b in sorted(items, key=lambda b: b["due"]))
            text = (f"Hello {name}, a gentle reminder. These bills are pending:\n{lines}\n"
                    f"Total: Rs {total:,.2f}. Please arrange the payment. Thank you.")
            phone = phones.get(key, "")
            out.append({"key": key, "name": name, "phone": phone, "overdue": total, "bills": len(items),
                        "advance": round(adv.get(key, 0), 2), "text": text,
                        "link": f"https://wa.me/{phone}?text={quote(text)}" if phone else ""})
        return jsonify(reminders=sorted(out, key=lambda r: -r["overdue"]), kind=kind)

    @bp.delete("/api/payables/payment/<int:payment_id>")
    @admin_if_shared
    def undo(payment_id):
        with closing(conn()) as c, c:
            c.execute("DELETE FROM payments WHERE id=?", (payment_id,))
        return jsonify(ok=True)

    @bp.post("/api/payables/due")
    def set_due():
        d = body()
        try:
            bill_id = int(d.get("bill_id"))
        except (TypeError, ValueError):
            return bad("Bill not found", 404)
        due = iso(d.get("due_date"))
        if d.get("due_date") and not due:
            return bad("Invalid date")
        with closing(conn()) as c, c:
            if not c.execute("SELECT 1 FROM bills WHERE id=?", (bill_id,)).fetchone():
                return bad("Bill not found", 404)
            if due:
                c.execute("INSERT OR REPLACE INTO bill_due VALUES(?,?)", (bill_id, due.isoformat()))
            else:
                c.execute("DELETE FROM bill_due WHERE bill_id=?", (bill_id,))
        return jsonify(ok=True)

    @bp.post("/api/payables/terms")
    def set_terms():
        d = body()
        raw_key = str(d.get("key") or "")
        # customer keys start with "S:"; norm() would strip that, so keep the prefix
        key = ("S:" + norm(raw_key[2:])) if raw_key.startswith("S:") else norm(raw_key)
        if not key or key == "S:":
            return bad("This bill needs a name first")
        raw = str(d.get("credit_days") if d.get("credit_days") is not None else "").strip()
        try:
            days = int(raw) if raw else None
        except ValueError:
            return bad("Credit days must be a whole number")
        if days is not None and not 0 <= days <= 365:
            return bad("Credit days must be between 0 and 365")
        with closing(conn()) as c, c:
            c.execute("INSERT OR REPLACE INTO vendor_terms VALUES(?,?,?)",
                      (key, days, 0 if key.startswith("S:") else (1 if d.get("msme") else 0)))
        return jsonify(ok=True)

    @bp.post("/api/payables/opening")
    @admin_if_shared
    def mark_old_paid():
        """One-time setup: bills dated before a day were already paid."""
        d = body()
        before = iso(d.get("before"))
        if not before or before > date.today():
            return bad("Choose a date, today or earlier")
        with closing(conn()) as c, c:
            c.execute("BEGIN IMMEDIATE")
            bills, _ = load_bills(c, norm, date.today(), kind_arg())
            old = [b for b in bills if b["balance"] and b["bill_date"] < before.isoformat()]
            if not d.get("dry_run"):
                for b in old:
                    add_payment(c, b["id"], b["balance"], b["bill_date"], OPENING, "")
        return jsonify(count=len(old), amount=round(sum(b["balance"] for b in old), 2))

    @bp.delete("/api/payables/opening")
    @admin_if_shared
    def undo_old():
        with closing(conn()) as c, c:
            n = c.execute("""DELETE FROM payments WHERE mode=? AND bill_id IN
                             (SELECT id FROM bills WHERE COALESCE(kind,'purchase')=?)""",
                          (OPENING, kind_arg())).rowcount
        return jsonify(removed=n)

    return bp