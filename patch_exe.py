"""Run once in your Chittai folder (next to app.py):  python patch_exe.py
Makes app.py, auth.py and payables.py ready for a .exe: screens are read from RES, data is kept in DATA,
and a Tesseract folder shipped with the app is used first.
Needs paths.py in the same folder. A .bak copy of each file is saved first. Safe to run twice."""
import glob, os, shutil

TESS_OLD = '_tess = os.environ.get("TESSERACT_CMD", r"C:\\Program Files\\Tesseract-OCR\\tesseract.exe")'
TESS_NEW = (
    'from paths import RES as _RES  # a Tesseract-OCR folder shipped with the app is used first\n'
    '\n'
    '_bundled = os.path.join(_RES, "Tesseract-OCR", "tesseract.exe")\n'
    'if os.path.exists(_bundled):\n'
    '    os.environ.setdefault("TESSDATA_PREFIX", os.path.join(_RES, "Tesseract-OCR", "tessdata"))\n'
    '_tess = os.environ.get("TESSERACT_CMD") or (\n'
    '    _bundled if os.path.exists(_bundled) else r"C:\\Program Files\\Tesseract-OCR\\tesseract.exe")')

EDITS = {
    "auth.py": [
        ('_load_env(os.path.dirname(os.path.abspath(__file__)))',
         'from paths import DATA, RES\n\n_load_env(DATA)'),
        ('_BASE = os.path.dirname(os.path.abspath(__file__))\n_fails',
         '_BASE = DATA  # databases, secret.key, customer files\n_RES = RES  # html pages that ship with the app\n_fails'),
        ('with open(os.path.join(_BASE, name), encoding="utf-8") as fh:',
         'with open(os.path.join(_RES, name), encoding="utf-8") as fh:'),
        ('os.path.join(_BASE, "home.html")', 'os.path.join(_RES, "home.html")'),
        ('def init_auth(app, base):\n    global _BASE\n    _BASE = base',
         'def init_auth(app, base, res=None):\n    global _BASE, _RES\n    _BASE = base\n    _RES = res or base'),
    ],
    "app.py": [
        (TESS_OLD, TESS_NEW),
        ('BASE = os.path.dirname(os.path.abspath(__file__))',
         'from paths import RES, DATA, FROZEN\n\nBASE = DATA  # bills, photos, backups live here'),
        ('with open(os.path.join(BASE, "index.html"), encoding="utf-8") as fh:',
         'with open(os.path.join(RES, "index.html"), encoding="utf-8") as fh:'),
        ('init_auth(app, BASE)', 'init_auth(app, BASE, RES)'),
        ('ledger_blueprint(db, norm, inject_nav, BASE)', 'ledger_blueprint(db, norm, inject_nav, RES)'),
        ('    host = os.environ.get("HOST", "127.0.0.1")\n    app.run(host=host, port=5000, debug=host == "127.0.0.1")',
         '    host = os.environ.get("HOST", "127.0.0.1")\n'
         '    if FROZEN:  # .exe: open the browser by itself\n'
         '        import threading, webbrowser\n'
         '        threading.Timer(1.5, lambda: webbrowser.open("http://127.0.0.1:5000")).start()\n'
         '    app.run(host=host, port=5000, debug=host == "127.0.0.1" and not FROZEN)'),
    ],
    "payables.py": [
        ('BASE = os.path.dirname(os.path.abspath(__file__))',
         'from paths import RES\n\nBASE = RES  # payables.html ships with the app'),
    ],
}

if not os.path.exists("paths.py"):
    raise SystemExit("paths.py is missing. Put it next to app.py first.")
for name, edits in EDITS.items():
    if not os.path.exists(name):
        print(f"! {name} not found here"); continue
    raw = open(name, encoding="utf-8", newline="").read()
    crlf = "\r\n" in raw
    s = raw.replace("\r\n", "\n")
    changed = False
    for old, new in edits:
        if new in s:
            print(f"- {name}: already done: {old.splitlines()[0].strip()[:50]}"); continue
        if s.count(old) != 1:
            print(f"! {name}: could not find: {old.splitlines()[0].strip()[:60]}"); continue
        s = s.replace(old, new); changed = True
        print(f"+ {name}: changed {old.splitlines()[0].strip()[:50]}")
    if changed:
        shutil.copy(name, name + ".bak")
        open(name, "w", encoding="utf-8", newline="").write(s.replace("\n", "\r\n") if crlf else s)

# any other file that still looks for its own folder?
for f in sorted(glob.glob("*.py")):
    if f in EDITS or f in ("paths.py", "patch_exe.py", "patch_chittai.py"):
        continue
    for n, line in enumerate(open(f, encoding="utf-8", errors="ignore"), 1):
        if "__file__" in line and "dirname" in line:
            print(f"? {f}:{n} uses its own folder, please send this file: {line.strip()[:70]}")