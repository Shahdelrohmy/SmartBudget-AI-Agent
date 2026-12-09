"""Text normalisation shared by the classifier, parser and sanitiser."""
from __future__ import annotations

import re
import unicodedata

_DIGITS = {ord(c): str(i) for i, c in enumerate("٠١٢٣٤٥٦٧٨٩")}
_DIGITS.update({ord(c): str(i) for i, c in enumerate("۰۱۲۳۴۵۶۷۸۹")})  # Persian-Indic
_TASHKEEL = re.compile("[ً-ٰٟـ]")  # diacritics + tatweel
_ARABIC = re.compile("[؀-ۿ]")


def to_ascii_digits(text: str) -> str:
    """'١٢٠' -> '120'; Arabic decimal/thousands separators -> '.' / ','."""
    return text.translate(_DIGITS).replace("٫", ".").replace("٬", ",")


def fold(text: str) -> str:
    """Lower-case, ASCII digits, no diacritics, unified Arabic letter shapes.
    Used for MATCHING only; never shown to the user or stored."""
    t = unicodedata.normalize("NFKC", text)
    t = to_ascii_digits(t)
    t = _TASHKEEL.sub("", t)
    t = t.translate(str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي"}))
    return t.lower()


def is_arabic(text: str) -> bool:
    return bool(_ARABIC.search(text))


_NUM = re.compile(r"(?<![\d.,])(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?(?!\d)")


def extract_amounts(text: str) -> list[float]:
    """All numbers in the text as floats (works with Arabic-Indic digits)."""
    out = []
    for m in _NUM.finditer(fold(text)):
        whole = m.group(1).replace(",", "")
        out.append(float(f"{whole}.{m.group(2)}") if m.group(2) else float(whole))
    return out
