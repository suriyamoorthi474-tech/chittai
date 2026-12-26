"""Month-end GSTR-1 (sales) and GSTR-3B (tax to pay) summary, worked out from the saved bills.

Sales returns (credit notes) are stored with a minus sign, so a plain sum already gives the net figure.
"""
import io
import re
from contextlib import closing

import pandas as pd
from flask import Blueprint, jsonify, request, send_file

from parser import GSTIN_RE, find_date

SLABS = [0, 0.25, 3, 5, 12, 18, 28, 40]
HEADS = ("cgst", "sgst", "igst")
SUM_KEYS = ("taxable", "cgst", "sgst", "igst", "gst", "total")


def empty():
    return {"bills": 0, **{k: 0.0 for k in SUM_KEYS}}


def put(agg, vals):
    agg["bills"] += 1
    for k in SUM_KEYS:
        agg[k] += vals[k]


def plus(a, b, sign=1):
    return {k: a[k] + sign * b[k] for k in a}


def rounded(agg):
    return {k: (v if k == "bills" else round(v, 2)) for k, v in agg.items()}


def slab(gst, taxable):
    """Nearest GST rate. None = cannot tell (GST but no taxable value)."""
    if not gst:
        return 0
    if not taxable:
        return None
    rate = gst / taxable * 100
    return min(SLABS, key=lambda s: abs(s - rate))


def build(c, month):
    groups = {k: empty() for k in ("b2b", "b2c", "returns", "purchase", "purchase_returns")}
    rates, invoices, warn = {}, [], {"unsplit": 0, "guessed_date": 0, "no_total": 0}
    for r in c.execute("SELECT * FROM bills ORDER BY id"):
        day = find_date(r["date"] or "")
        guessed = not day
        day = day or (r["saved_at"] or "")[:10]
        if day[:7] != month:
            continue
        if r["total"] is None:
            warn["no_total"] += 1
            continue
        parts = {k: r[k] or 0 for k in HEADS}
        gst = r["gst_total"] if r["gst_total"] is not None else sum(parts.values())
        if abs(sum(parts.values())) < 0.005 and abs(gst) >= 0.005:
            warn["unsplit"] += 1  # only the GST total is known, so CGST / SGST / IGST miss it
        warn["guessed_date"] += guessed
        vals = {**parts, "gst": gst, "total": r["total"], "taxable": r["total"] - gst}
        sales = (r["kind"] or "purchase") == "sales"
        ret = (r["doc"] or "bill") == "return"
        gstin = (r["gstin"] or "").strip().upper()
        if sales:
            kind = "Credit note" if ret else ("B2B" if GSTIN_RE.fullmatch(gstin) else "B2C")
            put(groups["returns" if ret else kind.lower()], vals)
            rate = rates.setdefault(slab(gst, vals["taxable"]), {"bills": 0, "taxable": 0.0, "gst": 0.0})
            rate["bills"] += 1
            rate["taxable"] += vals["taxable"]
            rate["gst"] += gst
            invoices.append({"Date": day, "Bill no": r["bill_no"] or "", "Customer": r["vendor"] or "",
                             "GSTIN": gstin, "Type": kind, "Taxable value": round(vals["taxable"], 2),
                             "CGST": parts["cgst"], "SGST": parts["sgst"], "IGST": parts["igst"],
                             "Invoice value": r["total"]})
        else:
            put(groups["purchase_returns" if ret else "purchase"], vals)
    sales_net = plus(plus(groups["b2b"], groups["b2c"]), groups["returns"])
    purchase_net = plus(groups["purchase"], groups["purchase_returns"])
    payable = {k: sales_net[k] - purchase_net[k] for k in ("cgst", "sgst", "igst", "gst")}
    return {"month": month,
            **{k: rounded(v) for k, v in groups.items()},
            "sales_net": rounded(sales_net), "purchase_net": rounded(purchase_net),
            "payable": {k: round(v, 2) for k, v in payable.items()},
            "rates": [{"rate": k, "bills": v["bills"], "taxable": round(v["taxable"], 2), "gst": round(v["gst"], 2)}
                      for k, v in sorted(rates.items(), key=lambda kv: (kv[0] is None, kv[0]))],
            "invoices": invoices, "warnings": warn}


def gst_report_blueprint(db):
    bp = Blueprint("gstreport", __name__)

    def report():
        month = (request.args.get("month") or "").strip()
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
            return None
        with closing(db()) as c:
            return build(c, month)

    @bp.get("/api/gst-report")
    def gst_report():
        d = report()
        if d is None:
            return jsonify(error="Choose a month"), 400
        return jsonify({k: v for k, v in d.items() if k != "invoices"})

    @bp.get("/api/gst-report/excel")
    def gst_report_excel():
        d = report()
        if d is None:
            return jsonify(error="Choose a month"), 400
        cols = ["", "Bills", "Taxable value", "CGST", "SGST", "IGST", "GST total", "Invoice value"]
        line = lambda name, a: [name, a["bills"], a["taxable"], a["cgst"], a["sgst"], a["igst"], a["gst"], a["total"]]
        g1 = pd.DataFrame([line("B2B sales (with GSTIN)", d["b2b"]), line("B2C sales (no GSTIN)", d["b2c"]),
                           line("Credit notes (sales returns)", d["returns"]), line("Net sales", d["sales_net"])], columns=cols)
        rates = pd.DataFrame([[("Check" if r["rate"] is None else f"{r['rate']}%"), r["bills"], r["taxable"], r["gst"]]
                              for r in d["rates"]], columns=["GST rate (estimated)", "Bills", "Taxable value", "GST"])
        t = lambda name, a: [name, a["cgst"], a["sgst"], a["igst"], a["gst"]]
        g3 = pd.DataFrame([t("Output tax (sales, net of returns)", d["sales_net"]),
                           t("Input tax credit (purchases, net of returns)", d["purchase_net"]),
                           t("Net: tax to pay (minus = credit left over)", d["payable"])],
                          columns=["", "CGST", "SGST", "IGST", "GST total"])
        buf = io.BytesIO()
        with pd.ExcelWriter(buf, engine="openpyxl") as w:
            g1.to_excel(w, sheet_name="GSTR-1 summary", index=False)
            pd.DataFrame(d["invoices"]).to_excel(w, sheet_name="GSTR-1 invoices", index=False)
            rates.to_excel(w, sheet_name="Rate wise", index=False)
            g3.to_excel(w, sheet_name="GSTR-3B", index=False)
        buf.seek(0)
        return send_file(buf, as_attachment=True, download_name=f"gst_report_{d['month']}.xlsx",
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    return bp