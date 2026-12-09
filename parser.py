"""Rule-based bill field extraction from OCR text (no AI API)."""
import re
import unicodedata

GSTIN_RE = re.compile(r"(\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z])")
AMT = r"((?:\d{1,3}(?:,\d{2,3})+|\d+)(?:\.\d{1,2})?)"

# ---------- date patterns ----------
# OCR often reads 0 as O and 1 as I / l / |, so numeric parts accept those too.
_D = r"[0-9OoIl|]"
_SEP = r"\s*[\/\-.]\s*"
NUM_DATE_RE = re.compile(rf"(?<![\dA-Za-z/])({_D}{{1,2}}){_SEP}({_D}{{1,2}}){_SEP}({_D}{{2,4}})(?!\d)")
ISO_DATE_RE = re.compile(r"(?<!\d)(\d{4})\s*[-/.]\s*(\d{1,2})\s*[-/.]\s*(\d{1,2})(?!\d)")
_MON = "jan|feb|mar|apr|may|jun|jul|aug|sept|sep|oct|nov|dec"
MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
DMY_NAME_RE = re.compile(
    rf"(?<![A-Za-z0-9])(\d{{1,2}})\s*(?:st|nd|rd|th)?[\s\-/.,]*({_MON})[a-z]*[\s\-/.,']*(\d{{2,4}})(?!\d)", re.I)
MDY_NAME_RE = re.compile(
    rf"(?<![A-Za-z])({_MON})[a-z]*\.?\s*(\d{{1,2}})(?:st|nd|rd|th)?,?\s*(\d{{4}})(?!\d)", re.I)
# lines that look like totals but are not the bill total
NOT_TOTAL_RE = re.compile(r"sub[\s\-]*total|total\s*(?:no\.?\s*of\s*)?(?:qty|quantity|items?|sav|disc|gst|tax\b|cgst|sgst|igst)"
                          r"|taxable|before\s*tax")
DATE_LABEL_RE = re.compile(r"(\b(?:date|dated|dt)\b|தேதி)", re.I)
_DIGIT_FIX = str.maketrans({"O": "0", "o": "0", "I": "1", "l": "1", "|": "1"})

TOTAL_KEYS = ["grand total", "net amount", "net payable", "amount payable",
              "total amount", "invoice total", "bill amount", "net total",
              "மொத்த தொகை", "மொத்தம்", "total", "amount"]
SKIP_VENDOR = ("invoice", "tax", "bill", "cash", "gstin", "gst", "date", "phone",
               "ph", "mobile", "cell", "address", "estimate", "quotation", "slip",
               "original", "duplicate", "triplicate", "subject to", "credit")
# whole words only, so "Phoenix Printers" is not skipped because of "ph"
SKIP_VENDOR_RE = re.compile(rf"(?:{'|'.join(SKIP_VENDOR)})(?![a-z])", re.I)
# prayer line printed above the shop name
BLESSING_RE = re.compile(r"(?:thunai|துணை)\W*$", re.I)


def to_num(s):
    try:
        return float(s.replace(",", ""))
    except Exception:
        return None


def _iso(d, mo, y):
    """Validate and format. Indian bills are dd/mm/yyyy; swap if month > 12."""
    if y < 100:
        y += 2000
    if mo > 12 and d <= 12:
        d, mo = mo, d
    if 1 <= d <= 31 and 1 <= mo <= 12 and 2000 <= y <= 2100:
        return f"{y:04d}-{mo:02d}-{d:02d}"
    return ""


def _dates_in(line):
    """All valid dates in one line, in the order they appear (as yyyy-mm-dd)."""
    found = []
    for m in ISO_DATE_RE.finditer(line):
        iso = _iso(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        if iso:
            found.append((m.start(), iso))
    for m in NUM_DATE_RE.finditer(line):
        try:
            d, mo, y = (int(g.translate(_DIGIT_FIX)) for g in m.groups())
        except ValueError:
            continue
        iso = _iso(d, mo, y)
        if iso:
            found.append((m.start(), iso))
    for m in DMY_NAME_RE.finditer(line):
        iso = _iso(int(m.group(1)), MONTHS[m.group(2).lower()[:3]], int(m.group(3)))
        if iso:
            found.append((m.start(), iso))
    for m in MDY_NAME_RE.finditer(line):
        iso = _iso(int(m.group(2)), MONTHS[m.group(1).lower()[:3]], int(m.group(3)))
        if iso:
            found.append((m.start(), iso))
    return [iso for _, iso in sorted(found)]


def find_date(text):
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    # 1) a line that says "Date" (date may be on the same line or the next one)
    for i, ln in enumerate(lines):
        if DATE_LABEL_RE.search(ln):
            found = _dates_in(ln) or (_dates_in(lines[i + 1]) if i + 1 < len(lines) else [])
            if found:
                return found[0]
    # 2) first date anywhere in the bill
    for ln in lines:
        found = _dates_in(ln)
        if found:
            return found[0]
    return ""


def find_gstin(text):
    # remove spaces/symbols first so "GSTIN : 29 ABCDE 1234 F1Z5" still matches
    clean = re.sub(r"[^A-Z0-9]", "", text.upper())
    m = GSTIN_RE.search(clean)
    if m:
        return m.group(1)
    # OCR often reads the fixed "Z" (14th character) as 2; correct only after a GSTIN label
    m = re.search(r"GSTIN(?:NO)?(\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z])[Z2]([0-9A-Z])", clean)
    return f"{m.group(1)}Z{m.group(2)}" if m else ""


def find_bill_no(text):
    text = re.sub(r"e[\s\-]*way\s*bill[^\n]*?\d[\d ]{9,}", " ", text, flags=re.I)
    for m in re.finditer(r"(?:invoice|inv|bill|slip|receipt|challan|voucher|பில்|ரசீது)\s*(?:no|number|#|எண்)?\s*[.:\-]*\s*([A-Z0-9][A-Z0-9\/\-]{0,19})",
                         text, re.I):
        if any(c.isdigit() for c in m.group(1)):
            return m.group(1)
    m = re.search(r"\bno\.?\s*[:\-]?\s*([A-Z0-9\/\-]{2,20})", text, re.I)
    return m.group(1) if m and any(c.isdigit() for c in m.group(1)) else ""


def find_amount_after(lines, key):
    best = None
    for i, ln in enumerate(lines):
        low = ln.lower()
        if key not in low:
            continue
        if NOT_TOTAL_RE.search(low):
            continue
        tail = low.split(key, 1)[-1]
        vals = [to_num(n) for n in re.findall(AMT, tail)]
        if not vals and i + 1 < len(lines):
            vals = [to_num(n) for n in re.findall(AMT, lines[i + 1])]
        vals = [v for v in vals if v]
        if vals:
            best = vals[-1]  # last total-like line wins
    return best


TAX_ROW_RE = re.compile(rf"\W*\d{{4,8}}\s+{AMT}\s+{AMT}\s+{AMT}\W*$")


def find_tax_row(text):
    """HSN summary row "HSN taxable tax tax" -> (taxable, each tax), summed over rows."""
    taxable = tax = 0.0
    for ln in text.splitlines():
        m = TAX_ROW_RE.match(ln)
        if not m:
            continue
        base, a, b = (to_num(v) for v in m.groups())
        if base and abs(a - b) <= 0.01 and 0.001 <= a / base <= 0.15:
            taxable, tax = taxable + base, tax + a
    return (round(taxable, 2), round(tax, 2)) if tax else None


def find_total(text):
    # tax summary rows hold tax amounts, never the bill total
    lines = [l.strip() for l in text.splitlines() if l.strip() and not TAX_ROW_RE.match(l.strip())]
    for key in TOTAL_KEYS:
        v = find_amount_after(lines, key)
        if v:
            return v
    row = find_tax_row(text)
    if row:
        return round(row[0] + 2 * row[1], 2)
    # last resort: largest number, ignoring dates, PIN / phone / HSN numbers
    rest = re.sub(r"(?<![\d.,])\d{6,}(?![\d.,])", " ", text)
    rest = re.sub(r"\b(?=[A-Z0-9]*[A-Z])[A-Z0-9]{10,}\b", " ", rest)   # GSTIN / PAN pieces
    for pattern in (ISO_DATE_RE, NUM_DATE_RE, DMY_NAME_RE, MDY_NAME_RE):
        rest = pattern.sub(" ", rest)
    nums = [to_num(n) for n in re.findall(AMT, rest)]
    nums = [n for n in nums if n and n < 1e8]
    return max(nums) if nums else None


def find_gst(text):
    """Return (cgst, sgst, igst) amounts if present."""
    out = {}
    text = re.sub(r"\d+(?:\.\d+)?\s*%", "", text)  # a rate like 9% is not an amount
    for tag in ("cgst", "sgst", "igst"):
        # text after the tag, up to the next tax tag or end of line
        for m in re.finditer(tag + r"((?:(?![csi]gst)[^\n])*)", text, re.I):
            nums = re.findall(AMT, m.group(1))
            if nums:
                out[tag] = to_num(nums[-1])  # amount comes after the rate
                break
    if not out:
        row = find_tax_row(text)
        if row:
            out = {"cgst": row[1], "sgst": row[1]}
    return out


def find_vendor(text):
    for ln in text.splitlines():
        s = ln.strip(" |_-=*#.")
        # logo read as junk, e.g. "C oO Name"; initials like "S K Traders" are kept
        s = re.sub(r"^(?:[A-Za-z]\s+)?[a-z][A-Z]\s+", "", s)
        if len(s) < 3:
            continue
        letters = sum(c.isalpha() or unicodedata.category(c).startswith("M") for c in s)
        if letters < 3 or letters < len(s) * 0.5:
            continue
        if SKIP_VENDOR_RE.match(s) or BLESSING_RE.search(s):
            continue
        return s[:60]
    return ""


def parse_bill(text):
    g = find_gst(text)
    total = find_total(text)
    gst_total = round(sum(g.values()), 2) if g else None
    return {
        "vendor": find_vendor(text),
        "gstin": find_gstin(text),
        "bill_no": find_bill_no(text),
        "date": find_date(text),
        "cgst": g.get("cgst"),
        "sgst": g.get("sgst"),
        "igst": g.get("igst"),
        "gst_total": gst_total,
        "total": total,
    }