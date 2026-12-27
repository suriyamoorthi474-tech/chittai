# Build:  pyinstaller chittai.spec      (result: dist\Chittai\Chittai.exe)
# Before building, put these next to app.py:
#   index.html home.html admin.html customers.html ledger.html payables.html
#   Tesseract-OCR\   (copy of C:\Program Files\Tesseract-OCR with tesseract.exe, the .dll files and
#                     tessdata\eng.traineddata + tessdata\tam.traineddata)
from PyInstaller.utils.hooks import collect_all

datas, binaries, hidden = [], [], []
for pkg in ("pypdfium2", "openpyxl", "pytesseract"):
    d, b, h = collect_all(pkg)
    datas += d; binaries += b; hidden += h

datas += [(f, ".") for f in ("index.html", "home.html", "admin.html", "customers.html", "ledger.html", "payables.html", "expenses.html")]
datas += [("Tesseract-OCR", "Tesseract-OCR")]

a = Analysis(["app.py"], pathex=["."], datas=datas, binaries=binaries, hiddenimports=hidden)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Chittai", console=False, icon="app.ico")
coll = COLLECT(exe, a.binaries, a.datas, name="Chittai")
