"""Chittai licence check (offline).

One key works on one computer only, until the date inside it. Keys are signed with your private key
(license_tool.py, never shipped); this file only holds the public key, so it can check keys but not make them.

* No key / wrong computer / damaged key  -> only the activation screen opens.
* Key expired                            -> view and download still work, no new entries.
"""
import base64
import hashlib
import json
import os
import sys
import uuid
from datetime import date
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from flask import abort, jsonify, redirect, render_template_string, request

PUBLIC_KEY = "wGNLacCpSd8b1WOkcvv4lQtJzeFTPWYiCZBRmo5ZygU="  # filled by:  python license_tool.py init
WARN_DAYS = 7


def _raw_machine_id():
    if sys.platform == "win32":
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0,
                            winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as k:
            return winreg.QueryValueEx(k, "MachineGuid")[0]
    for path in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
        if os.path.exists(path):
            with open(path, encoding="ascii") as fh:
                return fh.read().strip()
    return str(uuid.getnode())


def machine_id():
    h = hashlib.sha256(("chittai|" + _raw_machine_id()).encode()).hexdigest()[:16].upper()
    return "-".join(h[i:i + 4] for i in range(0, 16, 4))


def read_key(key):
    """The signed details of a key, or None if it is not a genuine key."""
    try:
        blob = base64.urlsafe_b64decode("".join(key.split()) + "==")
        payload, sig = blob[:-64], blob[-64:]
        Ed25519PublicKey.from_public_bytes(base64.b64decode(PUBLIC_KEY)).verify(sig, payload)
        return json.loads(payload)
    except (ValueError, InvalidSignature):
        return None


def _state(folder):
    """(latest date seen, issue date of that key). Stops the clock being turned back to stretch a licence."""
    try:
        with open(os.path.join(folder, "license.state"), encoding="ascii") as fh:
            seen, issued = fh.read().split()
        return date.fromisoformat(seen), issued
    except (OSError, ValueError):
        return date.min, ""


def status(folder):
    """dict(state = ok | expired | none, plus name, expires, days_left, message)."""
    try:
        with open(os.path.join(folder, "license.key"), encoding="ascii") as fh:
            info = read_key(fh.read())
    except (OSError, UnicodeDecodeError):
        info = None
    if not PUBLIC_KEY:
        return dict(state="none", message="Licence system is not set up. Run: python license_tool.py init")
    if not info:
        return dict(state="none", message="Enter your licence key to use Chittai.")
    if info["machine"] != machine_id():
        return dict(state="none", message="This licence key belongs to another computer.")
    seen, issued = _state(folder)
    if info["issued"] > issued:  # a newer key starts afresh (repairs a clock that was once set wrong)
        seen, issued = date.min, info["issued"]
        old = None
    else:
        old = seen
    today = max(date.today(), seen, date.fromisoformat(info["issued"]))
    if today != old:
        with open(os.path.join(folder, "license.state"), "w", encoding="ascii") as fh:
            fh.write(f"{today.isoformat()} {issued}")
    expires = info["expires"]
    left = (date.fromisoformat(expires) - today).days if expires else None
    expired = left is not None and left < 0
    message = (f"Licence ended on {expires}. You can view and download your data. Renew to add entries." if expired
               else f"Licensed to {info['name']}, " + (f"valid till {expires}." if expires else "lifetime."))
    return dict(state="expired" if expired else "ok", name=info["name"], expires=expires, days_left=left,
                message=message)


PAGE = """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Chittai licence</title>
<style>body{margin:0;background:#e8f1ee;color:#10261f;font:16px/1.5 "Segoe UI",system-ui,sans-serif}
main{max-width:460px;margin:8vh auto;background:#fff;border-top:6px solid #ffcf3f;padding:24px}
code{display:block;font-size:20px;background:#f3f4f6;padding:10px;text-align:center;user-select:all}
textarea{box-sizing:border-box;width:100%;height:110px;margin-bottom:10px;font:14px monospace}
button{width:100%;padding:12px;border:0;border-radius:6px;background:#0f5c4a;color:#fff;font-weight:700}
.err{color:#c4372b;font-weight:600}</style>
<main><h1>Chittai licence</h1><p>{{ message }}</p>
<p>Your computer ID (send this to the seller):</p><code>{{ machine }}</code>
<p>Need a key? <a href="https://wa.me/916383750156">WhatsApp 63837 50156</a></p>
{% if error %}<p class="err">{{ error }}</p>{% endif %}
<form method="post" action="/license"><p><label for="k">Licence key</label></p>
<textarea id="k" name="key" required></textarea><button>Activate</button></form>
{% if usable %}<p><a href="/">Back to Chittai</a></p>{% endif %}</main></html>"""


def init_license(app, folder):
    """Call before init_auth, so this check runs first."""

    def activation(error=""):
        s = status(folder)
        return render_template_string(PAGE, machine=machine_id(), error=error, message=s["message"],
                                      usable=s["state"] != "none")

    @app.before_request
    def require_license():
        writing = request.method not in ("GET", "HEAD", "OPTIONS")
        if request.path == "/license":
            if not writing:
                return activation()
            origin = request.headers.get("Origin")
            if (origin and urlsplit(origin).netloc != request.host) \
                    or request.headers.get("Sec-Fetch-Site") == "cross-site":
                abort(403)
            key = "".join(request.form.get("key", "").split())
            info = read_key(key)
            if not info:
                return activation("This key is not valid. Copy the full key and try again.")
            if info["machine"] != machine_id():
                return activation("This key was made for a different computer ID.")
            if info["expires"] and info["expires"] < date.today().isoformat():
                return activation("This key has already expired.")
            with open(os.path.join(folder, "license.key"), "w", encoding="ascii") as fh:
                fh.write(key)
            return redirect("/")
        s = status(folder)
        if s["state"] == "none":
            if request.path.startswith("/api/"):
                return jsonify(error=s["message"]), 403
            return redirect("/license")
        if s["state"] == "expired" and writing and request.path not in ("/login", "/logout", "/setup"):
            if request.path.startswith("/api/"):
                return jsonify(error=s["message"]), 403
            return redirect("/license")
        return None

    @app.after_request
    def warn_before_expiry(resp):
        if request.path == "/license" or resp.mimetype != "text/html" or resp.direct_passthrough:
            return resp
        s = status(folder)
        left = s.get("days_left")
        if left is not None and left <= WARN_DAYS:
            text = s["message"] if left < 0 else f"Licence ends in {left} day(s)."
            bar = ('<div style="padding:8px 16px;background:#ffcf3f;color:#10261f;font:14px system-ui">'
                   f'{text} <a href="/license">Enter new key</a></div>')
            html = resp.get_data(as_text=True)
            at = html.find(">", html.find("<body")) + 1 if "<body" in html else 0
            resp.set_data(html[:at] + bar + html[at:])
        return resp
