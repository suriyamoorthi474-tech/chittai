"""Where things live.

RES  = the app's own files (index.html, admin.html, Tesseract ...). Inside the .exe these are read only.
DATA = customer data (bills.db, users.db, photos, backups, .env). Must survive closing the app.

Running as  python app.py  both are this folder, so nothing changes while you develop.
Running as .exe, DATA is  C:\\Users\\<name>\\AppData\\Roaming\\Chittai
"""
import os
import sys

FROZEN = getattr(sys, "frozen", False)
RES = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
DATA = (os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "Chittai") if FROZEN
        else os.path.dirname(os.path.abspath(__file__)))
os.makedirs(DATA, exist_ok=True)

if FROZEN:  # the .exe has no black window, so write messages and errors to a file the customer can send you
    _log = open(os.path.join(DATA, "chittai.log"), "a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = _log
    if sys.stderr is None:
        sys.stderr = _log