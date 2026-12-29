"""Compare a number worked out from the data with the one that a dashboard shows: 1,234.5 or 1.2M or 63.4% or (80) or 1.234,50 €."""
import math
import re
from decimal import Decimal

SCALES = {"k": 1e3, "tsd": 1e3, "m": 1e6, "mm": 1e6, "mn": 1e6, "mio": 1e6, "million": 1e6, "b": 1e9, "bn": 1e9, "mrd": 1e9, "billion": 1e9,
          "t": 1e12, "tn": 1e12}
SIGN = r"[^\W\d_]{0,3}[$€£¥₹]?"   # EUR, CHF, US$
SHOWN = re.compile(rf"(\()?\s*{SIGN}\s*([+\-−]?)\s*{SIGN}\s*(\d[\d.,'\u00a0\u202f ]*)\s*([^\W\d_]+\.?)?\s*(%|{SIGN})\s*\)?", re.I)
EMPTY = {"", "(blank)", "blank", "null", "none", "nan", "-", "--", "–", "—"}


def split_marks(text):
    """The digits of a shown number, without spaces, and the points and commas among them."""
    # One space means what many do. The pattern tries every way to share out a long run of them.
    found = SHOWN.fullmatch(re.sub(r"\s+", lambda run: " " if set(run[0]) <= set("\u00a0\u202f ") else "\t", str(text).strip()))
    digits = re.sub(r"['\u00a0\u202f ]", "", found[3]).rstrip(".,") if found else ""
    return found, digits, re.findall(r"[.,]", digits)


def decimal_mark(texts):
    """The decimal mark that these numbers use, when some of them leave no doubt: 34.1% and 1,234.50 do, and 1,234 doesn't."""
    sure = set()
    for _, digits, marks in map(split_marks, texts):
        if len(set(marks)) == 2:
            sure.add(marks[-1])
        elif len(marks) > 1:
            sure.add({",": ".", ".": ","}[marks[0]])
        elif marks and (digits.startswith("0") or not re.search(r"\D\d{3}$", digits)):
            sure.add(marks[0])
    return sure.pop() if len(sure) == 1 else None


def is_share(number_format):
    """Whether a number is shown times 100, by its own format: True, False, or None without one that says so."""
    bare = re.sub(r'"[^"]*"|\\.', "", number_format or "")
    return True if "%" in bare else False if "%" in (number_format or "") else None


def unit_of(number_format):
    """The unit that a format leaves no doubt about. A dollar sign is the sign of several currencies."""
    signs = [unit for sign, unit in (("£", "GBP"), ("€", "EUR"), ("₹", "INR")) if sign in (number_format or "")]
    return "fraction" if is_share(number_format) else signs[0] if len(signs) == 1 else None


def readings(text, mark=None, share=None):
    """What a shown number can mean, each with how far the real one can be from it, half of the last digit that is shown, and whether that
    reading is certain. 1.234 can be a thousand and more in Berlin, and a little over one in Boston."""
    return _readings(text, mark, share)


def _readings(text, mark, share, *, whole_percent=False):
    if type(text) is int:
        return [(text, 0.0, True)]
    if isinstance(text, float):
        return [(int(text) if text.is_integer() else text, 0.0, True)] if math.isfinite(text) else []
    found, digits, marks = split_marks(text)
    if not found:
        return []
    mark = mark or decimal_mark([text])
    decimals = [mark]
    if not mark and marks == ["."]:
        decimals = [".", None]
    elif not mark and re.fullmatch(r"\d{1,3},\d{3}", digits) and not re.search("[£$]", str(text)):   # nobody writes three decimals of a dollar
        decimals = [None, ","]
    scale = SCALES.get((found[4] or "").lower().rstrip("."), 1.0)
    result = []
    for index, decimal in enumerate(decimals):
        sure = index == 0
        whole, _, rest = digits.rpartition(decimal) if decimal and decimal in digits else (digits, "", "")
        whole = re.sub(r"[.,]", "", whole) or "0"
        value = int(whole) if scale == 1 and not rest.strip("0") else float(whole + "." + (rest or "0")) * scale
        near = 0.5 * scale / 10 ** len(rest)
        value = -value if found[1] or found[2] in ("-", "−") else value
        if found[5] != "%":
            result.append((value, near, sure))
            continue
        # A share of 63.4% is 0.634 in most data, and 63.4 where the formula multiplies by 100.
        if share is not False:
            result.append((value / 100, near / 100, sure))
        if not share:
            result.append((float(value), near, sure and (share is False or whole_percent)))
    return result


def as_number(value):
    """A query's own result. A warehouse tool can hand it over as text."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def left_out(ours):
    """How much a warehouse can have rounded away when it wrote a long number as text."""
    found = re.fullmatch(r"[-+]?(\d*)\.?(\d*)(?:e([-+]?\d+))?", str(ours).strip(), re.I)
    if not found or not found[3] and len((found[1] + found[2]).lstrip("0")) < 9 or not found[2]:
        return 0.0
    return 0.5 * 10.0 ** (int(found[3] or 0) - len(found[2]))


def within(ours, number, value, room):
    """Two whole numbers are the same only when they are equal, unless the warehouse left digits out, such as 1.20346e+06."""
    if isinstance(value, int) and number.is_integer() and not left_out(ours):
        whole = Decimal(str(ours).strip())
        if whole == whole.to_integral_value():
            return whole == value
    return abs(number - value) <= room


def agrees(ours, seen, mark=None, share=None, slack=1e-9):
    """True or False, or None when the two can't be compared."""
    if str(seen).strip().lower() in EMPTY:
        return ours is None or str(ours).strip().lower() in EMPTY
    number = as_number(ours)
    # Without a format, a match to the unscaled percent is certain only beyond the fraction range.
    can_mean = _readings(seen, mark, share, whole_percent=number is not None and abs(number) > 1)
    if number is not None and not math.isfinite(number):
        return str(seen).strip().lower().replace("−", "-").replace("∞", "infinity") == plainly(number).lower()
    if number is None or not can_mean:
        return False if ours is None and can_mean else None
    same = [sure for value, near, sure in can_mean
            if within(ours, number, value, near * 1.0001 + left_out(ours) + max(abs(number), abs(value)) * slack)]
    return bool(same) and (True if any(same) else None)


def plainly(value, number_format=None):
    """A number as people write it: 113,412 and 37.4%, not 0.37444444444444447."""
    share = is_share(number_format)
    if type(value) is int:
        return f"{value * 100:,}%" if share else f"{value:,}"
    number = as_number(value)
    if number is None:
        return "nothing" if value is None else str(value)
    if not math.isfinite(number):
        return "NaN" if number != number else "Infinity" if number > 0 else "-Infinity"
    number = number * 100 if share else number
    decimals = 1 if share else 2 if abs(number) >= 1 or not number else 3 - math.floor(math.log10(abs(number)))
    text = f"{number:,.{decimals}f}"
    return (text.rstrip("0").rstrip(".") if "." in text else text) + ("%" if share else "")


def side_by_side(ours, seen, number_format=None):
    """Two numbers that differ, written so that the difference shows."""
    typed = isinstance(seen, str) and abs(as_number(seen) or 0) > 1   # 40.4, without its percent sign
    both = plainly(ours, number_format), plainly(seen, None if typed else number_format)
    return both if both[0] != both[1] else (str(ours), str(seen))
