"""Vendor / customer ledger: every bill and every payment of one party, with a running balance.

Open /ledger for vendors (purchase), /ledger?kind=sales for customers (sales).

Hook up in app.py (after the other register_blueprint lines):

    from ledger import ledger_blueprint
    app.register_blueprint(ledger_blueprint(db, norm, inject_nav, BASE))
"""
import io
import os
from contextlib import closing
from datetime import date

import pandas as pd
from flask import Blueprint, Response, g, jsonify, request, send_file

from parser import find_date
from payables import SCHEMA, load_bills


def ledger_blueprint(db, norm, inject_nav, base):
    bp = Blueprint("ledger", __name__)

    def kind_arg():
        return "sales" if request.args.get("kind") == "sales" else "purchase"

    def vkey(r):
        """Party identity: GSTIN if the bill has one, else the cleaned name."""
        gstin = (r["gstin"] or "").strip().upper()
        return gstin or "N:" + norm(r["vendor"])

    def gst_of(r):
        if r["gst_total"] is not None:
            return r["gst_total"]
        return sum(r[k] or 0 for k in ("cgst", "sgst", "igst"))

    def bill_day(r):
        return find_date(r["date"] or "") or (r["saved_at"] or "")[:10]

    @bp.get("/ledger")
    def page():
        # The page reads ?kind= itself (labels and API calls), so the HTML is served as it is.
        with open(os.path.join(base, "ledger.html"), encoding="utf-8") as fh:
            html = fh.read()
        return Response(inject_nav(html, g.user), mimetype="text/html")

    @bp.get("/api/vendors")
    def vendors():
        with closing(db()) as c:
            rows = c.execute("SELECT * FROM bills WHERE COALESCE(kind,'purchase')=?", (kind_arg(),)).fetchall()
        out = {}
        for r in rows:
            k = vkey(r)
            v = out.setdefault(k, {"key": k, "name": r["vendor"] or "Unknown", "gstin": (r["gstin"] or "").upper(),
                                   "bills": 0, "total": 0.0, "gst": 0.0, "last": ""})
            v["bills"] += 1
            v["total"] = round(v["total"] + (r["total"] or 0), 2)
            v["gst"] = round(v["gst"] + gst_of(r), 2)
            v["last"] = max(v["last"], bill_day(r))
            if r["vendor"]:
                v["name"] = r["vendor"]
        return jsonify(vendors=sorted(out.values(), key=lambda v: v["name"].lower()))

    def build(key, start, end, kind):
        """Bills and payments of one party in date order. Balance = bills - payments, carried line by line.
        With a 'from' date, everything before it becomes the opening balance."""
        today = date.today()
        with closing(db()) as c:
            c.executescript(SCHEMA)  # payment tables, in case Payables was never opened
            rows = [r for r in c.execute("SELECT * FROM bills WHERE COALESCE(kind,'purchase')=?", (kind,))
                    if vkey(r) == key]
            ids = {r["id"] for r in rows}
            pays = [p for p in c.execute(
                """SELECT p.* FROM payments p JOIN bills b ON b.id = p.bill_id
                   WHERE COALESCE(b.kind,'purchase')=?""", (kind,)) if p["bill_id"] in ids]
            info = {b["id"]: b for b in load_bills(c, norm, today, kind)[0]}

        bill_no = {r["id"]: r["bill_no"] or "" for r in rows}
        entries = []
        for r in rows:
            p = info.get(r["id"], {})  # bills without a total are not in Payables
            entries.append({"type": "bill", "id": r["id"], "date": bill_day(r), "bill_no": r["bill_no"] or "",
                            "amount": r["total"] or 0, "gst": round(gst_of(r), 2), "paid": 0,
                            "pending": p.get("balance", 0), "due": p.get("due", ""),
                            "days_to_due": p.get("days_to_due"), "note": "",
                            "transport": r["transport"] or "", "lr_no": r["lr_no"] or "",
                            "freight": r["freight"] or 0, "received": r["received"] or ""})
        for p in pays:
            entries.append({"type": "payment", "id": p["id"], "date": p["paid_on"],
                            "bill_no": bill_no.get(p["bill_id"], ""), "amount": 0, "gst": 0,
                            "paid": p["amount"], "pending": 0, "due": "", "days_to_due": None,
                            "note": " ".join(x for x in (p["mode"], p["ref"]) if x),
                            "transport": "", "lr_no": "", "freight": 0, "received": ""})
        # same day: bill first, then its payment
        entries.sort(key=lambda x: (x["date"], x["type"] == "payment", x["id"]))

        opening = round(sum(x["amount"] - x["paid"] for x in entries if start and x["date"] < start), 2)
        shown = [x for x in entries if not (start and x["date"] < start) and not (end and x["date"] > end)]
        run = opening
        for x in shown:
            run = round(run + x["amount"] - x["paid"], 2)
            x["running"] = run

        all_bills = [x for x in entries if x["type"] == "bill"]
        bills_shown = [x for x in shown if x["type"] == "bill"]
        summary = {"bills": len(bills_shown),
                   "total": round(sum(x["amount"] for x in bills_shown), 2),
                   "gst": round(sum(x["gst"] for x in bills_shown), 2),
                   "paid": round(sum(x["paid"] for x in shown), 2),
                   "opening": opening,
                   "closing": run,  # balance at the end of the chosen range
                   # pending and overdue are as of today, whatever range is chosen
                   "pending": round(sum(x["pending"] for x in all_bills), 2),
                   "overdue": round(sum(x["pending"] for x in all_bills
                                        if x["pending"] and x["days_to_due"] is not None and x["days_to_due"] < 0), 2)}
        name = next((r["vendor"] for r in rows if r["vendor"]), "Unknown")
        gstin = next((r["gstin"] for r in rows if r["gstin"]), "")
        return name, gstin, shown, summary

    @bp.get("/api/ledger")
    def ledger():
        key = request.args.get("vendor", "")
        if not key:
            return jsonify(error="Choose a vendor or customer"), 400
        start, end = request.args.get("from", ""), request.args.get("to", "")
        name, gstin, items, summary = build(key, start, end, kind_arg())
        return jsonify(vendor=name, gstin=gstin, rows=items, summary=summary)

    @bp.get("/api/ledger/excel")
    def ledger_excel():
        key = request.args.get("vendor", "")
        if not key:
            return jsonify(error="Choose a vendor or customer"), 400
        start, end = request.args.get("from", ""), request.args.get("to", "")
        sales = kind_arg() == "sales"
        name, gstin, items, s = build(key, start, end, kind_arg())

        lines = []
        if start:
            lines.append([start, "Opening balance", "", None, None, None, s["opening"], "", "", "", "", None, ""])
        for x in items:
            if x["type"] == "bill":
                lines.append([x["date"], "Return" if x["amount"] < 0 else "Bill", x["bill_no"], x["amount"], x["gst"], None, x["running"],
                              x["due"] if x["pending"] else "", "", x["transport"], x["lr_no"],
                              x["freight"] or None, x["received"]])
            else:
                lines.append([x["date"], "Receipt" if sales else "Payment", x["bill_no"], None, None, x["paid"],
                              x["running"], "", x["note"], "", "", None, ""])
        lines.append(["", "TOTAL", "", s["total"], s["gst"], s["paid"], s["closing"], "", "", "", "", None, ""])
        df = pd.DataFrame(lines, columns=[
            "Date", "Type", "Bill No", "Bill Amount", "GST", "Received" if sales else "Paid", "Balance",
            "Due Date", "Mode / Ref", "Transport", "LR No", "Freight", "Goods Received"])

        buf = io.BytesIO()
        with pd.ExcelWriter(buf, engine="openpyxl") as w:
            df.to_excel(w, sheet_name="Ledger", index=False, startrow=3)
            ws = w.sheets["Ledger"]
            ws["A1"] = name
            ws["A2"] = f"GSTIN: {gstin}" if gstin else ""
            ws["A3"] = f"Period: {start or 'start'} to {end or 'today'}"
            for col, width in zip("ABCDEFGHIJKLM", (12, 16, 16, 14, 12, 14, 14, 12, 20, 18, 14, 12, 14)):
                ws.column_dimensions[col].width = width
        buf.seek(0)
        safe = "".join(ch if ch.isalnum() else "_" for ch in name)[:30] or "ledger"
        return send_file(buf, as_attachment=True, download_name=f"ledger_{safe}.xlsx",
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    return bp