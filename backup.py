"""Automatic daily backup of every database.

Copies go to backups/YYYY-MM-DD/ next to app.py, one folder for the admin (bills.db, users.db) and one folder
per customer (customer_5/bills_5.db), so a customer's folder can be handed over without anyone else's data.
Bill photos go to backups/photos/. The newest 30 days are kept.
To save somewhere safer (Google Drive folder, pendrive), add this line to .env:
    BACKUP_DIR=D:\\BillBackups
"""
import glob
import logging
import os
import re
import shutil
import sqlite3
import threading
import time
from contextlib import closing
from datetime import date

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


def run_backup(base):
    """Copy bills.db, users.db and every customer file into today's folder."""
    root = os.environ.get("BACKUP_DIR") or os.path.join(base, "backups")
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
                run_backup(base)
            except Exception:  # e.g. pendrive removed; try again next hour
                logging.getLogger(__name__).exception("Automatic backup failed")
            time.sleep(EVERY_SECONDS)

    threading.Thread(target=loop, daemon=True).start()