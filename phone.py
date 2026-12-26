"""Use Chittai from a phone on the same WiFi.

The app listens on the network, but other devices are refused until the admin presses "Turn on" at /admin/phone.
"""
import io
import os
import socket

import segno
from flask import redirect, render_template_string, request

LOCAL = ("127.0.0.1", "::1")

PAGE = """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Phone connect</title>
<style>body{margin:0;background:#f4f6fb;color:#0f172a;font:16px/1.5 system-ui,"Segoe UI",sans-serif}
main{max-width:440px;margin:6vh auto;background:#fff;padding:24px;border-radius:14px;text-align:center}
button{padding:12px 20px;border:0;border-radius:9px;background:#4f46e5;color:#fff;font:600 16px system-ui;cursor:pointer}
code{display:block;font-size:20px;background:#f4f6fb;padding:8px;margin:8px 0;user-select:all}ol{text-align:left}</style>
<main><h1>Use on phone</h1>
<p>Phone access is <b>{{ 'ON' if on else 'OFF' }}</b></p>
{% if on %}
  {% if url %}<div>{{ qr|safe }}</div><code>{{ url }}</code>
  <ol><li>Connect the phone to the same WiFi as this computer.</li><li>Open the phone camera and scan the code.</li>
  <li>Log in with your username and password.</li></ol>
  {% else %}<p>This computer is not connected to a network. Connect to WiFi and reload this page.</p>{% endif %}
{% endif %}
<form method="post"><input type="hidden" name="on" value="{{ '0' if on else '1' }}">
<button>{{ 'Turn off' if on else 'Turn on' }}</button></form>
<p><a href="/admin">Back to admin</a></p></main></html>"""


def lan_ip():
    """This computer's address on the WiFi / LAN, or "". No data is sent."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
    except OSError:
        ip = ""
    return "" if ip.startswith("127.") else ip


def init_phone(app, folder):
    """Call before init_auth, so other devices are refused before the login screen. /admin/* is admin only."""
    flag = os.path.join(folder, "phone_access.on")

    @app.before_request
    def block_other_devices():
        if request.remote_addr not in LOCAL and not os.path.exists(flag):
            return "Phone access is off. Ask the admin to turn it on in Chittai.", 403
        return None

    @app.route("/admin/phone", methods=["GET", "POST"])
    def phone_page():
        if request.method == "POST":
            if request.form.get("on") == "1":
                open(flag, "w").close()
            elif os.path.exists(flag):
                os.remove(flag)
            return redirect("/admin/phone")
        ip = lan_ip()
        url = f"http://{ip}:{request.environ.get('SERVER_PORT', 5000)}" if ip else ""
        qr = ""
        if url:
            buf = io.BytesIO()
            segno.make(url).save(buf, kind="svg", scale=6, xmldecl=False)
            qr = buf.getvalue().decode()
        return render_template_string(PAGE, on=os.path.exists(flag), url=url, qr=qr)
