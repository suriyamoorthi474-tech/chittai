import cv2
import numpy as np
import pytesseract
from PIL import Image

from parser import parse_bill

DEFAULT_LANG = "eng"


def available_langs():
    try:
        return set(pytesseract.get_languages(config=""))
    except Exception:
        return {"eng"}


def pick_lang(requested=None):
    requested = (requested or DEFAULT_LANG).strip()
    langs = available_langs()
    parts = [p for p in requested.split("+") if p in langs]
    return "+".join(parts) or "eng"


def to_gray(pil_img):
    g = cv2.cvtColor(np.array(pil_img.convert("RGB")), cv2.COLOR_RGB2GRAY)
    h, w = g.shape
    if w < 1400:
        s = 1400 / w
        g = cv2.resize(g, None, fx=s, fy=s, interpolation=cv2.INTER_CUBIC)
    return g


def clean_up(g):
    """Black and white version: helps photos with shadows or uneven light."""
    g = cv2.fastNlMeansDenoising(g, None, 10, 7, 21)
    return cv2.adaptiveThreshold(g, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                 cv2.THRESH_BINARY, 31, 15)


def score(text):
    """How many important things could be read from this text."""
    r = parse_bill(text)
    low = text.lower()
    found = sum(bool(r[k]) for k in ("vendor", "gstin", "bill_no", "date", "total"))
    labelled_total = any(k in low for k in ("grand total", "net amount", "total", "மொத்த"))
    return found + labelled_total


def read_text(pil_img, lang=None):
    """Read the plain grey image first; try the cleaned one only if something is missing."""
    lang = pick_lang(lang)
    gray = to_gray(pil_img)

    def ocr(img):
        return pytesseract.image_to_string(Image.fromarray(img), lang=lang, config="--oem 3 --psm 6")

    first = ocr(gray)
    if score(first) == 6:
        return first
    second = ocr(clean_up(gray))
    return max((first, second), key=score)   # a tie keeps the first