"""Login and admin dashboard for Slip Bill Reader.

* No public sign-up. Only the admin creates customer usernames and passwords.
* Admin login = ADMIN_USERNAME and ADMIN_PASSWORD in the .env file (next to app.py). Change .env, restart
  the app, and the admin login changes. (Without these, open the app on THIS computer for /setup.)
* Forgot a password:  python auth.py reset <username>
* CUSTOMER_DATA=separate (default) gives each customer private bills; "shared" uses one database.
* Pages: home.html (login), admin.html (admin dashboard), customers.html (customer overview).
"""
import base64
import hashlib
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing
from datetime import date, datetime, timedelta
from functools import wraps
from urllib.parse import urlsplit

from backup import backup_problem
from cryptography.fernet import Fernet, InvalidToken
from flask import abort, flash, g, jsonify, redirect, render_template_string, request, session
from markupsafe import escape
from werkzeug.security import check_password_hash, generate_password_hash

def _load_env(base):
    """Read KEY=VALUE lines from .env (no extra package needed). Real environment variables win."""
    path = os.path.join(base, ".env")
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig") as fh:
            for line in fh:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env(os.path.dirname(os.path.abspath(__file__)))

SEPARATE = os.environ.get("CUSTOMER_DATA", "separate").strip().lower() != "shared"
MIN_PASSWORD = 8
# What a user (not the admin) may do. The admin picks one per user.
ROLES = {"full": "Full access", "accountant": "Accountant (no delete)", "entry": "Entry only", "view": "View only"}
MAX_TRIES, LOCK_SECONDS = 5, 300
_BASE = os.path.dirname(os.path.abspath(__file__))
_fails = {}  # (ip, username) -> (count, time of last failure)


def _hash(password):
    return generate_password_hash(password, method="pbkdf2:sha256")


_DUMMY_HASH = _hash(secrets.token_hex(16))  # same login delay for unknown usernames


def _box():
    """Encrypts the passwords the admin sets, with a key from secret.key (which is not part of the backups)."""
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(("show|" + _secret_key(_BASE)).encode()).digest()))


def _seal(password):
    return "enc:" + _box().encrypt(password.encode()).decode()


def _unseal(value):
    """The password the admin set, or "" when it is not known."""
    if not value or not value.startswith("enc:"):
        return ""
    try:
        return _box().decrypt(value[4:].encode()).decode()
    except InvalidToken:
        return ""


def role_allows(access, method, path):
    """May a user with this access make this request? Checked on the server for every request."""
    if access == "full" or path in ("/logout", "/api/account/password"):
        return True
    if access not in ROLES or path in ("/api/backup", "/api/restore"):
        return False
    if method in ("GET", "HEAD", "OPTIONS"):
        return access == "accountant" or path != "/api/tally"  # a Tally export marks the bills as exported
    if access == "accountant":
        return not (method == "DELETE" and re.fullmatch(r"/api/(bills|expenses)/\d+", path)) and path != "/api/my-gstin"
    if access == "entry":  # read a bill, check it, save it with its photo
        return method == "POST" and bool(re.fullmatch(r"/api/(read|read-bulk|check|save|expenses|bills/\d+/photo)", path))
    return False


def _users():
    c = sqlite3.connect(os.path.join(_BASE, "users.db"))
    c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE IF NOT EXISTS accounts(id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL UNIQUE COLLATE NOCASE, name TEXT, password TEXT NOT NULL,
        role TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, version INTEGER NOT NULL DEFAULT 1,
        created_at TEXT, last_login TEXT)""")
    if "visible" not in {r[1] for r in c.execute("PRAGMA table_info(accounts)")}:
        c.execute("ALTER TABLE accounts ADD COLUMN visible TEXT")
    if "access" not in {r[1] for r in c.execute("PRAGMA table_info(accounts)")}:
        c.execute("ALTER TABLE accounts ADD COLUMN access TEXT NOT NULL DEFAULT 'full'")  # existing users keep everything
    c.execute("CREATE TABLE IF NOT EXISTS plans(user_id INTEGER PRIMARY KEY, expires TEXT, bill_limit INTEGER)")
    return c


def _plan_info(user):
    """Plan of a customer: end date and monthly bill limit (both optional), set by the admin."""
    with closing(_users()) as c:
        p = c.execute("SELECT expires, bill_limit FROM plans WHERE user_id=?", (user["id"],)).fetchone()
    expires, limit = (p["expires"], p["bill_limit"]) if p else (None, None)
    left = (date.fromisoformat(expires) - date.today()).days if expires else None
    user.update(expires=expires, bill_limit=limit, days_left=left, expired=left is not None and left < 0)


def _usage(path, month):
    """(bills in all, bills saved this month, time of the last bill) without creating the file."""
    if not os.path.exists(path):
        return 0, 0, ""
    try:
        with closing(sqlite3.connect(path)) as c:
            return c.execute("SELECT COUNT(*), COALESCE(SUM(saved_at LIKE ?),0), COALESCE(MAX(saved_at),'') FROM bills",
                             (month + "%",)).fetchone()
    except sqlite3.Error:
        return 0, 0, ""


def _now():
    return datetime.now().isoformat(sep=" ", timespec="minutes")


def _has_admin():
    with closing(_users()) as c:
        return c.execute("SELECT 1 FROM accounts WHERE role='admin'").fetchone() is not None


def _check_new(username, password):
    if not re.fullmatch(r"[A-Za-z0-9_.-]{3,30}", username):
        return "Username: 3-30 letters, numbers, dot, dash or underscore"
    if len(password) < MIN_PASSWORD:
        return f"Password must be at least {MIN_PASSWORD} characters"
    return None


def _data_file(user_id):
    return os.path.join(_BASE, "data", f"bills_{user_id}.db")


def _set_aside(user_id, label):
    """Move a bills file out of the way (never deleted, never handed to another account)."""
    path = _data_file(user_id)
    if os.path.exists(path):
        folder = os.path.join(_BASE, "data", "old")
        os.makedirs(folder, exist_ok=True)
        os.replace(path, os.path.join(folder, f"{label}_{datetime.now():%Y%m%d_%H%M%S_%f}.db"))


def _create(c, username, name, password, role):
    cur = c.execute("INSERT INTO accounts(username,name,password,role,created_at) VALUES(?,?,?,?,?)",
                    (username, name, _hash(password), role, _now()))
    if role == "customer":
        c.execute("UPDATE accounts SET visible=? WHERE id=?", (_seal(password), cur.lastrowid))
        _set_aside(cur.lastrowid, f"leftover_{cur.lastrowid}")
    return cur.lastrowid


def _sign_in(user):
    session.clear()
    session.permanent = True
    session["uid"], session["ver"] = user["id"], user["version"]


def _bill_stats(path):
    """(number of bills, total amount) without creating or changing the file."""
    if not os.path.exists(path):
        return 0, 0.0
    try:
        with closing(sqlite3.connect(path)) as c:
            n, total = c.execute("SELECT COUNT(*), COALESCE(SUM(total),0) FROM bills").fetchone()
        return n, total
    except sqlite3.Error:
        return 0, 0.0


def _secret_key(base):
    path = os.path.join(base, "secret.key")
    if not os.path.exists(path):
        with open(path, "w", encoding="ascii") as fh:
            fh.write(secrets.token_hex(32))
    with open(path, encoding="ascii") as fh:
        return fh.read().strip()


def _page(name, **context):
    """Render one of the HTML pages that sit next to this file (admin.html, customers.html)."""
    with open(os.path.join(_BASE, name), encoding="utf-8") as fh:
        return render_template_string(fh.read(), **context)


def admin_if_shared(view):
    """With one shared database, only the admin may delete, back up or restore."""
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not SEPARATE and g.user["role"] != "admin":
            return jsonify(error="Only the admin can do this"), 403
        return view(*args, **kwargs)
    return wrapper


def inject_nav(html, user):
    link = '<a href="/expenses" style="color:#fff">Expenses</a>'
    link += ('<a href="/admin/customers" style="color:#fff">Users</a><a href="/admin" style="color:#fff">Admin dashboard</a>'
            if user["role"] == "admin" else "")
    left = user.get("days_left")
    if user["role"] == "customer" and left is not None and left <= 7:
        note = "Plan ended: view only" if left < 0 else f"Plan ends in {left} day(s)"
        link = f'<b style="color:#ffd84d">{note}</b>' + link
    bar = ('<div style="display:flex;gap:16px;justify-content:flex-end;align-items:center;flex-wrap:wrap;'
           'padding:8px 16px;background:#1f2937;color:#fff;font:14px system-ui,sans-serif">'
           f'<span style="margin-right:auto">{escape(user["name"] or user["username"])}'
           f'{" - " + ROLES[user["access"]] if user["role"] == "customer" and user.get("access") in ROLES and user["access"] != "full" else ""}</span>{link}'
           '<form method="post" action="/logout" style="margin:0"><button>Logout</button></form></div>')
    out, found = re.subn(r"<body[^>]*>", lambda m: m.group(0) + bar, html, count=1, flags=re.I)
    return out if found else bar + html


STYLE = """<!doctype html><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
*{box-sizing:border-box}body{margin:0;font:15px system-ui,sans-serif;background:#f3f4f6;color:#111827}
main{max-width:980px;margin:0 auto;padding:20px 16px}.narrow{max-width:380px;padding-top:10vh}
.box{background:#fff;border:1px solid #e5e7eb;border-radius:10px;padding:18px;margin-bottom:16px}
h1{font-size:22px;margin:0 0 14px}h2{font-size:16px;margin:0 0 12px}
input{font:inherit;padding:8px 10px;border:1px solid #d1d5db;border-radius:6px;min-width:0}
button{font:inherit;padding:8px 14px;border:0;border-radius:6px;background:#2563eb;color:#fff;cursor:pointer}
button.grey{background:#4b5563}button.red{background:#b91c1c}
.stack input,.stack button{display:block;width:100%;margin-bottom:10px}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}form{margin:0}
.msg{padding:10px 12px;border-radius:6px;margin-bottom:12px;background:#fee2e2}
.ok{background:#dcfce7}a{color:#2563eb}small{color:#6b7280}
</style>"""

MESSAGES = """{% for kind, text in get_flashed_messages(with_categories=true) %}
<div class="msg {{ kind }}">{{ text }}</div>{% endfor %}"""

LOGIN = STYLE + """<title>{{ title }}</title><main class="narrow"><div class="box">
<h1>{{ title }}</h1>""" + MESSAGES + """
<form method="post" class="stack">
<input name="username" placeholder="Username" autocomplete="username" required autofocus>
<input name="password" type="password" placeholder="Password" required
 autocomplete="{{ 'new-password' if setup else 'current-password' }}">
<button>{{ 'Create admin' if setup else 'Login' }}</button></form>
<small>{{ 'This is the first run. Create the admin account.' if setup
 else 'No account? Ask the admin for a username and password.' }}</small>
</div></main>"""


def _sync_admin():
    """The admin login comes from .env (ADMIN_USERNAME / ADMIN_PASSWORD) every time the app starts.
    Missing admin -> created. Different username or password -> updated. Blocked -> unblocked."""
    user = os.environ.get("ADMIN_USERNAME", "").strip()
    password = os.environ.get("ADMIN_PASSWORD", "")
    if not user:
        return
    error = _check_new(user, password)
    if error:
        raise SystemExit(f".env: {error}")
    with closing(_users()) as c, c:
        c.execute("BEGIN IMMEDIATE")
        a = c.execute("SELECT * FROM accounts WHERE role='admin' ORDER BY id LIMIT 1").fetchone()
        if not a:
            _create(c, user, "Admin", password, "admin")
            print(f"Admin '{user}' created from .env")
            return
        if c.execute("SELECT 1 FROM accounts WHERE username=? AND id<>?", (user, a["id"])).fetchone():
            raise SystemExit(f".env: username '{user}' is already used by another account")
        if a["username"] != user or not a["active"] or not check_password_hash(a["password"], password):
            c.execute("UPDATE accounts SET username=?, password=?, active=1, version=version+1 WHERE id=?",
                      (user, _hash(password), a["id"]))
            print(f"Admin login updated from .env: '{user}'")


def init_auth(app, base):
    global _BASE
    _BASE = base
    app.secret_key = _secret_key(base)
    _sync_admin()
    with closing(_users()) as c, c:
        c.execute("UPDATE accounts SET visible=NULL WHERE visible NOT LIKE 'enc:%'")  # remove old plain text copies
    app.config.update(SESSION_COOKIE_NAME="billreader_session", SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE="Lax", PERMANENT_SESSION_LIFETIME=timedelta(hours=12))

    @app.before_request
    def require_login():
        # block requests sent by other websites
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("Origin")
            if (origin and urlsplit(origin).netloc != request.host) \
                    or request.headers.get("Sec-Fetch-Site") == "cross-site":
                abort(403, f"Blocked for safety: the page address ({origin}) does not match the server "
                           f"address ({request.host}). Open the app directly and try again.")
        g.user = None
        if session.get("uid"):
            with closing(_users()) as c:
                u = c.execute("SELECT * FROM accounts WHERE id=?", (session["uid"],)).fetchone()
            if u and u["active"] and u["version"] == session.get("ver"):
                g.user = dict(u)
                if u["role"] == "customer":
                    _plan_info(g.user)
            else:
                session.clear()  # blocked, deleted or password changed
        if request.path in ("/login", "/setup"):
            return None
        if not g.user:
            if request.path.startswith("/api/"):
                return jsonify(error="Please log in again"), 401
            return redirect("/login")
        if (request.path == "/admin" or request.path.startswith("/admin/")) and g.user["role"] != "admin":
            return (f"<p>You are logged in as <b>{escape(g.user['username'])}</b> (user). "
                    "Only the admin can open this page.</p>"
                    '<form method="post" action="/logout"><button>Logout and login as admin</button></form>'), 403
        if (g.user["role"] == "customer" and g.user.get("expired") and request.method not in ("GET", "HEAD", "OPTIONS")
                and request.path not in ("/logout", "/api/account/password")):
            return jsonify(error=f"Your plan ended on {g.user['expires']}. You can still view and download your data. "
                                 "Ask the admin to renew."), 403
        if g.user["role"] == "customer" and not role_allows(g.user["access"], request.method, request.path):
            message = f"Your login is '{ROLES.get(g.user['access'], 'limited')}'. Ask the admin for this."
            return (jsonify(error=message), 403) if request.path.startswith("/api/") else (message, 403)
        return None

    @app.route("/setup", methods=["GET", "POST"])
    def setup():
        if _has_admin():
            return redirect("/login")
        if request.remote_addr not in ("127.0.0.1", "::1") or request.headers.get("X-Forwarded-For"):
            return "Create the admin account on the computer that runs the app.", 403
        if request.method == "POST":
            name = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            error = _check_new(name, password)
            if error:
                flash(error)
                return redirect("/setup")
            with closing(_users()) as c, c:
                c.execute("BEGIN IMMEDIATE")
                if not c.execute("SELECT 1 FROM accounts WHERE role='admin'").fetchone():
                    _create(c, name, "Admin", password, "admin")
            flash("Admin account created. Please log in.", "ok")
            return redirect("/login")
        return render_template_string(LOGIN, title="Create admin", setup=True)

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if not _has_admin():
            return redirect("/setup")
        if request.method == "POST":
            name = request.form.get("username", "").strip()
            key = (request.remote_addr, name.lower())
            count, last = _fails.get(key, (0, 0))
            if time.time() - last > LOCK_SECONDS:
                count = 0
            if count >= MAX_TRIES:
                flash("Too many wrong tries. Wait 5 minutes.")
                return redirect("/login")
            with closing(_users()) as c, c:
                u = c.execute("SELECT * FROM accounts WHERE username=?", (name,)).fetchone()
                ok = check_password_hash(u["password"] if u else _DUMMY_HASH, request.form.get("password", ""))
                if u and ok and u["active"]:
                    c.execute("UPDATE accounts SET last_login=? WHERE id=?", (_now(), u["id"]))
                    _fails.pop(key, None)
                    _sign_in(u)
                    return redirect("/admin" if u["role"] == "admin" else "/")
            _fails[key] = (count + 1, time.time())
            flash("Wrong username or password, or the account is blocked.")
            return redirect("/login")
        if g.user:
            return redirect("/")
        with open(os.path.join(_BASE, "home.html"), encoding="utf-8") as fh:  # home page with the login form
            return render_template_string(fh.read())

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect("/login")

    @app.get("/admin/customers")
    def admin_customers():
        with closing(_users()) as c:
            rows = [dict(r) for r in c.execute("SELECT * FROM accounts WHERE role='customer' ORDER BY username")]
        month = datetime.now().strftime("%Y-%m")
        for r in rows:
            r["bills"], r["month"], r["last"] = _usage(_data_file(r["id"]), month) if SEPARATE else (0, 0, "")
            _plan_info(r)
            r["status"] = ("Blocked" if not r["active"] else "Plan ended" if r["expired"]
                           else f"Ends in {r['days_left']} days" if r["days_left"] is not None else "Active")
        html = _page("customers.html", rows=rows, separate=SEPARATE, month_total=sum(r["month"] for r in rows),
                     off=sum(r["status"] in ("Blocked", "Plan ended") for r in rows))
        return html, {"Cache-Control": "no-store"}

    @app.post("/admin/<int:user_id>/plan")
    def admin_plan(user_id):
        ends, limit = request.form.get("expires", "").strip(), request.form.get("bill_limit", "").strip()
        try:
            if ends:
                date.fromisoformat(ends)
            limit = int(limit) if limit else None
            if limit is not None and limit < 1:
                raise ValueError
        except ValueError:
            flash("Plan end date or bill limit is not valid")
            return redirect("/admin/customers")
        with closing(_users()) as c, c:
            u = customer(c, user_id)
            c.execute("INSERT OR REPLACE INTO plans(user_id, expires, bill_limit) VALUES(?,?,?)", (user_id, ends or None, limit))
        flash(f"Plan saved for {u['username']}", "ok")
        return redirect("/admin/customers")

    @app.post("/api/account/password")
    def change_password():
        """The logged-in person changes their own password."""
        data = request.get_json(silent=True) or {}
        current, new = str(data.get("current") or ""), str(data.get("new") or "")
        if g.user["role"] == "admin" and os.environ.get("ADMIN_USERNAME", "").strip():
            # .env would put the old password back at the next restart
            return jsonify(error="Admin password is set in the .env file. Change ADMIN_PASSWORD there and restart"), 400
        key = (request.remote_addr, g.user["username"].lower())
        count, last = _fails.get(key, (0, 0))
        if time.time() - last > LOCK_SECONDS:
            count = 0
        if count >= MAX_TRIES:
            return jsonify(error="Too many wrong tries. Wait 5 minutes"), 429
        if not check_password_hash(g.user["password"], current):
            _fails[key] = (count + 1, time.time())
            return jsonify(error="Current password is wrong"), 400
        if len(new) < MIN_PASSWORD:
            return jsonify(error=f"Password must be at least {MIN_PASSWORD} characters"), 400
        with closing(_users()) as c, c:
            # visible=NULL: a password the person chose is not shown to the admin
            c.execute("UPDATE accounts SET password=?, visible=NULL, version=version+1 WHERE id=?",
                      (_hash(new), g.user["id"]))
        session["ver"] = g.user["version"] + 1  # stay logged in here, log out other devices
        _fails.pop(key, None)
        return jsonify(ok=True)

    @app.get("/admin")
    def admin_home():
        with closing(_users()) as c:
            customers = [dict(r) for r in c.execute(
                "SELECT * FROM accounts WHERE role='customer' ORDER BY username")]
        for u in customers:
            u["shown"] = _unseal(u["visible"])
        if SEPARATE:
            for u in customers:
                u["bills"], u["amount"] = _bill_stats(_data_file(u["id"]))
            bills = sum(u["bills"] for u in customers)
            amount = sum(u["amount"] for u in customers)
        else:
            bills, amount = _bill_stats(os.path.join(_BASE, "bills.db"))
        html = _page("admin.html", backup_error=backup_problem(_BASE), roles=ROLES, customers=customers, bills=bills, amount=amount, separate=SEPARATE)
        return html, {"Cache-Control": "no-store"}

    @app.post("/admin/create")
    def admin_create():
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        error = _check_new(username, password)
        if not error:
            try:
                with closing(_users()) as c, c:
                    uid = _create(c, username, request.form.get("name", "").strip()[:60], password, "customer")
                    access = request.form.get("access")
                    c.execute("UPDATE accounts SET access=? WHERE id=?", (access if access in ROLES else "entry", uid))
            except sqlite3.IntegrityError:
                error = "That username is already used"
        flash(error or f"Login created for {username}. Give them the username and password.",
              "error" if error else "ok")
        return redirect("/admin")

    def customer(c, user_id):
        u = c.execute("SELECT * FROM accounts WHERE id=? AND role='customer'", (user_id,)).fetchone()
        if not u:
            abort(404)
        return u

    @app.post("/admin/<int:user_id>/password")
    def admin_password(user_id):
        password = request.form.get("password", "")
        with closing(_users()) as c, c:
            u = customer(c, user_id)
            if len(password) < MIN_PASSWORD:
                flash(f"Password must be at least {MIN_PASSWORD} characters")
            else:
                c.execute("UPDATE accounts SET password=?, visible=?, version=version+1 WHERE id=?",
                          (_hash(password), _seal(password), user_id))
                for key in [k for k in _fails if k[1] == u["username"].lower()]:
                    del _fails[key]
                flash(f"New password set for {u['username']}", "ok")
        return redirect("/admin")

    @app.post("/admin/<int:user_id>/access")
    def admin_access(user_id):
        access = request.form.get("access")
        if access not in ROLES:
            abort(400)
        with closing(_users()) as c, c:
            u = customer(c, user_id)
            c.execute("UPDATE accounts SET access=? WHERE id=?", (access, user_id))
        flash(f"{u['username']} is now: {ROLES[access]}", "ok")
        return redirect("/admin")

    @app.post("/admin/<int:user_id>/toggle")
    def admin_toggle(user_id):
        with closing(_users()) as c, c:
            u = customer(c, user_id)
            c.execute("UPDATE accounts SET active=?, version=version+1 WHERE id=?", (0 if u["active"] else 1, user_id))
        flash(f"{u['username']} {'blocked' if u['active'] else 'unblocked'}", "ok")
        return redirect("/admin")

    @app.post("/admin/<int:user_id>/delete")
    def admin_delete(user_id):
        with closing(_users()) as c, c:
            u = customer(c, user_id)
            c.execute("DELETE FROM accounts WHERE id=?", (user_id,))
        _set_aside(user_id, f"deleted_{user_id}_{u['username']}")
        flash(f"Login {u['username']} deleted. Their bills file is kept in data/old.", "ok")
        return redirect("/admin")

    @app.post("/admin/my-password")
    def admin_my_password():
        password = request.form.get("password", "")
        if not check_password_hash(g.user["password"], request.form.get("current", "")):
            flash("Current password is wrong")
        elif len(password) < MIN_PASSWORD:
            flash(f"Password must be at least {MIN_PASSWORD} characters")
        else:
            with closing(_users()) as c, c:
                c.execute("UPDATE accounts SET password=?, version=version+1 WHERE id=?",
                          (_hash(password), g.user["id"]))
            session["ver"] = g.user["version"] + 1  # keep this browser logged in
            flash("Your password is changed", "ok")
        return redirect("/admin")


if __name__ == "__main__":
    import sys
    from getpass import getpass

    if len(sys.argv) != 3 or sys.argv[1] != "reset":
        sys.exit("Usage: python auth.py reset <username>")
    new = getpass("New password: ")
    if len(new) < MIN_PASSWORD:
        sys.exit(f"Password must be at least {MIN_PASSWORD} characters")
    with closing(_users()) as con, con:
        done = con.execute("UPDATE accounts SET password=?, visible=NULL, active=1, version=version+1 WHERE username=?",
                           (_hash(new), sys.argv[2])).rowcount
    print("Password changed" if done else "No such username")