"""Extract transactions from bank / e-wallet statement files, entirely locally.

Supported:
- BCA e-statement PDF ("Laporan Mutasi Rekening")
- GoPay transaction history PDF (e-statement)
- Generic CSV / XLSX with date, description and amount (or debit/credit) columns
- Generic text PDF with one transaction per line (best effort)

Every extracted row is a dict:
    {"date": "YYYY-MM-DD", "description": str, "type": "income"|"expense",
     "amount": cents, "ref": str|None, "uncertain": [field, ...]}
"""

import csv
import io
import re
from datetime import date, datetime

from .money import AmountError, format_idr, parse_amount

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".heic", ".heif", ".tif", ".tiff"}

MONTHS = {
    "jan": 1, "januari": 1, "january": 1,
    "feb": 2, "februari": 2, "february": 2, "peb": 2, "pebruari": 2,
    "mar": 3, "maret": 3, "march": 3,
    "apr": 4, "april": 4,
    "mei": 5, "may": 5,
    "jun": 6, "juni": 6, "june": 6,
    "jul": 7, "juli": 7, "july": 7,
    "agu": 8, "agt": 8, "ags": 8, "aug": 8, "agustus": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "okt": 10, "oct": 10, "oktober": 10, "october": 10,
    "nov": 11, "nop": 11, "november": 11, "nopember": 11,
    "des": 12, "dec": 12, "desember": 12, "december": 12,
}


class StatementError(ValueError):
    pass


def extract(filename, data, today=None):
    """Extract rows from an uploaded file. Returns {"parser", "source", "rows", "warnings"}."""
    name = (filename or "").lower()
    ext = name[name.rfind("."):] if "." in name else ""
    if ext in IMAGE_EXTENSIONS:
        raise StatementError("Image and screenshot extraction isn't supported yet. "
                             "Please upload a CSV, Excel (.xlsx) or PDF statement.")
    if not data:
        raise StatementError("The file is empty.")
    if ext == ".pdf" or data[:5] == b"%PDF-":
        result = extract_pdf_pages(_pdf_pages(data), today=today)
    elif ext == ".xlsx":
        result = extract_table(_xlsx_rows(data), today=today)
    elif ext == ".xls":
        raise StatementError("Old .xls files aren't supported. Please save the file as .xlsx or CSV.")
    elif ext in (".csv", ".txt", ""):
        result = extract_table(_csv_rows(data), today=today)
    else:
        raise StatementError(f"Unsupported file type '{ext}'. Please upload CSV, Excel (.xlsx) or PDF.")
    if not result["rows"]:
        raise StatementError("No transactions were found in this file. "
                             "The layout may not be supported yet.")
    return result


# ---------------------------------------------------------------- file readers

def _pdf_pages(data):
    import pdfplumber
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            pages = [(p.extract_text() or "") for p in pdf.pages]
    except Exception as exc:  # pdfminer raises many types
        raise StatementError(f"This PDF could not be read ({exc.__class__.__name__}).") from exc
    if not any(p.strip() for p in pages):
        raise StatementError("This PDF has no readable text (it may be a scan or image). "
                             "Scanned statements aren't supported yet.")
    return pages


def _xlsx_rows(data):
    import openpyxl
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:
        raise StatementError("This Excel file could not be read.") from exc
    ws = wb.worksheets[0]
    return [list(r) for r in ws.iter_rows(values_only=True)]


def _csv_rows(data):
    for enc in ("utf-8-sig", "cp1252"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    return list(csv.reader(io.StringIO(text), dialect))


# ---------------------------------------------------------------- PDF dispatch

def extract_pdf_pages(pages, today=None):
    squashed = re.sub(r"\s+", "", " ".join(pages)).upper()
    if "TANGGALKETERANGANCBGMUTASISALDO" in squashed:
        return parse_bca(pages)
    if "IDTRANSAKSI" in squashed and "METODEPEMBAYARAN" in squashed:
        return parse_gopay(pages)
    if "BLUACCOUNT" in squashed and "BCADIGITAL" in squashed:
        return parse_blu(pages)
    if "LAPORANKEUANGANBULANAN" in squashed and "JAGO" in squashed:
        return parse_jago(pages)
    return parse_generic_pdf(pages, today=today)


# ---------------------------------------------------------------- BCA

_BCA_AMOUNT = re.compile(r"(?<![\d.,])(\d{1,3}(?:,\d{3})*\.\d{2})(?!\d)")
_BCA_ROW = re.compile(r"^(\d{2})/(\d{2})\s+(.*)$")
_BCA_REF = re.compile(r"\b\d{4}/[A-Z]{5}/[A-Z]{2}\d{5}\b|\bTGL:\s*\d{2}/\d{2}\b")


def parse_bca(pages):
    squashed = re.sub(r"\s+", "", " ".join(pages)).upper()
    m = re.search(r"PERIODE:([A-Z]+)(\d{4})", squashed)
    month = MONTHS.get(m.group(1).lower()) if m else None
    year = int(m.group(2)) if m else None
    acct = re.search(r"NO\.REKENING:(\d+)", squashed)
    warnings = []
    if not year:
        warnings.append("The statement period (year) could not be read; please check the dates.")

    rows, current, footer = [], None, {}
    for page in pages:
        lines = page.splitlines()
        start = next((i + 1 for i, l in enumerate(lines)
                      if re.sub(r"\s+", "", l).upper().startswith("TANGGALKETERANGAN")), None)
        if start is None:
            continue
        for line in lines[start:]:
            line = line.strip()
            if not line:
                continue
            if line.upper().startswith("BERSAMBUNG"):
                break
            f = re.match(r"^(SALDO AWAL|MUTASI CR|MUTASI DB|SALDO AKHIR)\s*:\s*([\d,]+\.\d{2})\s*(\d+)?", line)
            if f:
                footer[f.group(1)] = (parse_amount(f.group(2), allow_zero=True), int(f.group(3) or 0))
                current = None
                continue
            r = _BCA_ROW.match(line)
            amounts = list(_BCA_AMOUNT.finditer(r.group(3))) if r else []
            if r and amounts:
                rest = r.group(3)
                if rest.upper().startswith("SALDO AWAL"):
                    current = None
                    continue
                first = amounts[0]
                is_debit = bool(re.match(r"\s*DB\b", rest[first.end():]))
                d, mth = int(r.group(1)), int(r.group(2))
                y = year or date.today().year
                if month == 1 and mth == 12:  # December row in a January statement
                    y -= 1
                current = {
                    "date": _iso(y, mth, d),
                    "main": _BCA_REF.sub("", rest[:first.start()]).strip(),
                    "extra": [],
                    "type": "expense" if is_debit else "income",
                    "amount": parse_amount(first.group(1)),
                    "ref": None,
                    "uncertain": [] if year else ["date"],
                }
                rows.append(current)
            elif current is not None:
                cleaned = _bca_clean(line)
                if cleaned:
                    current["extra"].append(cleaned)

    for row in rows:
        main = " ".join(row.pop("main").split())
        extra = " ".join(row.pop("extra"))
        row["description"] = f"{main} - {extra}" if extra else main

    _check_totals(rows, footer.get("MUTASI CR"), footer.get("MUTASI DB"), warnings)
    source = f"BCA {acct.group(1)}" if acct else "BCA"
    return {"parser": "BCA e-statement", "source": source, "rows": rows, "warnings": warnings}


def _bca_clean(line):
    if line == "-":
        return ""
    line = re.sub(r"^TANGGAL\s*:\s*\d{2}/\d{2}\s*", "", line)
    if re.fullmatch(r"\d+(\.\d{2})?", line) or re.fullmatch(r"QR \d+", line):
        return ""
    m = re.match(r"^0+\.00(.*)$", line)
    if m:
        return m.group(1).strip()
    return line


def _check_totals(rows, credit, debit, warnings):
    """Compare parsed rows with statement totals: credit/debit = (total_cents, count) or None."""
    for label, expected, ttype in (("credit (income)", credit, "income"), ("debit (expense)", debit, "expense")):
        if not expected:
            continue
        got = [r["amount"] for r in rows if r["type"] == ttype]
        total, count = expected
        if sum(got) != total or (count and len(got) != count):
            warnings.append(
                f"Check needed: the statement lists {count or '?'} {label} rows totalling "
                f"{format_idr(total)}, but {len(got)} rows totalling {format_idr(sum(got))} were read.")


# ---------------------------------------------------------------- GoPay

_GOPAY_ROW = re.compile(
    r"^(\d{2}/\d{2}/\d{4})\s+(.*?)\s+((?=\S*\d{8})\S{12,})\s+(.+?)\s+(-?Rp[\d.,]+)$")
_GOPAY_CONT = re.compile(r"^(\d{2}:\d{2})\s*(.*?)\s*(\S+)$")


def parse_gopay(pages):
    rows, current, warnings = [], None, []
    totals = None
    for page in pages:
        for line in page.splitlines():
            line = line.strip()
            m = _GOPAY_ROW.match(line)
            if m:
                amount = parse_amount(m.group(5), allow_negative=True)
                method = m.group(4).strip()
                current = {
                    "date": datetime.strptime(m.group(1), "%d/%m/%Y").date().isoformat(),
                    "desc": m.group(2).strip(),
                    "method": method,
                    "ref": m.group(3),
                    "type": "expense" if amount < 0 else "income",
                    "amount": abs(amount),
                    "uncertain": [],
                }
                rows.append(current)
                continue
            c = _GOPAY_CONT.match(line)
            if c and current is not None and not current.get("done"):
                current["desc"] = f"{current['desc']} {c.group(2)}".strip()
                current["ref"] += c.group(3)
                current["done"] = True
                continue
            if totals is None and len(re.findall(r"Rp[\d.]+", line)) >= 2 and not m:
                vals = re.findall(r"Rp[\d.]+", line)
                totals = (parse_amount(vals[-2], allow_zero=True), parse_amount(vals[-1], allow_zero=True))

    for row in rows:
        row.pop("done", None)
        method = row.pop("method")
        desc = row.pop("desc")
        row["description"] = desc if method.lower() == "gopay saldo" else f"{desc} ({method})"

    if totals:
        _check_totals(rows, (totals[0], 0), (totals[1], 0), warnings)
    return {"parser": "GoPay transaction history", "source": "GoPay", "rows": rows, "warnings": warnings}


# ---------------------------------------------------------------- blu (BCA Digital)

_ID_AMOUNT = r"\d{1,3}(?:\.\d{3})*,\d{2}"  # Indonesian format: 1.500.000,00
_BLU_DATE = re.compile(r"^(\d{2}) ([A-Za-z]{3,9}) (\d{4})\s*(.*)$")
_BLU_AMOUNT = re.compile(rf"^(-\s*)?({_ID_AMOUNT})\s+(-?{_ID_AMOUNT})$")
_BLU_TIME = re.compile(r"^\d{2}[:.]\d{2}$")


def parse_blu(pages):
    """bluAccount | bluSpending statement: date line, amount line ("- " = expense), time, details."""
    text = "\n".join(pages)
    acct = re.search(r"bluAccount\s*-\s*([\d ]{8,})", text)
    rows, current, warnings = [], None, []
    totals = {}
    for line in text.splitlines():
        line = line.strip()
        t = re.match(rf"^Total (Pemasukan|Pengeluaran) / Total (?:Income|Expense)\s+(-?{_ID_AMOUNT})$", line)
        if t:
            totals[t.group(1)] = abs(parse_amount(t.group(2), allow_negative=True, allow_zero=True))
            current = None
            continue
        if line.startswith("Saldo Awal") or line.startswith("Saldo Akhir") or line.startswith("BCA Digital"):
            current = None
            continue
        m = _BLU_DATE.match(line)
        if m and m.group(2).lower() in MONTHS:
            current = {"date": _iso(int(m.group(3)), MONTHS[m.group(2).lower()], int(m.group(1))),
                       "main": m.group(4).strip(), "extra": [], "type": None, "amount": None,
                       "ref": None, "uncertain": []}
            rows.append(current)
            continue
        if current is None:
            continue
        a = _BLU_AMOUNT.match(line)
        if a and current["amount"] is None:
            current["type"] = "expense" if a.group(1) else "income"
            current["amount"] = parse_amount(a.group(2))
            continue
        if _BLU_TIME.match(line):
            continue
        current["extra"].append(line)

    rows = [r for r in rows if r["amount"]]
    for r in rows:
        extra = " ".join(r.pop("extra"))
        ref = re.search(r"\|\s*(\d{10,})\s*$", extra)
        if ref:
            r["ref"] = ref.group(1)
            extra = extra[:ref.start()]
        extra = re.sub(r"[\s|-]+$", "", extra).strip()
        main = r.pop("main")
        r["description"] = f"{main} - {extra}" if extra else main
    if totals:
        _check_totals(rows, (totals.get("Pemasukan", 0), 0), (totals.get("Pengeluaran", 0), 0), warnings)
    source = f"blu {acct.group(1).replace(' ', '')}" if acct else "blu"
    return {"parser": "blu (BCA Digital) statement", "source": source, "rows": rows, "warnings": warnings}


# ---------------------------------------------------------------- Jago

_JAGO_ROW = re.compile(rf"^(\d{{2}}) ([A-Za-z]{{3,9}}) (\d{{4}}) (.*?)\s*([+-]{_ID_AMOUNT})\s+(-?{_ID_AMOUNT})$")
_JAGO_ID = re.compile(r"ID#\s*([0-9]{6}-[A-Z0-9]{4}-[A-Z0-9]{6})")
_JAGO_POCKET = re.compile(rf"^(.+?) Saldo Sebelumnya\s+-?{_ID_AMOUNT}$")


def parse_jago(pages):
    """Jago monthly statement: one section per pocket (Kantong); every row has a unique ID#."""
    text = "\n".join(pages)
    acct = re.search(r"/\s*(\d{10,})", text)
    rows, current, warnings = [], None, []
    pocket, in_table = None, False
    income_total = expense_total = 0
    seen_totals = False
    lines = [l.strip() for l in text.splitlines()]
    for i, line in enumerate(lines):
        pk = _JAGO_POCKET.match(line)
        if pk:
            pocket, in_table, current = pk.group(1).strip(), False, None
            continue
        tot = re.match(rf"^ID Kantong \S+ Total Pemasukan\s+\+?({_ID_AMOUNT})$", line)
        if tot:
            income_total += parse_amount(tot.group(1), allow_zero=True)
            nxt = re.match(rf"^Total Pengeluaran\s+-?({_ID_AMOUNT})$", lines[i + 1] if i + 1 < len(lines) else "")
            if nxt:
                expense_total += parse_amount(nxt.group(1), allow_zero=True)
            seen_totals = True
            continue
        if line.startswith("Tanggal & Waktu"):
            in_table, current = True, None
            continue
        if line.startswith("PT Bank Jago") or line.startswith("Laporan Keuangan Bulanan") or line.startswith("INFO PENTING"):
            current = None
            continue
        if not in_table:
            continue
        m = _JAGO_ROW.match(line)
        if m and m.group(2).lower() in MONTHS:
            value = parse_amount(m.group(5), allow_negative=True)
            current = {
                "date": _iso(int(m.group(3)), MONTHS[m.group(2).lower()], int(m.group(1))),
                "main": m.group(4).strip(), "cont": None, "pocket": pocket,
                "type": "expense" if value < 0 else "income", "amount": abs(value),
                "ref": None, "uncertain": [],
            }
            rows.append(current)
            continue
        if current is not None and current["ref"] is None:
            idm = _JAGO_ID.search(line)
            if idm:
                current["ref"] = idm.group(1)
                cont = re.sub(r"^\d{2}[.:]\d{2}\s*", "", line[:idm.start()]).strip()
                cont = re.sub(r"\s*\d{10,}$", "", cont).strip()  # trailing account/QR numbers
                current["cont"] = cont
    for r in rows:
        desc = " ".join(x for x in (r.pop("main"), r.pop("cont")) if x)
        pocket_name = r.pop("pocket")
        if pocket_name and pocket_name.lower() != "kantong utama":
            desc = f"[{pocket_name}] {desc}"
        r["description"] = " ".join(desc.split())
        if not r["ref"]:
            r["uncertain"].append("description")
    if seen_totals:
        _check_totals(rows, (income_total, 0), (expense_total, 0), warnings)
    source = f"Jago {acct.group(1)}" if acct else "Jago"
    return {"parser": "Jago monthly statement", "source": source, "rows": rows, "warnings": warnings}


# ---------------------------------------------------------------- generic PDF

_DATE_START = re.compile(
    r"^(\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?|\d{4}-\d{2}-\d{2}|\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4})\s+(.*)$")
_GENERIC_AMOUNT = re.compile(r"(-?(?:Rp\.?\s?)?\d{1,3}(?:[.,]\d{3})+(?:[.,]\d{1,2})?|-?(?:Rp\.?\s?)?\d+[.,]\d{2})"
                             r"(\s*(?:DB|CR|DR|D|K|C)\b)?", re.IGNORECASE)


def parse_generic_pdf(pages, today=None):
    year_hint = _year_hint(" ".join(pages))
    rows = []
    for page in pages:
        for line in page.splitlines():
            m = _DATE_START.match(line.strip())
            if not m:
                continue
            day, date_uncertain = parse_date(m.group(1), year_hint, today=today)
            if not day:
                continue
            rest = m.group(2)
            amounts = list(_GENERIC_AMOUNT.finditer(rest))
            if not amounts:
                continue
            # With a trailing balance column the transaction amount is second to last.
            pick = amounts[-2] if len(amounts) >= 2 else amounts[-1]
            try:
                value = parse_amount(pick.group(1), allow_negative=True)
            except AmountError:
                continue
            suffix = (pick.group(2) or "").strip().upper()
            uncertain = ["date"] if date_uncertain else []
            if value < 0 or suffix in ("DB", "DR", "D"):
                ttype = "expense"
            elif suffix in ("CR", "K", "C"):
                ttype = "income"
            else:
                ttype = "expense"
                uncertain.append("type")
            rows.append({
                "date": day.isoformat(),
                "description": " ".join(rest[:amounts[0].start()].split()) or "(no description)",
                "type": ttype,
                "amount": abs(value),
                "ref": None,
                "uncertain": uncertain,
            })
    return {"parser": "Generic PDF (best effort)", "source": "", "rows": rows,
            "warnings": ["This layout isn't specifically supported; please check every row carefully."]
            if rows else []}


# ---------------------------------------------------------------- generic table

_COLS = {
    "date": ("tanggal", "tgl", "date", "posting date", "transaction date", "waktu"),
    "description": ("keterangan", "deskripsi", "description", "uraian", "transaksi", "remark",
                    "remarks", "details", "detail", "berita", "merchant", "catatan", "note", "narrative"),
    "debit": ("debit", "debet", "keluar", "pengeluaran", "withdrawal", "money out", "uang keluar"),
    "credit": ("kredit", "credit", "masuk", "pemasukan", "deposit", "money in", "uang masuk"),
    "amount": ("jumlah", "nominal", "amount", "mutasi", "total", "nilai"),
    "type": ("tipe", "type", "jenis", "db/cr", "d/k", "dk", "cr/db"),
}
_SKIP_COLS = ("saldo", "balance")


def _match_columns(header):
    cells = [str(c or "").strip().lower() for c in header]
    found = {}
    for key, words in _COLS.items():
        for i, cell in enumerate(cells):
            if not cell or i in found.values() or any(s in cell for s in _SKIP_COLS):
                continue
            if cell in words or any(re.search(rf"\b{re.escape(w)}\b", cell) for w in words if len(w) > 3):
                found[key] = i
                break
    return found


def extract_table(table, today=None):
    header_idx, cols = None, None
    for i, row in enumerate(table[:30]):
        c = _match_columns(row)
        if "date" in c and ("amount" in c or "debit" in c or "credit" in c):
            header_idx, cols = i, c
            break
    if cols is None:
        raise StatementError("Couldn't find the columns in this file. It needs a header row with a date "
                             "column and an amount (or debit/credit) column.")

    year_hint = _year_hint(" ".join(str(c) for r in table[:header_idx] for c in r if c))
    rows = []
    for raw in table[header_idx + 1:]:
        get = lambda k: raw[cols[k]] if k in cols and cols[k] < len(raw) else None
        day, date_uncertain = parse_date(get("date"), year_hint, today=today)
        if not day:
            continue
        uncertain = ["date"] if date_uncertain else []
        ttype, amount = None, None
        try:
            debit = _cell_amount(get("debit")) if "debit" in cols else 0
            credit = _cell_amount(get("credit")) if "credit" in cols else 0
            if debit or credit:
                ttype, amount = ("expense", debit) if debit else ("income", credit)
            elif "amount" in cols:
                text = str(get("amount") or "").strip()
                sfx = re.search(r"\s*(DB|CR|DR|D|K|C)$", text, re.IGNORECASE)
                value = _cell_amount(text[:sfx.start()] if sfx else text, signed=True)
                if not value:
                    continue
                kind = str(get("type") or "").strip().lower() if "type" in cols else ""
                s = (sfx.group(1).upper() if sfx else "")
                if value < 0 or s in ("DB", "DR", "D") or kind in ("db", "d", "dr", "debit", "debet", "keluar", "out", "-"):
                    ttype = "expense"
                elif s in ("CR", "K", "C") or kind in ("cr", "c", "k", "kredit", "credit", "masuk", "in", "+"):
                    ttype = "income"
                else:
                    ttype = "expense"
                    uncertain.append("type")
                amount = abs(value)
        except AmountError:
            continue
        if not amount:
            continue
        desc = " ".join(str(get("description") or "").split()) if "description" in cols else ""
        rows.append({"date": day.isoformat(), "description": desc or "(no description)", "type": ttype,
                     "amount": amount, "ref": None, "uncertain": uncertain})
    return {"parser": "Generic table (CSV/Excel)", "source": "", "rows": rows, "warnings": []}


def _cell_amount(value, signed=False):
    if value is None or value == "":
        return 0
    if isinstance(value, (int, float)):
        # Spreadsheet numbers: round to cents via string to avoid float artefacts.
        cents = parse_amount(f"{abs(value):.2f}", allow_zero=True)
        return -cents if (value < 0 and signed) else cents
    text = str(value).strip()
    if not text or text in ("-", "0", "0.00"):
        return 0
    if text.startswith("(") and text.endswith(")"):
        text = "-" + text[1:-1]
    cents = parse_amount(text, allow_negative=True, allow_zero=True)
    return cents if signed else abs(cents)


# ---------------------------------------------------------------- dates

def parse_date(value, year_hint=None, today=None):
    """Return (date or None, uncertain). Uncertain when the year had to be guessed."""
    if value is None:
        return None, False
    if isinstance(value, datetime):
        return value.date(), False
    if isinstance(value, date):
        return value, False
    text = str(value).strip()
    if not text:
        return None, False
    text = re.split(r"\s+\d{1,2}:\d{2}", text)[0].strip()  # drop a trailing time
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", text)
    if m:
        return _safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3))), False
    m = re.fullmatch(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})", text)
    if m:
        y = int(m.group(3))
        y += 2000 if y < 100 else 0
        return _safe_date(y, int(m.group(2)), int(m.group(1))), False
    m = re.fullmatch(r"(\d{1,2})\s*[-/ ]\s*([A-Za-z]{3,9})\s*[-/ ]\s*(\d{2,4})", text)
    if m and m.group(2).lower() in MONTHS:
        y = int(m.group(3))
        y += 2000 if y < 100 else 0
        return _safe_date(y, MONTHS[m.group(2).lower()], int(m.group(1))), False
    m = re.fullmatch(r"(\d{1,2})[/.-](\d{1,2})", text)
    if m:
        y = year_hint or (today or date.today()).year
        return _safe_date(y, int(m.group(2)), int(m.group(1))), True
    return None, False


def _year_hint(text):
    years = re.findall(r"\b(20\d{2})\b", text or "")
    return int(years[0]) if years else None


def _safe_date(y, m, d):
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _iso(y, m, d):
    day = _safe_date(y, m, d)
    if not day:
        raise StatementError(f"Invalid date {d:02d}/{m:02d}/{y} in the statement.")
    return day.isoformat()
