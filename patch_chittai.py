"""Run once in your Chittai folder:  python patch_chittai.py
Applies 1 fix to app.py and 3 fixes to gstr1.py. Safe to run twice (already patched = skipped).
A copy of each file is saved as .bak first."""
import os, shutil

EDITS = {
    "app.py": [(
        '    cols = [k for k in COLS if k not in ("kind", "doc")]  # a bill never changes between purchase and sales\n'
        '    try:',
        '    cols = [k for k in COLS if k not in ("kind", "doc") and k in data]  # only what the screen sent\n'
        '    if not cols:\n'
        '        return jsonify(ok=True)\n'
        '    try:')],
    "gstr1.py": [
        ('def nice(day):\n'
         '    return date.fromisoformat(day).strftime("%d-%b-%Y")',
         'def nice(day):\n'
         '    try:\n'
         '        return date.fromisoformat(day).strftime("%d-%b-%Y")\n'
         '    except ValueError:  # OCR read an impossible date such as 30 Feb\n'
         '        return day'),
        ('        if (not ret) and (no in seen):\n'
         '            issue(b, "Same invoice number appears twice in this period")\n'
         '        seen.add(no)',
         '        if not ret:\n'
         '            if no in seen:\n'
         '                issue(b, "Same invoice number appears twice in this period")\n'
         '            seen.add(no)'),
        ('        lines, estimated = rate_lines(b, items.get(b["id"], []))\n',
         '        lines, estimated = rate_lines(b, items.get(b["id"], []))\n'
         '        if not items.get(b["id"]):\n'
         '            issue(b, "No item lines: this bill is not in the HSN summary")\n'),
    ],
}

for name, edits in EDITS.items():
    if not os.path.exists(name):
        print(f"! {name} not found here"); continue
    raw = open(name, encoding="utf-8", newline="").read()
    crlf = "\r\n" in raw
    s = raw.replace("\r\n", "\n")
    changed = False
    for old, new in edits:
        if new in s:
            print(f"- {name}: already patched"); continue
        if s.count(old) != 1:
            print(f"! {name}: could not find the place for: {old.splitlines()[0].strip()[:60]}"); continue
        s = s.replace(old, new); changed = True
        print(f"+ {name}: patched {old.splitlines()[0].strip()[:50]}")
    if changed:
        shutil.copy(name, name + ".bak")
        open(name, "w", encoding="utf-8", newline="").write(s.replace("\n", "\r\n") if crlf else s)