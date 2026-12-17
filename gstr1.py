"""GSTR-1 ready tables (B2B, B2CL, B2CS, CDNR, CDNUR, HSN) for one month, or a quarter (QRMP), as an Excel file.

Tax rates come from the item lines (exact GST %). When a bill has no usable item lines, the rate is
estimated as GST / taxable value and the bill is listed in the "Check" sheet.
Credit notes (sales returns) are stored with a minus sign; here they are shown as positive notes.

Open /api/gstr1?month=2026-12 for the counts and the list of things to check, and
/api/gstr1/excel?month=2026-12 for the file. For a quarter add &to=2026-12 and use month=2026-10.
"""
import io
import re
from contextlib import closing
from datetime import date

import pandas as pd
from flask import Blueprint, jsonify, request, send_file

from gstreport import slab
from parser import GSTIN_RE, find_date

B2CL_LIMIT = 100000  # inter-state sale to an unregistered person above this goes in B2CL (from Aug 2024)
MONTH_RE = re.compile(r"\d{4}-(0[1-9]|1[0-2])")

STATES = {
    "01": "Jammu & Kashmir", "02": "Himachal Pradesh", "03": "Punjab", "04": "Chandigarh", "05": "Uttarakhand",
    "06": "Haryana", "07": "Delhi", "08": "Rajasthan", "09": "Uttar Pradesh", "10": "Bihar", "11": "Sikkim",
    "12": "Arunachal Pradesh", "13": "Nagaland", "14": "Manipur", "15": "Mizoram", "16": "Tripura",
    "17": "Meghalaya", "18": "Assam", "19": "West Bengal", "20": "Jharkhand", "21": "Odisha",
    "22": "Chhattisgarh", "23": "Madhya Pradesh", "24": "Gujarat", "26": "Dadra & Nagar Haveli and Daman & Diu",
    "27": "Maharashtra", "29": "Karnataka", "30": "Goa", "31": "Lakshadweep", "32": "Kerala", "33": "Tamil Nadu",
    "34": "Puducherry", "35": "Andaman & Nicobar Islands", "36": "Telangana", "37": "Andhra Pradesh",
    "38": "Ladakh", "97": "Other Territory", "99": "Centre Jurisdiction"}

# our unit -> GST portal UQC
UQC = {"nos": "NOS-NUMBERS", "pcs": "PCS-PIECES", "box": "BOX-BOX", "kg": "KGS-KILOGRAMS", "gm": "GMS-GRAMMES",
       "ltr": "LTR-LITRES", "mtr": "MTR-METERS", "set": "SET-SETS", "bag": "BAG-BAGS", "bundle": "BDL-BUNDLES",
       "carton": "CTN-CARTONS", "dozen": "DOZ-DOZENS", "roll": "ROL-ROLLS", "tin": "TIN-TIN", "can": "CAN-CANS",
       "drum": "DRM-DRUMS", "ream": "REM-REAMS", "pkt": "PAC-PACKS", "gross": "GRS-GROSS"}


def uqc_of(unit):
    return UQC.get(str(unit or "").strip().lower(), "OTH-OTHERS")


def pos_label(code):
    return f"{code}-{STATES.get(code, 'State')}" if code else ""


def taxes(rate, taxable, intra):
    """(igst, cgst, sgst) worked out from the rate."""
    t = round(taxable * (rate or 0) / 100, 2)
    if intra:
        half = round(t / 2, 2)
        return 0.0, half, round(t - half, 2)
    return t, 0.0, 0.0


def rate_lines(b, items):
    """[(rate, taxable)] of one bill with positive amounts, and True when the rate had to be estimated."""
    parts = sum(abs(b[k] or 0) for k in ("cgst", "sgst", "igst"))
    gst = abs(b["gst_total"]) if b["gst_total"] is not None else parts
    taxable = round(abs(b["total"]) - gst, 2)
    rated = [(i["gst_rate"], abs(i["amount"] or 0)) for i in items if i["amount"]]
    if rated and all(r is not None for r, _ in rated):
        got = sum(a for _, a in rated)
        if abs(got - taxable) <= max(2.0, taxable * 0.01):
            by = {}
            for r, a in rated:
                by[r] = by.get(r, 0) + a
            top = max(by, key=by.get)
            by[top] = round(by[top] + taxable - got, 2)  # freight / discount / round-off goes to the main rate
            return sorted(by.items()), False
    r = slab(gst, taxable)
    return [(0 if r is None else r, taxable)], True


def month_end(month):
    y, m = int(month[:4]), int(month[5:])
    return f"{y + (m == 12)}-{m % 12 + 1:02d}"


def nice(day):
    try:
        return date.fromisoformat(day).strftime("%d-%b-%Y")
    except ValueError:  # OCR read an impossible date such as 30 Feb
        return day


def build(c, first, last):
    """All GSTR-1 tables for the months first..last (yyyy-mm, inclusive)."""
    mine = (c.execute("SELECT value FROM settings WHERE key='my_gstin'").fetchone() or [""])[0] or ""
    own = mine[:2] if GSTIN_RE.fullmatch(mine) else ""
    items = {}
    for r in c.execute("SELECT * FROM bill_items ORDER BY id"):
        items.setdefault(r["bill_id"], []).append(dict(r))

    t = {k: [] for k in ("b2b", "b2cl", "cdnr", "cdnur")}
    b2cs, hsn, issues = {}, {}, []
    seen = set()

    def issue(b, text):
        issues.append({"Bill id": b["id"], "Bill no": b["bill_no"] or "", "Customer": b["vendor"] or "", "Issue": text})

    for b in c.execute("SELECT * FROM bills WHERE COALESCE(kind,'purchase')='sales' ORDER BY id"):
        day = find_date(b["date"] or "")
        guessed = not day
        day = day or (b["saved_at"] or "")[:10]
        if not (first <= day[:7] <= last) or b["total"] is None:
            continue
        if guessed:
            issue(b, "Date not read from the bill; the saved date is used")
        gstin = (b["gstin"] or "").strip().upper()
        registered = bool(GSTIN_RE.fullmatch(gstin))
        ret = (b["doc"] or "bill") == "return"
        sign = -1 if ret else 1
        value = round(abs(b["total"]), 2)
        no = (b["bill_no"] or "").strip() or f"B{b['id']}"
        if not ret:
            if no in seen:
                issue(b, "Same invoice number appears twice in this period")
            seen.add(no)

        pos = (b["pos"] or "").strip() or (gstin[:2] if registered else "")
        if not pos and own:
            pos = own
            issue(b, "Customer state not known; place of supply taken as your own state")
        if not pos:
            issue(b, "Place of supply missing (set your own GSTIN in settings, or fill Place of supply)")
        intra = (pos == own) if own and pos else not (b["igst"] or 0)

        lines, estimated = rate_lines(b, items.get(b["id"], []))
        if not items.get(b["id"]):
            issue(b, "No item lines: this bill is not in the HSN summary")
        if estimated:
            issue(b, "No item lines with GST %; rate estimated from the tax amount")
        tax_calc = sum(sum(taxes(r, a, intra)) for r, a in lines)
        tax_bill = abs(b["gst_total"]) if b["gst_total"] is not None else sum(abs(b[k] or 0) for k in ("cgst", "sgst", "igst"))
        if abs(tax_calc - tax_bill) > 2:
            issue(b, f"Tax from item rates ({tax_calc:.2f}) differs from tax on the bill ({tax_bill:.2f})")

        def invoice_rows(extra):
            for r, a in lines:
                i, c_, s = taxes(r, a, intra)
                yield {**extra, "Rate": r, "Taxable Value": a, "Integrated Tax": i, "Central Tax": c_, "State/UT Tax": s,
                       "Cess Amount": 0}

        if registered and not ret:
            t["b2b"] += invoice_rows({"GSTIN/UIN of Recipient": gstin, "Receiver Name": b["vendor"] or "",
                                      "Invoice Number": no, "Invoice date": nice(day), "Invoice Value": value,
                                      "Place Of Supply": pos_label(pos), "Reverse Charge": "N",
                                      "Invoice Type": "Regular B2B"})
        elif registered:
            t["cdnr"] += invoice_rows({"GSTIN/UIN of Recipient": gstin, "Receiver Name": b["vendor"] or "",
                                       "Note Number": no, "Note Date": nice(day), "Note Type": "C",
                                       "Place Of Supply": pos_label(pos), "Reverse Charge": "N",
                                       "Note Supply Type": "Regular B2B", "Note Value": value})
        elif not ret and not intra and value > B2CL_LIMIT:
            t["b2cl"] += invoice_rows({"Invoice Number": no, "Invoice date": nice(day), "Invoice Value": value,
                                       "Place Of Supply": pos_label(pos)})
        elif ret and not intra and value > B2CL_LIMIT:
            t["cdnur"] += invoice_rows({"UR Type": "B2CL", "Note Number": no, "Note Date": nice(day),
                                        "Note Type": "C", "Place Of Supply": pos_label(pos), "Note Value": value})
        else:  # small unregistered sales; a small return reduces them
            for r, a in lines:
                i, c_, s = taxes(r, a, intra)
                k = (pos, r)
                row = b2cs.setdefault(k, {"Type": "OE", "Place Of Supply": pos_label(pos), "Rate": r,
                                          "Taxable Value": 0.0, "Integrated Tax": 0.0, "Central Tax": 0.0,
                                          "State/UT Tax": 0.0, "Cess Amount": 0})
                for name, v in (("Taxable Value", a), ("Integrated Tax", i), ("Central Tax", c_), ("State/UT Tax", s)):
                    row[name] = round(row[name] + sign * v, 2)

        # HSN summary: item lines, with the sign of the document
        for it in items.get(b["id"], []):
            if not it["amount"]:
                continue
            h = (it["hsn"] or "").strip()
            if not h:
                issue(b, f"HSN missing for item '{it['name']}'")
            if it["gst_rate"] is None:
                issue(b, f"GST % missing for item '{it['name']}'")
            amount, qty = sign * abs(it["amount"]), sign * abs(it["qty"] or 0)
            i, c_, s = taxes(it["gst_rate"], amount, intra)
            key = (h, uqc_of(it["unit"]), it["gst_rate"])
            g = hsn.setdefault(key, {"HSN": h, "Description": it["name"], "UQC": key[1], "Total Quantity": 0.0,
                                     "Total Value": 0.0, "Rate": it["gst_rate"], "Taxable Value": 0.0,
                                     "Integrated Tax": 0.0, "Central Tax": 0.0, "State/UT Tax": 0.0, "Cess Amount": 0})
            g["Total Quantity"] = round(g["Total Quantity"] + qty, 3)
            g["Taxable Value"] = round(g["Taxable Value"] + amount, 2)
            g["Integrated Tax"] = round(g["Integrated Tax"] + i, 2)
            g["Central Tax"] = round(g["Central Tax"] + c_, 2)
            g["State/UT Tax"] = round(g["State/UT Tax"] + s, 2)
            g["Total Value"] = round(g["Taxable Value"] + g["Integrated Tax"] + g["Central Tax"] + g["State/UT Tax"], 2)

    tables = {"b2b": t["b2b"], "b2cl": t["b2cl"], "b2cs": sorted(b2cs.values(), key=lambda r: (r["Place Of Supply"], r["Rate"])),
              "cdnr": t["cdnr"], "cdnur": t["cdnur"],
              "hsn": sorted(hsn.values(), key=lambda r: (r["HSN"] == "", r["HSN"], r["Rate"] or 0))}
    return tables, issues, mine


def gstr1_blueprint(db):
    bp = Blueprint("gstr1", __name__)

    def period():
        first = (request.args.get("month") or "").strip()
        last = (request.args.get("to") or first).strip()
        if not (MONTH_RE.fullmatch(first) and MONTH_RE.fullmatch(last)) or last < first:
            return None
        if int(last[:4]) * 12 + int(last[5:]) - int(first[:4]) * 12 - int(first[5:]) > 2:
            return None  # one month, or one quarter at most
        return first, last

    @bp.get("/api/gstr1")
    def preview():
        p = period()
        if not p:
            return jsonify(error="Choose a month (or a quarter: month=2026-10&to=2026-12)"), 400
        with closing(db()) as c:
            tables, issues, mine = build(c, *p)
        return jsonify(counts={k: len(v) for k, v in tables.items()}, issues=issues, my_gstin=mine,
                       taxable=round(sum(r["Taxable Value"] for k in ("b2b", "b2cl", "b2cs") for r in tables[k])
                                     - sum(r["Taxable Value"] for k in ("cdnr", "cdnur") for r in tables[k]), 2))

    @bp.get("/api/gstr1/excel")
    def excel():
        p = period()
        if not p:
            return jsonify(error="Choose a month (or a quarter: month=2026-10&to=2026-12)"), 400
        with closing(db()) as c:
            tables, issues, mine = build(c, *p)
        if not any(tables.values()):
            return jsonify(error="No sales bills in this period"), 404
        buf = io.BytesIO()
        with pd.ExcelWriter(buf, engine="openpyxl") as w:
            for name, rows in tables.items():
                pd.DataFrame(rows).to_excel(w, sheet_name=name, index=False)
            pd.DataFrame(issues or [{"Issue": "Nothing to check"}]).to_excel(w, sheet_name="Check", index=False)
        buf.seek(0)
        tag = p[0] if p[0] == p[1] else f"{p[0]}_to_{p[1]}"
        return send_file(buf, as_attachment=True, download_name=f"gstr1_{tag}.xlsx",
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    return bp