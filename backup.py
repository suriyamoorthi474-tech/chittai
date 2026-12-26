"""Automatic daily backup of every database.

Copies go to backups/YYYY-MM-DD/ next to app.py, one folder for the admin (bills.db, users.db) and one folder
per customer (customer_5/bills_5.db), so a customer's folder can be handed over without anyone else's data.
Bill photos go to backups/photos/. The newest 30 days are kept.
To save somewhere safer (Google Drive folder, pendrive), the admin enters a folder at /admin/backup.
A second copy then goes to <that folder>/ChittaiBackup.
"""
import glob
import json
import logging
import os
import re
import shutil
import sqlite3
import threading
import time
from contextlib import closing
from datetime import date, datetime

from flask import flash, redirect, render_template_string, request

KEEP_DAYS = 30
EVERY_SECONDS = 3600  # today's copy is refreshed every hour while the app runs
DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
CUSTOMER_RE = re.compile(r"bills_(\d+)\.db")


def copy_photos(base, root):
    for src in glob.glob(os.path.join(base, "photos", "*", "*")):
        dst = os.path.join(root, os.path.relpath(src, base))
        if os.path.exists(dst) and os.path.getsize(dst) == os.path.getsize(src):
            continue
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        tmp = f"{dst}.{os.getpid()}.tmp"
        shutil.copyfile(src, tmp)
        os.replace(tmp, dst)


_lock = threading.Lock()  # the hourly copy and the "Backup now" button must not run together


def _load(base, name):
    try:
        with open(os.path.join(base, name), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _store(base, name, value):
    with open(os.path.join(base, name), "w", encoding="utf-8") as fh:
        json.dump(value, fh)


def second_folder(base):
    return _load(base, "backup_settings.json").get("folder", "")


def run_backup(base):
    """Back up on this computer, then to the admin's folder. Returns "" or what went wrong."""
    with _lock:
        status, errors = _load(base, "backup_status.json"), []
        folder = second_folder(base)
        targets = [("local", os.environ.get("BACKUP_DIR") or os.path.join(base, "backups"))]
        if folder:
            targets.append(("second", os.path.join(folder, "ChittaiBackup")))
        for key, root in targets:  # one failing does not stop the other
            try:
                if key == "second" and not os.path.isdir(folder):
                    raise OSError(f"folder not found: {folder}")
                _copy_all(base, root)
                status[key] = datetime.now().strftime("%d-%m-%Y %I:%M %p")
            except Exception as e:
                logging.getLogger(__name__).exception("Backup failed")
                errors.append(f"{'This computer' if key == 'local' else 'Second folder'}: {e}")
        status["error"] = "; ".join(errors)
        _store(base, "backup_status.json", status)
        return status["error"]


def backup_problem(base):
    return _load(base, "backup_status.json").get("error", "")


def _copy_all(base, root):
    """Copy bills.db, users.db and every customer file into today's folder."""
    folder = os.path.join(root, date.today().isoformat())
    jobs = [(os.path.join(base, n), "admin") for n in ("bills.db", "users.db")]
    for src in glob.glob(os.path.join(base, "data", "bills_*.db")):
        m = CUSTOMER_RE.fullmatch(os.path.basename(src))  # skips bills_before_restore_*.db
        if m:
            jobs.append((src, f"customer_{m.group(1)}"))
    for src, sub in jobs:
        if not os.path.isfile(src):
            continue
        os.makedirs(os.path.join(folder, sub), exist_ok=True)
        dst = os.path.join(folder, sub, os.path.basename(src))
        tmp = f"{dst}.{os.getpid()}.tmp"
        with closing(sqlite3.connect(src)) as a, closing(sqlite3.connect(tmp)) as b:
            a.backup(b)
        os.replace(tmp, dst)  # a half-written file never replaces a good copy
    copy_photos(base, root)
    days = sorted(d for d in os.listdir(root) if DAY_RE.fullmatch(d)) if os.path.isdir(root) else []
    for old in days[:-KEEP_DAYS]:
        shutil.rmtree(os.path.join(root, old), ignore_errors=True)


def start_auto_backup(base):
    def loop():
        while True:
            try:
                run_backup(base)  # e.g. pendrive removed: noted in the status, tried again next hour
            except Exception:
                logging.getLogger(__name__).exception("Automatic backup failed")
            time.sleep(EVERY_SECONDS)

    threading.Thread(target=loop, daemon=True).start()


PAGE = """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Backup</title>
<style>body{margin:0;background:#f4f5fa;color:#171c33;font:16px/1.5 system-ui,"Segoe UI",sans-serif}
main{max-width:560px;margin:0 auto;padding:24px 14px}.card{background:#fff;padding:18px;margin-bottom:14px}
input{box-sizing:border-box;width:100%;padding:11px;font:inherit;border:1px solid #e3e6f0;margin-bottom:10px}
button{padding:11px 18px;border:0;background:#3d4ed0;color:#fff;font:600 15px system-ui;cursor:pointer}
.msg{padding:10px 12px;border-radius:8px;background:#fee2e2;color:#991b1b;margin-bottom:12px}.msg.ok{background:#dcfce7;color:#166534}
small{color:#626a85}</style>
<main><p><a href="/admin">&larr; Admin dashboard</a></p><h1>Backup</h1>
{% for kind, text in get_flashed_messages(with_categories=true) %}<div class="msg {{ kind }}">{{ text }}</div>{% endfor %}
{% if status.error %}<div class="msg">Last backup had a problem. {{ status.error }}</div>{% endif %}
<div class="card"><p><b>On this computer:</b> {{ status.local or 'not yet' }}<br>
<b>Second folder:</b> {{ (status.second or 'not yet') if folder else 'not set' }}</p>
<form method="post"><input type="hidden" name="do" value="now"><button>Backup now</button></form></div>
<div class="card"><form method="post"><input type="hidden" name="do" value="folder">
<label for="f"><b>Second folder</b> (pendrive or Google Drive folder on the main computer)</label>
<input id="f" name="folder" value="{{ folder }}" placeholder="E:\\  or  G:\\My Drive">
<button>Save</button></form>
<p><small>If this computer is damaged, the copy in the second folder is what saves your data. Leave empty to turn it off.</small></p></div>
</main></html>"""


def register_backup_page(app, base):
    """/admin/backup. Everything under /admin is for the admin only (auth.py)."""

    @app.route("/admin/backup", methods=["GET", "POST"])
    def backup_page():
        if request.method == "POST":
            if request.form.get("do") == "folder":
                folder = request.form.get("folder", "").strip().strip('"')
                if folder and not (os.path.isabs(folder) and os.path.isdir(folder)):
                    flash("That folder was not found on the main computer. Check the path.")
                    return redirect("/admin/backup")
                _store(base, "backup_settings.json", {"folder": folder})
                status = _load(base, "backup_status.json")
                status.pop("second", None)  # the old time belonged to the old folder
                _store(base, "backup_status.json", status)
            if not run_backup(base):
                flash("Backup done", "ok")
            return redirect("/admin/backup")
        return render_template_string(PAGE, status=_load(base, "backup_status.json"), folder=second_folder(base))
