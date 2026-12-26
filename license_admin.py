"""FOR THE SELLER ONLY: a page to create licence keys and keep the client list. Never give this to clients.

  python license_admin.py      then the browser opens http://127.0.0.1:5050
Needs license_private.pem in this folder. Only this computer can open the page.
"""
import re
import sqlite3
import sys
import threading
import webbrowser
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import quote

from flask import Flask, abort, redirect, render_template_string, request

from license_tool import PRIVATE, make

DB = Path(__file__).resolve().parent / "seller_clients.db"
PORT = 5050
PLANS = [("7", "1 week trial"), ("30", "1 month"), ("365", "1 year"), ("730", "2 years"), ("life", "Lifetime")]
app = Flask(__name__)


def db():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE IF NOT EXISTS clients(machine TEXT PRIMARY KEY, name TEXT, phone TEXT, expires TEXT,
        key TEXT, made TEXT)""")
    return c


@app.before_request
def only_this_computer():
    # this page can make keys, so refuse other host names and requests sent by other websites
    if request.host not in (f"127.0.0.1:{PORT}", f"localhost:{PORT}"):
        abort(403)
    if request.method == "POST":
        origin = request.headers.get("Origin")
        if (origin and origin != f"http://{request.host}") or request.headers.get("Sec-Fetch-Site") == "cross-site":
            abort(403)


PAGE = """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Chittai Seller</title>
<style>*{box-sizing:border-box}body{margin:0;background:#f4f5fa;color:#171c33;font:15px/1.5 system-ui,"Segoe UI",sans-serif}
header{background:#171c33;color:#fff;padding:14px 20px;font:700 20px system-ui}main{max-width:980px;margin:0 auto;padding:16px}
.card{background:#fff;border:1px solid #e3e6f0;border-radius:14px;padding:18px;margin-bottom:16px}h2{margin:0 0 12px;font-size:17px}
.form{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:10px}label{font-size:13px;color:#626a85}
input,select,textarea{width:100%;padding:10px;font:inherit;border:1px solid #e3e6f0;border-radius:8px;margin-top:3px}
button,.btn{display:inline-block;padding:10px 16px;border:0;border-radius:8px;background:#3d4ed0;color:#fff;font:600 14px system-ui;cursor:pointer;text-decoration:none}
.green{background:#1f8f4e}.err{background:#fee2e2;color:#991b1b;padding:10px;border-radius:8px}
.scroll{overflow-x:auto}table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:9px 8px;border-bottom:1px solid #e3e6f0;white-space:nowrap}
th{font-size:12px;color:#626a85}.tag{padding:2px 10px;border-radius:99px;font-size:12px;font-weight:600;background:#dcfce7;color:#166534}
.soon{background:#fef3c7;color:#92400e}.over{background:#fee2e2;color:#991b1b}</style>
<header>Chittai Seller</header><main>
{% if error %}<p class="err">{{ error }}</p>{% endif %}
{% if new %}<div class="card"><h2>Key for {{ new.name }} ({{ new.expires or 'lifetime' }})</h2>
<textarea id="k" rows="4" readonly>{{ new.key }}</textarea>
<p><button type="button" onclick="navigator.clipboard.writeText(document.getElementById('k').value);this.textContent='Copied'">Copy key</button>
{% if new.phone %}<a class="btn green" target="_blank" rel="noopener" href="https://wa.me/{{ new.phone }}?text={{ new.text }}">Send on WhatsApp</a>{% endif %}</p></div>{% endif %}
<form class="card" method="post"><h2>New key / renew</h2><div class="form">
<label>Client / shop name<input name="name" value="{{ edit.name or '' }}" required></label>
<label>WhatsApp number<input name="phone" value="{{ edit.phone or '' }}" inputmode="tel" placeholder="10 digits"></label>
<label>Computer ID<input name="machine" value="{{ edit.machine or '' }}" required placeholder="XXXX-XXXX-XXXX-XXXX"></label>
<label>Plan<select name="plan">{% for v, t in plans %}<option value="{{ v }}" {{ 'selected' if v == '365' }}>{{ t }}</option>{% endfor %}</select></label>
<label>Or end date<input type="date" name="until"></label></div>
<p><button>Create key</button></p></form>
<div class="card"><h2>Clients ({{ rows|length }})</h2><div class="scroll"><table>
<tr><th>Client</th><th>Phone</th><th>Computer ID</th><th>Ends on</th><th>Status</th><th></th></tr>
{% for r in rows %}<tr><td><b>{{ r.name }}</b></td><td>{{ r.phone[2:] if r.phone else '' }}</td><td>{{ r.machine }}</td>
<td>{{ r.expires or 'Lifetime' }}</td><td><span class="tag {{ r.cls }}">{{ r.status }}</span></td>
<td><a href="/?show={{ r.machine }}">Show key</a> &middot; <a href="/?renew={{ r.machine }}">Renew</a></td></tr>{% endfor %}
</table></div></div></main></html>"""


def show(error="", edit=None):
    with closing(db()) as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM clients ORDER BY expires IS NULL, expires")]
    for r in rows:
        left = (date.fromisoformat(r["expires"]) - date.today()).days if r["expires"] else None
        r["status"], r["cls"] = (("Active", "") if left is None or left > 30 else
                                 ("Expired", "over") if left < 0 else (f"{left} days left", "soon"))
    by_id = {r["machine"]: r for r in rows}
    new = by_id.get(request.args.get("show", ""))
    if new:
        new = dict(new, text=quote(f"Chittai licence key for {new['name']}. Copy the full line below, paste it and press "
                                   f"Activate.\n\n{new['key']}"))
    return render_template_string(PAGE, rows=rows, new=new, error=error, plans=PLANS,
                                  edit=edit or by_id.get(request.args.get("renew", "")) or {})


@app.route("/", methods=["GET", "POST"])
def home():
    if request.method == "GET":
        return show()
    f = {k: request.form.get(k, "").strip() for k in ("name", "phone", "machine", "plan", "until")}
    machine = f["machine"].upper()
    digits = re.sub(r"\D", "", f["phone"])
    phone = "91" + digits if len(digits) == 10 else digits
    try:
        if not f["name"]:
            raise ValueError("Enter the client name")
        if f["phone"] and not (len(phone) == 12 and phone.startswith("91")):
            raise ValueError("WhatsApp number must be 10 digits")
        if f["until"]:
            end = date.fromisoformat(f["until"])
            if end < date.today():
                raise ValueError("End date is in the past")
        elif f["plan"] == "life":
            end = None
        elif f["plan"] in dict(PLANS):
            end = date.today() + timedelta(days=int(f["plan"]))
        else:
            raise ValueError("Choose a plan")
        expires = end.isoformat() if end else None
        key = make(machine, f["name"], expires)
    except (ValueError, SystemExit) as e:  # make() stops with SystemExit for a badly typed computer ID
        return show(str(e), edit=dict(f, machine=machine))
    with closing(db()) as c, c:
        c.execute("INSERT OR REPLACE INTO clients VALUES(?,?,?,?,?,?)",
                  (machine, f["name"], phone, expires, key, date.today().isoformat()))
    return redirect(f"/?show={machine}")


if __name__ == "__main__":
    if not PRIVATE.exists():
        sys.exit("license_private.pem not found. Run first:  python license_tool.py init")
    threading.Timer(1.0, lambda: webbrowser.open(f"http://127.0.0.1:{PORT}")).start()
    app.run(host="127.0.0.1", port=PORT)
