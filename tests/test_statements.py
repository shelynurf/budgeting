"""Parser tests with synthetic statements (names, accounts and amounts are made up)."""

import io

import pytest

from budgeting import statements as S

BCA_HEADER = """REKENING TAHAPAN XPRESI
KCP CONTOH
BUDI SANTOSO NO. REKENING : 1234567890
JL CONTOH HALAMAN : {page} /2
PERIODE : JUNI 2026
MATA UANG : IDR
CATATAN:
• Apabila nasabah tidak melakukan sanggahan atas Laporan Mutasi
TANGGAL KETERANGAN CBG MUTASI SALDO
"""

BCA_PAGE1 = BCA_HEADER.format(page=1) + """01/06 SALDO AWAL 500,000.00
01/06 TRSF E-BANKING DB 0106/FTFVA/WS95271 100,000.00 DB 400,000.00
11111/PAYLATER
-
-
00155265905
01/06 BIAYA ADM 0998 10,000.00 DB 390,000.00
02/06 TRANSAKSI DEBIT TGL: 01/06 42,500.50 DB
TANGGAL :01/06 QR 848
00000.00Warung Contoh
03/06 TRSF E-BANKING CR 0306/FTSCY/WS95031 15,000.00 362,499.50
15000.00
makan siang
ANDI WIJAYA
Bersambung ke halaman berikut
"""

BCA_PAGE2 = BCA_HEADER.format(page=2) + """20/06 BI-FAST CR BIF TRANSFER DR 1,250,000.00
501
PT CONTOH JAYA
20/06 TARIKAN ATM 20/06 100,000.00 DB 1,512,499.50
SALDO AWAL : 500,000.00
MUTASI CR : 1,265,000.00 2
MUTASI DB : 252,500.50 4
SALDO AKHIR : 1,512,499.50
"""

GOPAY_PAGE = """E-statement Halaman 1 dari 1 Periode transaksi : 1 Juni 2026 - 30 Juni 2026
Budi Santoso
Total Coins didapatkan Total Coins dipakai Total pemasukan Total pengeluaran
+6280000000000
0 0 Rp100.000 Rp79.328
budi@example.com
Tanggal Transaksi ID transaksi Metode pembayaran Jumlah
30/06/2026 Kopi Contoh 02202606301628567AB1 GoPay Saldo -Rp39.000
23:28 XY5kPLID
29/06/2026 Warung Sate Contoh (Ayam & 0120260629042715CD2 GoPay Saldo -Rp28.328
11:55 Kambing), Salatiga MgSGkRID
29/06/2026 GoPay top up 0220260629042605EF3 GoPay Saldo Rp100.000
11:26 ADo7clID
01/06/2026 Toko Online A220260601061649GH4 Jago -Rp12.000
13:16 nMrcUDID
"""


def test_bca_rows_and_types():
    r = S.extract_pdf_pages([BCA_PAGE1, BCA_PAGE2])
    assert r["parser"] == "BCA e-statement"
    assert r["source"] == "BCA 1234567890"
    assert r["warnings"] == []
    rows = r["rows"]
    assert [(x["date"], x["type"], x["amount"]) for x in rows] == [  # opening balance excluded
        ("2026-06-01", "expense", 10_000_000),
        ("2026-06-01", "expense", 1_000_000),
        ("2026-06-02", "expense", 4_250_050),
        ("2026-06-03", "income", 1_500_000),
        ("2026-06-20", "income", 125_000_000),
        ("2026-06-20", "expense", 10_000_000),
    ]
    assert rows[0]["description"] == "TRSF E-BANKING DB - 11111/PAYLATER"
    assert rows[1]["description"] == "BIAYA ADM 0998"
    assert rows[2]["description"] == "TRANSAKSI DEBIT - Warung Contoh"
    assert rows[3]["description"] == "TRSF E-BANKING CR - makan siang ANDI WIJAYA"


def test_bca_continues_across_pages_and_reads_footer():
    rows = S.extract_pdf_pages([BCA_PAGE1, BCA_PAGE2])["rows"]
    assert rows[-2]["description"] == "BI-FAST CR BIF TRANSFER DR - PT CONTOH JAYA"
    assert rows[-2]["type"] == "income" and rows[-2]["amount"] == 125_000_000
    assert rows[-1]["description"] == "TARIKAN ATM 20/06" and rows[-1]["type"] == "expense"


def test_bca_footer_mismatch_warns():
    broken = BCA_PAGE2.replace("MUTASI DB : 252,500.50 4", "MUTASI DB : 999,999.00 4")
    r = S.extract_pdf_pages([BCA_PAGE1, broken])
    assert len(r["warnings"]) == 1 and "debit" in r["warnings"][0]


def test_gopay_rows_refs_and_wrapped_descriptions():
    r = S.extract_pdf_pages([GOPAY_PAGE])
    assert r["parser"] == "GoPay transaction history" and r["source"] == "GoPay"
    assert r["warnings"] == []  # totals Rp100.000 / Rp79.328 match
    rows = r["rows"]
    assert len(rows) == 4
    assert rows[0] == {"date": "2026-06-30", "description": "Kopi Contoh", "type": "expense",
                       "amount": 3_900_000, "ref": "02202606301628567AB1XY5kPLID", "uncertain": []}
    assert rows[1]["description"] == "Warung Sate Contoh (Ayam & Kambing), Salatiga"
    assert rows[1]["amount"] == 2_832_800
    assert rows[2]["type"] == "income" and rows[2]["amount"] == 10_000_000
    assert rows[3]["description"] == "Toko Online (Jago)"


def test_gopay_total_mismatch_warns():
    r = S.extract_pdf_pages([GOPAY_PAGE.replace("Rp79.328", "Rp80.000")])
    assert any("expense" in w for w in r["warnings"])


def test_generic_csv_debit_credit_columns():
    csv_text = (
        "Statement for account 999\n"
        "Tanggal,Keterangan,Debit,Kredit,Saldo\n"
        "05/06/2026,Belanja bulanan,\"250,000.00\",,\"1,000,000.00\"\n"
        "06/06/2026,Gaji,,\"5,000,000.00\",\"6,000,000.00\"\n"
        "not a date,ignored,1,,\n"
    )
    r = S.extract("mutasi.csv", csv_text.encode())
    assert [(x["date"], x["type"], x["amount"], x["description"]) for x in r["rows"]] == [
        ("2026-06-05", "expense", 25_000_000, "Belanja bulanan"),
        ("2026-06-06", "income", 500_000_000, "Gaji"),
    ]


def test_generic_csv_signed_amount_and_suffix():
    csv_text = "Date;Description;Amount\n2026-06-01;Coffee;-25.000\n2026-06-02;Refund;10.000 CR\n2026-06-03;Mystery;7.500\n"
    rows = S.extract("x.csv", csv_text.encode())["rows"]
    assert [(x["type"], x["amount"]) for x in rows] == [("expense", 2_500_000), ("income", 1_000_000), ("expense", 750_000)]
    assert rows[2]["uncertain"] == ["type"]


def test_generic_xlsx():
    import openpyxl
    from datetime import datetime
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Tanggal", "Uraian", "Jumlah", "Jenis"])
    ws.append([datetime(2026, 6, 7), "Parkir", 5000, "DB"])
    ws.append([datetime(2026, 6, 8), "Transfer masuk", 150000.5, "CR"])
    buf = io.BytesIO()
    wb.save(buf)
    rows = S.extract("x.xlsx", buf.getvalue())["rows"]
    assert [(x["date"], x["type"], x["amount"]) for x in rows] == [
        ("2026-06-07", "expense", 500_000), ("2026-06-08", "income", 15_000_050)]


def test_generic_pdf_lines():
    page = "Bank Contoh 2026\n01/06/2026 Pembelian pulsa 50.000 DB 950.000\n02/06 Setoran 100.000 CR 1.050.000\n"
    r = S.extract_pdf_pages([page])
    assert r["parser"].startswith("Generic PDF")
    assert [(x["date"], x["type"], x["amount"]) for x in r["rows"]] == [
        ("2026-06-01", "expense", 5_000_000), ("2026-06-02", "income", 10_000_000)]
    assert r["rows"][1]["uncertain"] == ["date"]  # year guessed from the document


@pytest.mark.parametrize("name", ["mutasi.png", "screenshot.JPG", "scan.heic"])
def test_images_rejected(name):
    with pytest.raises(S.StatementError, match="isn't supported yet"):
        S.extract(name, b"\x89PNG....")


def test_empty_and_unknown_files():
    with pytest.raises(S.StatementError, match="empty"):
        S.extract("a.csv", b"")
    with pytest.raises(S.StatementError, match="columns"):
        S.extract("a.csv", b"foo,bar\n1,2\n")
    with pytest.raises(S.StatementError, match="Unsupported"):
        S.extract("a.docx", b"PK..")


@pytest.mark.parametrize("text,expected,uncertain", [
    ("05/06/2026", "2026-06-05", False),
    ("2026-06-05", "2026-06-05", False),
    ("5-6-26", "2026-06-05", False),
    ("05 Jun 2026", "2026-06-05", False),
    ("5 Agustus 2026", "2026-08-05", False),
    ("05/06/2026 14:05", "2026-06-05", False),
    ("05/06", "2026-06-05", True),
])
def test_parse_date(text, expected, uncertain):
    day, unsure = S.parse_date(text, year_hint=2026)
    assert day.isoformat() == expected and unsure is uncertain


def test_parse_date_invalid():
    assert S.parse_date("31/02/2026") == (None, False)
    assert S.parse_date("hello") == (None, False)


# ---------------------------------------------------------------- blu & Jago (004), synthetic data

BLU_PAGE = """bluAccount | bluSpending
Halaman 1 dari 1 / Page 1 of 1
Nama / Name Periode / Period Total Pemasukan / Total Income Saldo Awal / Initial Balance
Budi Santoso 01 - 12 Okt 2026 20:05 Rp1.250.000,00 Rp10.000,00
bluAccount - 0012 3456 7890
Tanggal & Jam Keterangan / Remarks Nominal Sisa Saldo
01 Oct 2026 Dana Masuk dari bluSaving
1.250.000,00 1.260.000,00
10:57
bluSaving Scheduler
02 Oct 2026 Transfer ke ANDI WIJAYA
- 1.000.000,50 259.999,50
10:59
BANK CONTOH - sewa |
1790000000000001
03 Oct 2026 Pembayaran QRIS
- 249.999,50 10.000,00
08:00
WARUNG CONTOH
Saldo Awal / Initial Balance 10.000,00
Total Pemasukan / Total Income 1.250.000,00
Total Pengeluaran / Total Expense -1.250.000,00
Saldo Akhir / Ending Balance 10.000,00
BCA Digital berizin dan diawasi oleh Otoritas Jasa Keuangan & Bank Indonesia
"""

JAGO_PAGE = """Laporan Keuangan Bulanan September 2026 Halaman 1 dari 1
BUDI SANTOSO / 100000000001
Kantong Utama Saldo Sebelumnya 1.000,00
ID Kantong 100000000001 Total Pemasukan +500.000,00
Total Pengeluaran -120.000,00
Akun Aktif, mulai 31 Dec 2021 Mata Uang Dalam IDR Saldo Akhir 381.000,00
Tanggal & Waktu Sumber/Tujuan Rincian Transaksi Catatan Jumlah Saldo
03 Sep 2026 PT CONTOH Transfer Masuk +500.000,00 501.000,00
17.26 SEJAHTERA ID# 260903-AAAA-BBBBBB
Permata Bank 7027000000
04 Sep 2026 KANTIN CONTOH Pembayaran QRIS -120.000,00 381.000,00
12.07 DANA 9360091500000000001 ID# 260904-CCCC-DDDDDD
Hadiah Saldo Sebelumnya 50.000,00
ID Kantong 100000000002 Total Pemasukan +10,50
Total Pengeluaran -20.000,00
Akun Aktif, mulai 28 Oct 2022 Mata Uang Dalam IDR Saldo Akhir 30.010,50
Tanggal & Waktu Sumber/Tujuan Rincian Transaksi Catatan Jumlah Saldo
25 Sep 2026 Budi Santoso Isi Saldo Dompet Digital -20.000,00 30.000,00
21.38 ShopeePay 080000000000 ID# 260925-EEEE-FFFFFF
28 Sep 2026 Bunga Bunga +10,50 30.010,50
05.08 Hadiah ID# 260928-GGGG-HHHHHH
PT Bank Jago Tbk berizin dan diawasi oleh Otoritas Jasa Keuangan (OJK) dan Bank Indonesia, serta
www.jago.com
"""


def test_blu_rows_types_refs_and_totals():
    r = S.extract_pdf_pages([BLU_PAGE])
    assert r["parser"].startswith("blu") and r["source"] == "blu 001234567890" and r["warnings"] == []
    assert [(x["date"], x["type"], x["amount"], x["ref"]) for x in r["rows"]] == [
        ("2026-10-01", "income", 125_000_000, None),
        ("2026-10-02", "expense", 100_000_050, "1790000000000001"),
        ("2026-10-03", "expense", 24_999_950, None),
    ]
    assert r["rows"][1]["description"] == "Transfer ke ANDI WIJAYA - BANK CONTOH - sewa"
    assert r["rows"][2]["description"] == "Pembayaran QRIS - WARUNG CONTOH"


def test_blu_total_mismatch_warns():
    r = S.extract_pdf_pages([BLU_PAGE.replace("Total Expense -1.250.000,00", "Total Expense -1.300.000,00")])
    assert any("expense" in w for w in r["warnings"])


def test_jago_pockets_ids_signs_and_totals():
    r = S.extract_pdf_pages([JAGO_PAGE])
    assert r["parser"].startswith("Jago") and r["source"] == "Jago 100000000001" and r["warnings"] == []
    assert [(x["type"], x["amount"], x["ref"]) for x in r["rows"]] == [
        ("income", 50_000_000, "260903-AAAA-BBBBBB"),
        ("expense", 12_000_000, "260904-CCCC-DDDDDD"),
        ("expense", 2_000_000, "260925-EEEE-FFFFFF"),
        ("income", 1_050, "260928-GGGG-HHHHHH"),
    ]
    assert r["rows"][0]["description"] == "PT CONTOH Transfer Masuk SEJAHTERA"
    assert r["rows"][1]["description"] == "KANTIN CONTOH Pembayaran QRIS DANA"
    assert r["rows"][2]["description"].startswith("[Hadiah] Budi Santoso Isi Saldo Dompet Digital")


def test_jago_total_mismatch_warns():
    r = S.extract_pdf_pages([JAGO_PAGE.replace("Total Pengeluaran -120.000,00", "Total Pengeluaran -125.000,00")])
    assert any("expense" in w for w in r["warnings"])
