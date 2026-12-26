"""Expenses without a bill: salary, rent, petrol ... Kept apart from bills, so GST reports and payables do not change."""
import io
import math
import os
from contextlib import closing
from datetime import date, datetime

from flask import Blueprint, Response, g, jsonify, request, send_file
from openpyxl import Workbook

from auth import admin_if_shared, inject_nav
from paths import RES

CATEGORIES = ["Salary", "Rent", "Petrol / Diesel", "Electricity", "Food / Tea", "Transport",
              "Repairs", "Office", "Phone / Internet", "Other"]
MODES = ["Cash", "UPI", "Bank", "Cheque"]


def expenses_blueprint(db):
    bp = Blueprint("expenses", __name__)

    def open_db():
        c = db()
        c.execute("""CREATE TABLE IF NOT EXISTS expenses(id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT NOT NULL,
            category TEXT NOT NULL, amount REAL NOT NULL, mode TEXT, note TEXT, who TEXT, saved_at TEXT)""")
        return c

    def month_rows():
        month = request.args.get("month") or date.today().isoformat()[:7]
        with closing(open_db()) as c:
            return month, [dict(r) for r in c.execute(
                "SELECT * FROM expenses WHERE substr(date,1,7)=? ORDER BY date DESC, id DESC", (month,))]

    @bp.get("/expenses")
    def page():
        with open(os.path.join(RES, "expenses.html"), encoding="utf-8") as fh:
            return Response(inject_nav(fh.read(), g.user), mimetype="text/html")

    @bp.get("/api/expenses")
    def listing():
        _, rows = month_rows()
        by = {}
        for r in rows:
            by[r["category"]] = round(by.get(r["category"], 0) + r["amount"], 2)
        return jsonify(rows=rows, total=round(sum(by.values()), 2), categories=CATEGORIES, modes=MODES,
                       by_category=sorted(by.items(), key=lambda x: -x[1]))

    @bp.post("/api/expenses")
    def add():
        d = request.get_json(silent=True) or {}
        try:
            day = date.fromisoformat(str(d.get("date"))).isoformat()
            amount = round(float(str(d.get("amount")).replace(",", "")), 2)
            if not math.isfinite(amount) or amount <= 0:
                raise ValueError
        except ValueError:
            return jsonify(error="Enter a date and an amount above 0"), 400
        category, mode = d.get("category"), d.get("mode")
        if category not in CATEGORIES or mode not in MODES:
            return jsonify(error="Choose a category and payment mode"), 400
        note = str(d.get("note") or "").strip()[:200]
        with closing(open_db()) as c, c:
            c.execute("INSERT INTO expenses(date,category,amount,mode,note,who,saved_at) VALUES(?,?,?,?,?,?,?)",
                      (day, category, amount, mode, note, g.user["username"],
                       datetime.now().isoformat(timespec="seconds")))
        g.audit = ("Expense added", f"{day} {category} Rs {amount} {note}")
        return jsonify(ok=True)

    @bp.delete("/api/expenses/<int:expense_id>")
    @admin_if_shared
    def delete(expense_id):
        with closing(open_db()) as c, c:
            old = c.execute("SELECT date, category, amount FROM expenses WHERE id=?", (expense_id,)).fetchone()
            c.execute("DELETE FROM expenses WHERE id=?", (expense_id,))
        if old:
            g.audit = ("Expense deleted", f"{old['date']} {old['category']} Rs {old['amount']}")
        return jsonify(ok=True)

    @bp.get("/api/expenses/excel")
    def excel():
        month, rows = month_rows()
        if not rows:
            return jsonify(error="No expenses to download"), 404
        book = Workbook()
        sheet = book.active
        sheet.title = "Expenses"
        sheet.append(["Date", "Category", "Amount", "Mode", "Note", "Entered by"])
        for r in rows:
            sheet.append([r["date"], r["category"], r["amount"], r["mode"], r["note"], r["who"]])
            sheet.cell(sheet.max_row, 5).data_type = "s"  # a note starting with = stays text, never a formula
        sheet.append(["", "Total", round(sum(r["amount"] for r in rows), 2)])
        for letter, width in zip("ABCDEF", (12, 18, 12, 10, 40, 14)):
            sheet.column_dimensions[letter].width = width
        buf = io.BytesIO()
        book.save(buf)
        buf.seek(0)
        return send_file(buf, as_attachment=True, download_name=f"expenses_{month}.xlsx",
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    return bp
