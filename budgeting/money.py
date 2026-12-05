"""Money handling: all amounts are integer cents (1 Rupiah = 100 cents).

This is the only module that converts between text and money, so rounding and
formatting rules live in one place (constitution principle II).
"""

import re

MAX_CENTS = 99_999_999_999_999  # Rp 999,999,999,999.99


class AmountError(ValueError):
    pass


def parse_amount(text, allow_negative=False, allow_zero=False):
    """Parse a user- or statement-supplied amount into integer cents.

    Accepts "150000", "150,000", "150.000", "150,000.50", "1.234,56", "Rp 39.000",
    "-Rp12.328", "+11.000.000,00". A single separator followed by exactly three digits is a
    thousands separator; one or two digits after it are decimals. When both "." and ","
    appear, the one that comes last is the decimal separator.

    Also accepts simple calculations such as "502325-100000" or "(150000+25000)*2": numbers,
    + - * / and parentheses, evaluated exactly and rounded half-up to the cent.
    """
    if text is None or not str(text).strip():
        raise AmountError("Amount is required.")
    s = re.sub(r"(?i)rp\.?", "", str(text).strip().replace("−", "-")).replace(" ", "")
    if not s:
        raise AmountError(f"'{text}' is not a valid amount.")
    if re.search(r"[*/()]", s) or re.search(r"(?<=[0-9.,])[-+]", s):
        cents = _evaluate(s, text)
    else:
        negative = s[0] == "-"
        if s[0] in "+-":
            s = s[1:]
        cents = _number_cents(s, text)
        if negative:
            cents = -cents
    if cents < 0 and not allow_negative:
        raise AmountError("Amount must be greater than zero.")
    if cents == 0 and not allow_zero:
        raise AmountError("Amount must be greater than zero.")
    if abs(cents) > MAX_CENTS:
        raise AmountError("Amount is too large.")
    return cents


def _number_cents(s, original):
    """Cents for an unsigned number written with optional thousands/decimal separators."""
    if not s or not re.fullmatch(r"[0-9.,]+", s) or not re.search(r"[0-9]", s):
        raise AmountError(f"'{original}' is not a valid amount.")
    int_part, frac_part = _split_separators(s, original)
    if not int_part.isdigit() and int_part != "":
        raise AmountError(f"'{original}' is not a valid amount.")
    if len(frac_part) > 2:
        raise AmountError("Amounts can have at most 2 decimal places.")
    return int(int_part or "0") * 100 + int((frac_part + "00")[:2])


def _evaluate(s, original):
    """Evaluate + - * / ( ) over amounts exactly (no eval); returns cents rounded half-up."""
    from fractions import Fraction
    tokens = re.findall(r"[0-9][0-9.,]*|[-+*/()]|.", s)
    pos = 0
    bad = AmountError(f"'{original}' is not a valid calculation. Use numbers with + - * / and parentheses.")

    def peek():
        return tokens[pos] if pos < len(tokens) else None

    def take():
        nonlocal pos
        pos += 1
        return tokens[pos - 1]

    def expr():
        value = term()
        while peek() in ("+", "-"):
            value = value + term() if take() == "+" else value - term()
        return value

    def term():
        value = factor()
        while peek() in ("*", "/"):
            op = take()
            rhs = factor()
            if op == "*":
                value *= rhs
            elif rhs == 0:
                raise AmountError("Can't divide by zero.")
            else:
                value /= rhs
        return value

    def factor():
        tok = peek()
        if tok in ("+", "-"):
            take()
            return factor() if tok == "+" else -factor()
        if tok == "(":
            take()
            value = expr()
            if take() if peek() == ")" else None:
                return value
            raise bad
        if tok and tok[0].isdigit():
            take()
            return Fraction(_number_cents(tok, original), 100)
        raise bad

    value = expr()
    if pos != len(tokens):
        raise bad
    cents = value * 100
    half_up = (abs(cents) + Fraction(1, 2)).__floor__()
    return half_up if cents >= 0 else -half_up


def _split_separators(s, original):
    """Return (integer digits, fraction digits) for a string of digits, '.' and ','."""
    last_dot, last_comma = s.rfind("."), s.rfind(",")
    if last_dot >= 0 and last_comma >= 0:
        dec = "." if last_dot > last_comma else ","
        thousands = "," if dec == "." else "."
        head, _, frac = s.rpartition(dec)
        if dec in head:
            raise AmountError(f"'{original}' is not a valid amount.")
        _check_groups(head, thousands, original)
        return head.replace(thousands, ""), frac
    sep = "." if last_dot >= 0 else ("," if last_comma >= 0 else None)
    if sep is None:
        return s, ""
    parts = s.split(sep)
    if len(parts) > 2 or len(parts[-1]) == 3:
        # thousands separators only, e.g. 1.500.000 or 150,000
        _check_groups(s, sep, original)
        return s.replace(sep, ""), ""
    return parts[0], parts[1]


def _check_groups(s, sep, original):
    parts = s.split(sep)
    if len(parts) == 1:
        return
    if not parts[0] or len(parts[0]) > 3 or any(len(p) != 3 for p in parts[1:]):
        raise AmountError(f"'{original}' is not a valid amount.")


def format_idr(cents, signed=False):
    """Format cents as IDR: Rp 1,500,000 or Rp 1,500,000.50."""
    if cents is None:
        return ""
    neg = cents < 0
    whole, frac = divmod(abs(cents), 100)
    text = f"Rp {whole:,}"
    if frac:
        text += f".{frac:02d}"
    if neg:
        return "-" + text
    if signed and cents > 0:
        return "+" + text
    return text


def to_input(cents):
    """Plain editable form of an amount, e.g. 150000 or 150000.50."""
    whole, frac = divmod(abs(cents), 100)
    text = str(whole) if not frac else f"{whole}.{frac:02d}"
    return ("-" if cents < 0 else "") + text


def percent_used(spent, budget):
    """Whole-number percentage, rounded half up. Display only; thresholds use exact math."""
    if budget <= 0:
        return None
    return (spent * 100 * 2 + budget) // (budget * 2)


def format_short(cents):
    """Compact axis label: Rp 0, Rp 750K, Rp 1.5M, Rp 2B (display only)."""
    rupiah = abs(cents) / 100
    for limit, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if rupiah >= limit:
            value = f"{rupiah / limit:.1f}".rstrip("0").rstrip(".")
            return f"{'-' if cents < 0 else ''}Rp {value}{suffix}"
    return format_idr(cents)
