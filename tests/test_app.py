"""End-to-end flows through the Flask test client, against a temporary database."""

import json
import re

import pytest

from budgeting import db
from budgeting.app import create_app

CSV = (
    "Tanggal,Keterangan,Debit,Kredit\n"
    "01/06/2026,Kantin Contoh,\"100,000.00\",\n"
    "02/06/2026,Bensin,\"50,000.00\",\n"
    "02/06/2026,Bensin,\"50,000.00\",\n"
    "03/06/2026,Gaji,,\"5,000,000.00\"\n"
)


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "test.db")
    app.config["TESTING"] = True
    c = app.test_client()
    with c.session_transaction() as s:
        s["csrf"] = c.csrf = "test-token"
    c.db = lambda: db.connect(tmp_path / "test.db")
    return c


@pytest.fixture
def fixed_today(monkeypatch):
    """Pin the app's today() (feature 013: the current period decides where card items are pending)."""
    from datetime import date
    import budgeting.app as app_module

    def pin(iso):
        monkeypatch.setattr(app_module, "today", lambda: date.fromisoformat(iso))
    return pin


def post(c, url, data=None, **kw):
    data = dict(data or {}, csrf_token=c.csrf)
    return c.post(url, data=data, **kw)


def cat_id(c, name, ttype="expense"):
    with c.db() as conn:
        return conn.execute("SELECT id FROM categories WHERE name = ? AND type = ?", (name, ttype)).fetchone()[0]


def tx_rows(c):
    with c.db() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM transactions ORDER BY date, id")]


def test_post_without_csrf_is_rejected(client):
    assert client.post("/transactions", data={"amount": "1"}).status_code == 400


def test_default_categories_seeded(client):
    with client.db() as conn:
        names = {r[0] for r in conn.execute("SELECT name FROM categories")}
    assert {"Food", "Transport", "Bills", "Entertainment", "Salary", "Other Income"} <= names


def test_manual_transaction_crud(client):
    food = cat_id(client, "Food")
    r = post(client, "/transactions", {"type": "expense", "date": "2026-06-05", "amount": "25,000",
                                        "category_id": food, "note": "Lunch"}, follow_redirects=True)
    assert b"Added expense of Rp 25,000" in r.data
    [tx] = tx_rows(client)
    assert (tx["amount"], tx["note"], tx["statement_row_id"]) == (2_500_000, "Lunch", None)

    post(client, f"/transactions/{tx['id']}/edit", {"type": "expense", "date": "2026-06-05",
                                                     "amount": "27500.50", "category_id": food, "note": "Lunch"})
    assert tx_rows(client)[0]["amount"] == 2_750_050

    post(client, f"/transactions/{tx['id']}/delete")
    assert tx_rows(client) == []


@pytest.mark.parametrize("amount", ["", "0", "-5", "abc", "1,000.555"])
def test_invalid_amounts_not_saved(client, amount):
    r = post(client, "/transactions", {"type": "expense", "date": "2026-06-05", "amount": amount,
                                        "category_id": cat_id(client, "Food")}, follow_redirects=True)
    assert tx_rows(client) == []
    assert b"flash-error" in r.data


def test_category_type_must_match(client):
    post(client, "/transactions", {"type": "income", "date": "2026-06-05", "amount": "1000",
                                    "category_id": cat_id(client, "Food")})
    assert tx_rows(client) == []


def test_periods_budgets_and_alerts(client):
    r = post(client, "/periods", {"start_date": "2026-05-25"}, follow_redirects=True)
    assert b"Period created" in r.data
    post(client, "/periods", {"start_date": "2026-06-25"})
    r = post(client, "/periods", {"start_date": "2026-06-25"}, follow_redirects=True)
    assert b"already starts" in r.data
    with client.db() as conn:
        p1, p2 = [row["id"] for row in db.periods(conn)]

    transport = cat_id(client, "Transport")
    post(client, "/budgets", {"period_id": p1, f"budget_{transport}": "1,000,000"})
    add = lambda amt, day="2026-06-10": post(client, "/transactions", {
        "type": "expense", "date": day, "amount": amt, "category_id": transport}, follow_redirects=True)

    assert b"Heads up" not in add("700000").data
    r = add("100000")
    assert b"reached 80% of its budget" in r.data
    assert b"reached 80%" not in add("50000").data          # no repeat pop-up at 85%
    r = add("150000")                                        # exactly 100%: fully used, not exceeded (018)
    assert b"has used all of its" in r.data and b"Budget exceeded" not in r.data
    assert b"Budget exceeded" in add("1000").data
    assert b"Budget exceeded" not in add("1").data           # no repeat

    # Spending in the next period doesn't count toward the first period's budget.
    add("999999", day="2026-06-25")
    r = client.get(f"/?period={p1}")
    assert b"Rp 1,001,001" in r.data and b"Exceeded" in r.data

    # Copy budgets into the new period.
    r = post(client, "/budgets/copy", {"period_id": p2, "from_period_id": p1}, follow_redirects=True)
    assert b"Copied 1 budget" in r.data


def test_period_edit_moves_boundary(client):
    post(client, "/periods", {"start_date": "2026-05-25"})
    post(client, "/periods", {"start_date": "2026-06-25"})
    with client.db() as conn:
        p2 = db.periods(conn)[1]["id"]
    r = post(client, f"/periods/{p2}/edit", {"start_date": "2026-05-25"}, follow_redirects=True)
    assert b"already starts" in r.data
    post(client, f"/periods/{p2}/edit", {"start_date": "2026-06-26"})
    with client.db() as conn:
        assert [p["start_date"] for p in db.periods(conn)] == ["2026-05-25", "2026-06-26"]


def test_split_saved_transaction(client):
    monthly, cooking = cat_id(client, "Monthly Expenses"), cat_id(client, "Cooking")  # Cooking is under Food
    post(client, "/transactions", {"type": "expense", "date": "2026-06-05", "amount": "100000", "category_id": monthly})
    tx = tx_rows(client)[0]
    r = post(client, f"/transactions/{tx['id']}/split",
             {"part_amount": ["60000", "30000"], "part_category": [monthly, cooking], "part_note": ["", ""]},
             follow_redirects=True)
    assert b"Rp 10,000 left to allocate" in r.data
    post(client, f"/transactions/{tx['id']}/split",
         {"part_amount": ["60000", "40000"], "part_category": [monthly, cooking], "part_note": ["", "veg"]})
    parts = tx_rows(client)
    assert sorted((p["amount"], p["category_id"]) for p in parts) == [(4_000_000, cooking), (6_000_000, monthly)]
    assert parts[0]["split_group"] and parts[0]["split_group"] == parts[1]["split_group"]


def test_category_rename_duplicate_and_delete_with_move(client):
    food, other = cat_id(client, "Food"), cat_id(client, "Other Expense")
    r = post(client, "/categories", {"name": "food", "type": "expense"}, follow_redirects=True)
    assert b"already exists" in r.data
    post(client, "/categories", {"name": "Health", "type": "expense"})
    health = cat_id(client, "Health")
    post(client, "/transactions", {"type": "expense", "date": "2026-06-05", "amount": "1000", "category_id": health})
    r = post(client, f"/categories/{food}/delete", follow_redirects=True)
    assert b"Move or delete them first" in r.data  # Food has subcategories
    r = post(client, f"/categories/{health}/delete", follow_redirects=True)
    assert b"Choose another expense category" in r.data
    post(client, f"/categories/{health}/delete", {"move_to": other})
    assert tx_rows(client)[0]["category_id"] == other
    post(client, f"/categories/{other}/edit", {"name": "Misc"})
    with client.db() as conn:
        assert conn.execute("SELECT name FROM categories WHERE id = ?", (other,)).fetchone()[0] == "Misc"


# ---------------------------------------------------------------- subcategories

def test_subcategory_tree_rollup_and_budgets(client):
    food, eat = cat_id(client, "Food"), cat_id(client, "Eating Out")
    post(client, "/categories", {"name": "Coffee", "parent_id": eat})
    with client.db() as conn:
        coffee, parent, ttype = conn.execute(
            "SELECT id, parent_id, type FROM categories WHERE name = 'Coffee'").fetchone()
    assert (parent, ttype) == (eat, "expense")
    # Same name allowed under a different parent, refused among siblings.
    post(client, "/categories", {"name": "Coffee", "parent_id": food})
    r = post(client, "/categories", {"name": "coffee", "parent_id": eat}, follow_redirects=True)
    assert b"already exists at that level" in r.data
    # No cycles.
    r = post(client, f"/categories/{food}/edit", {"name": "Food", "parent_id": coffee}, follow_redirects=True)
    assert b"inside itself" in r.data

    post(client, "/periods", {"start_date": "2026-06-01"})
    with client.db() as conn:
        pid = db.periods(conn)[0]["id"]
    r = post(client, "/budgets", {"period_id": pid, f"budget_{food}": "1000000", f"budget_{eat}": "1200000"},
             follow_redirects=True)
    assert b"add up to Rp 1,200,000, more than its own" in r.data  # warns, still saves
    with client.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM budgets").fetchone()[0] == 2

    r = post(client, "/transactions", {"type": "expense", "date": "2026-06-10", "amount": "850000",
                                        "category_id": coffee}, follow_redirects=True)
    text = r.data.decode()
    assert "Food has reached 85%" in text
    assert "Eating Out has reached" not in text  # 71% of its own budget: no alert yet
    page = client.get("/").data.decode()
    assert "Coffee" in page and "Rp 850,000" in page
    # Filtering by Food includes its descendants.
    assert "Rp 850,000" in client.get(f"/transactions?category_id={food}").data.decode()
    # Moving Coffee to the top level.
    post(client, f"/categories/{coffee}/edit", {"name": "Coffee", "parent_id": ""})
    with client.db() as conn:
        assert conn.execute("SELECT parent_id FROM categories WHERE id = ?", (coffee,)).fetchone()[0] is None


# ---------------------------------------------------------------- past periods & explicit end dates

def test_past_periods_gaps_and_no_period(client):
    food = cat_id(client, "Food")
    for d in ("2026-03-15", "2026-04-10", "2026-05-10", "2026-06-10"):
        post(client, "/transactions", {"type": "expense", "date": d, "amount": "1000", "category_id": food})
    post(client, "/periods", {"start_date": "2026-06-01"})
    assert "3 transaction(s) between 15 Mar 2026 and 10 May 2026" in client.get("/periods").data.decode()

    post(client, "/periods", {"start_date": "2026-04-01"})              # before the first
    post(client, "/periods", {"start_date": "2026-05-01"})              # in between: April shortens
    with client.db() as conn:
        rows = {r["start_date"]: r["id"] for r in db.periods(conn)}
    assert list(rows) == ["2026-04-01", "2026-05-01", "2026-06-01"]
    assert "1 transaction(s) between 15 Mar 2026 and 15 Mar 2026" in client.get("/periods").data.decode()

    # Explicit end date on April creates a gap; overlapping is refused.
    r = post(client, f"/periods/{rows['2026-04-01']}/edit", {"start_date": "2026-04-01", "end_date": "2026-05-01"},
             follow_redirects=True)
    assert b"before the next period starts" in r.data
    post(client, f"/periods/{rows['2026-04-01']}/edit", {"start_date": "2026-04-01", "end_date": "2026-04-05"})
    page = client.get("/transactions?view=none").data.decode()
    assert "15 Mar 2026" in page and "10 Apr 2026" in page            # 10 Apr is now in the gap
    r = post(client, "/periods", {"start_date": "2026-04-03"}, follow_redirects=True)
    assert b"overlaps" in r.data
    r = post(client, "/periods", {"start_date": "2026-04-06", "end_date": "2026-04-03"}, follow_redirects=True)
    assert b"before the start" in r.data
    post(client, "/periods", {"start_date": "2026-04-06", "end_date": "2026-04-30"})
    assert "between 15 Mar 2026 and 15 Mar 2026" in client.get("/periods").data.decode()


def test_old_database_is_backed_up_and_migrated(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE categories (id INTEGER PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE,
            type TEXT NOT NULL CHECK (type IN ('income','expense')), UNIQUE (name, type));
        CREATE TABLE periods (id INTEGER PRIMARY KEY, start_date TEXT NOT NULL UNIQUE);
        CREATE TABLE budgets (period_id INTEGER NOT NULL REFERENCES periods(id) ON DELETE CASCADE,
            category_id INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE,
            amount INTEGER NOT NULL CHECK (amount > 0), PRIMARY KEY (period_id, category_id));
        CREATE TABLE transactions (id INTEGER PRIMARY KEY, date TEXT NOT NULL, type TEXT NOT NULL,
            amount INTEGER NOT NULL, category_id INTEGER NOT NULL REFERENCES categories(id),
            description TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '', statement_row_id INTEGER,
            split_group TEXT, created_at TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT '');
        INSERT INTO categories VALUES (1, 'Food', 'expense'), (7, 'Cooking', 'expense'), (9, 'Salary', 'income');
        INSERT INTO periods VALUES (1, '2026-06-01');
        INSERT INTO budgets VALUES (1, 7, 50000);
        INSERT INTO transactions (id, date, type, amount, category_id) VALUES (1, '2026-06-02', 'expense', 2500, 7);
    """)
    conn.commit()
    conn.close()

    app = create_app(path)
    backups = list(tmp_path.glob("old.backup-*.db"))
    assert len(backups) == 1
    b = sqlite3.connect(backups[0])
    assert b.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 1
    b.close()
    c = db.connect(path)
    assert [tuple(r) for r in c.execute("SELECT id, name, type, parent_id FROM categories WHERE id IN (1, 7, 9) "
                                        "ORDER BY id")] == [
        (1, "Food", "expense", None), (7, "Cooking", "expense", None), (9, "Salary", "income", None)]
    # The default rules' categories were added: Eating Out under Food, Transportation at the top level.
    assert tuple(c.execute("SELECT parent_id FROM categories WHERE name = 'Eating Out'").fetchone()) == (1,)
    assert c.execute("SELECT parent_id FROM categories WHERE name = 'Transportation'").fetchone()[0] is None
    assert tuple(c.execute("SELECT category_id, amount FROM budgets").fetchone()) == (7, 50000)
    assert c.execute("SELECT category_id FROM transactions").fetchone()[0] == 7
    assert c.execute("SELECT end_date FROM periods").fetchone()[0] is None
    assert tuple(c.execute("SELECT deleted_by, keep_override FROM transactions").fetchone()) == (None, 0)
    assert tuple(c.execute("SELECT paid_by_card, card_payment FROM transactions").fetchone()) == (0, 0)
    assert c.execute("PRAGMA foreign_key_check").fetchall() == []
    c.close()
    # Running again doesn't create another backup.
    create_app(path)
    assert len(list(tmp_path.glob("old.backup-*.db"))) == 1
    assert app.test_client().get("/categories").status_code == 200


# ---------------------------------------------------------------- import flow

def upload(c, text=CSV, source="Bank Test"):
    import io
    r = post(c, "/import", {"file": (io.BytesIO(text.encode()), "mutasi.csv"), "source": source},
             content_type="multipart/form-data")
    assert r.status_code == 302, r.data
    return int(re.search(r"/import/(\d+)", r.headers["Location"]).group(1))


def review_data(c, pid):
    import json
    html = c.get(f"/import/{pid}").data.decode()
    return json.loads(re.search(r'<script id="review-data" type="application/json">(.*?)</script>', html, re.S).group(1))


def confirm(c, pid, rows):
    return c.post(f"/import/{pid}/confirm", json={"rows": rows}, headers={"X-CSRF-Token": c.csrf})


def test_import_review_confirm_and_reimport(client):
    pid = upload(client)
    rows = review_data(client, pid)["rows"]
    assert [r["status"] for r in rows] == ["new"] * 4
    assert rows[0]["rule"] == "kantin" and "category" not in rows[0]["uncertain"]  # default rule
    assert "category" in rows[1]["uncertain"]  # no rule: fallback category suggested

    food, transport, cooking = cat_id(client, "Food"), cat_id(client, "Transport"), cat_id(client, "Cooking")
    rows[0]["category_id"] = food
    rows[0]["parts"] = [{"amount": "60000", "category_id": food, "note": ""},
                        {"amount": "40000", "category_id": cooking, "note": "veg"}]
    rows[1]["category_id"] = transport
    rows[2]["category_id"] = transport
    rows[3]["category_id"] = cat_id(client, "Salary", "income")
    r = confirm(client, pid, rows)
    assert r.status_code == 200 and r.get_json()["ok"]
    txs = tx_rows(client)
    assert len(txs) == 5  # 2 split parts + 2 identical fuel rows kept separately + salary
    assert sum(t["amount"] for t in txs if t["type"] == "expense") == 20_000_000

    # Re-import: everything already saved and unchanged; the category hint is remembered.
    pid2 = upload(client)
    rows2 = review_data(client, pid2)["rows"]
    assert [r["status"] for r in rows2] == ["unchanged"] * 4
    r = confirm(client, pid2, rows2)
    assert r.get_json()["ok"] and len(tx_rows(client)) == 5

    # Edit one fuel row, delete the other, then re-import.
    fuel = [t for t in tx_rows(client) if t["category_id"] == transport]
    post(client, f"/transactions/{fuel[0]['id']}/edit", {"type": "expense", "date": "2026-06-02",
                                                          "amount": "55000", "category_id": transport})
    post(client, f"/transactions/{fuel[1]['id']}/delete")
    pid3 = upload(client)
    rows3 = review_data(client, pid3)["rows"]
    assert [r["status"] for r in rows3] == ["unchanged", "out_of_sync", "deleted", "unchanged"]
    assert rows3[1]["diff"] == ["amount"] and rows3[1]["action"] == "keep"
    assert rows3[0]["status"] == "unchanged"  # split parts unchanged since import

    # Keep is the default: nothing changes.
    confirm(client, pid3, rows3)
    assert sorted(t["amount"] for t in tx_rows(client) if t["category_id"] == transport) == [5_500_000]

    # Overwrite the edited row and save the deleted one again.
    pid4 = upload(client)
    rows4 = review_data(client, pid4)["rows"]
    rows4[1]["action"] = "overwrite"
    rows4[2]["action"] = "readd"
    r = confirm(client, pid4, rows4)
    assert r.get_json()["ok"]
    assert sorted(t["amount"] for t in tx_rows(client) if t["category_id"] == transport) == [5_000_000, 5_000_000]
    assert [r["status"] for r in review_data(client, upload(client))["rows"]] == ["unchanged"] * 4


def test_import_split_row_reports_out_of_sync_after_editing_part(client):
    pid = upload(client, CSV.splitlines()[0] + "\n" + CSV.splitlines()[1] + "\n")
    rows = review_data(client, pid)["rows"]
    confirm(client, pid, rows)
    tx = tx_rows(client)[0]
    post(client, f"/transactions/{tx['id']}/split", {
        "part_amount": ["70000", "30000"], "part_category": [tx["category_id"]] * 2, "part_note": ["", ""]})
    rows = review_data(client, upload(client, CSV.splitlines()[0] + "\n" + CSV.splitlines()[1] + "\n"))["rows"]
    assert rows[0]["status"] == "out_of_sync" and rows[0]["diff"] == ["split"]
    assert len(rows[0]["saved"]) == 2


def test_import_validation_errors_are_per_row(client):
    pid = upload(client)
    rows = review_data(client, pid)["rows"]
    rows[0]["amount"] = "abc"
    rows[1]["parts"] = [{"amount": "1000", "category_id": rows[1]["category_id"], "note": ""},
                        {"amount": "1000", "category_id": rows[1]["category_id"], "note": ""}]
    r = confirm(client, pid, rows)
    body = r.get_json()
    assert r.status_code == 400 and set(body["errors"]) == {"0", "1"}
    assert tx_rows(client) == []  # nothing saved when any row is invalid


def test_unchanged_rows_cannot_be_added_again(client):
    pid = upload(client)
    confirm(client, pid, review_data(client, pid)["rows"])
    pid2 = upload(client)
    rows = review_data(client, pid2)["rows"]
    rows[0]["action"] = "add"
    r = confirm(client, pid2, rows)
    assert r.status_code == 400 and len(tx_rows(client)) == 4


def test_upload_image_rejected(client):
    import io
    r = post(client, "/import", {"file": (io.BytesIO(b"\x89PNG"), "shot.png")},
             content_type="multipart/form-data", follow_redirects=True)
    assert b"isn&#39;t supported yet" in r.data


def test_all_pages_render(client):
    post(client, "/periods", {"start_date": "2026-06-01"})
    post(client, "/transactions", {"type": "expense", "date": "2026-06-05", "amount": "1000",
                                    "category_id": cat_id(client, "Food")})
    tx = tx_rows(client)[0]
    for url in ["/", "/transactions", "/transactions?view=all", "/transactions?view=none", "/import",
                "/budgets", "/periods", "/categories", f"/transactions/{tx['id']}/edit",
                f"/transactions/{tx['id']}/split"]:
        assert client.get(url).status_code == 200, url


# ---------------------------------------------------------------- rules & default budgets (003)

BCA_LIKE = (
    "Tanggal,Keterangan,Debit,Kredit\n"
    "01/06/2026,TRANSAKSI DEBIT - KANTIN BIG,\"26,000.00\",\n"
    "02/06/2026,TRANSAKSI DEBIT - SPBU 44.50,\"100,000.00\",\n"
    "03/06/2026,TARIKAN ATM 03/06,\"300,000.00\",\n"
    "04/06/2026,Indomaret,\"20,000.00\",\n"
)


def test_default_rules_file_created(client, tmp_path):
    import json
    data = json.loads((tmp_path / "category_rules.json").read_text(encoding="utf-8"))
    assert data == {"groups": [{"origin": None, "rules": [
        {"keyword": "kantin", "action": "category", "category": "Food > Eating Out", "type": "any"},
        {"keyword": "spbu", "action": "category", "category": "Transport", "type": "any"},
        {"keyword": "TARIKAN ATM", "action": "ignore", "type": "any"},
    ]}]}


def test_rules_applied_in_review_and_ignore_skips(client):
    pid = upload(client, BCA_LIKE)
    rows = review_data(client, pid)["rows"]
    eat, transport = cat_id(client, "Eating Out"), cat_id(client, "Transport")
    assert (rows[0]["category_id"], rows[0]["rule"]) == (eat, "kantin")
    assert (rows[1]["category_id"], rows[1]["rule"]) == (transport, "spbu")
    assert (rows[2]["action"], rows[2]["ignored_by"]) == ("skip", "TARIKAN ATM")
    assert rows[3]["rule"] is None and rows[3]["action"] == "add"
    confirm(client, pid, rows)
    assert len(tx_rows(client)) == 3  # ATM withdrawal skipped


def test_ignored_row_can_be_added_anyway(client):
    pid = upload(client, BCA_LIKE)
    rows = review_data(client, pid)["rows"]
    rows[2]["action"] = "add"
    confirm(client, pid, rows)
    assert len(tx_rows(client)) == 4


def test_rule_beats_remembered_choice(client):
    pid = upload(client, BCA_LIKE)
    rows = review_data(client, pid)["rows"]
    rows[0]["category_id"] = cat_id(client, "Bills")  # user overrides once; that's remembered...
    confirm(client, pid, rows)
    other = BCA_LIKE.replace("01/06/2026,TRANSAKSI DEBIT - KANTIN BIG", "09/06/2026,TRANSAKSI DEBIT - KANTIN BIG")
    rows = review_data(client, upload(client, other, source="Bank 2"))["rows"]
    assert rows[0]["category_id"] == cat_id(client, "Eating Out")  # ...but the explicit rule wins


def test_rules_screen_save_validate_test_and_json_edit(client, tmp_path):
    import json, os, time
    bills = "Bills"
    r = post(client, "/rules", {"group": ["", ""], "keyword": ["listrik", ""], "action": ["category", "category"],
                                 "category": [bills, ""], "type": ["expense", "any"]}, follow_redirects=True)
    assert b"Saved 1 rule" in r.data
    data = json.loads((tmp_path / "category_rules.json").read_text(encoding="utf-8"))
    assert data["groups"] == [{"origin": None, "rules": [
        {"keyword": "listrik", "action": "category", "category": "Bills", "type": "expense"}]}]
    page = client.get("/rules?test=Token LISTRIK PLN&test_type=expense").data.decode()
    assert "Matches" in page and "listrik" in page
    page = client.get("/rules?test=Token LISTRIK PLN&test_type=income").data.decode()
    assert "No rule matches" in page

    # Hand-edited JSON is picked up; invalid JSON keeps the last good rules and shows an error.
    path = tmp_path / "category_rules.json"
    path.write_text('{"rules": [{"keyword": "pln", "action": "ignore"}]}', encoding="utf-8")
    os.utime(path, (time.time() + 5, time.time() + 5))
    assert "pln" in client.get("/rules").data.decode()
    path.write_text("{oops", encoding="utf-8")
    os.utime(path, (time.time() + 10, time.time() + 10))
    page = client.get("/rules").data.decode()
    assert "not valid JSON" in page and 'value="pln"' in page

    # A rule pointing at a missing category is flagged as broken.
    path.write_text('{"rules": [{"keyword": "x", "category": "Nope > Missing"}]}', encoding="utf-8")
    os.utime(path, (time.time() + 15, time.time() + 15))
    assert "doesn&#39;t exist" in client.get("/rules").data.decode()


def test_rules_follow_category_rename(client, tmp_path):
    import json
    food = cat_id(client, "Food")
    post(client, f"/categories/{food}/edit", {"name": "Meals", "parent_id": ""})
    data = json.loads((tmp_path / "category_rules.json").read_text(encoding="utf-8"))
    assert data["groups"][0]["rules"][0]["category"] == "Meals > Eating Out"


def test_reapply_rules_to_fallback_imports(client):
    import json
    from budgeting import rules as RULES
    # Import with no matching rule for Indomaret -> lands in Other Expense.
    pid = upload(client, BCA_LIKE)
    confirm(client, pid, review_data(client, pid)["rows"])
    RULES.save(client.application.config["RULES_FILE"], RULES.all_rules(RULES.load(client.application.config["RULES_FILE"])[0])
               + [{"keyword": "indomaret", "action": "category", "category": "Food", "type": "any"}])
    r = post(client, "/rules/reapply", follow_redirects=True)
    assert b"1 moved to a category, 0 hidden" in r.data
    assert any(t["category_id"] == cat_id(client, "Food") for t in tx_rows(client))
    # The statement row snapshot follows, so a re-import still says unchanged.
    statuses = [x["status"] for x in review_data(client, upload(client, BCA_LIKE))["rows"]]
    assert statuses == ["unchanged", "unchanged", "new", "unchanged"]


def test_default_budgets_fill_new_periods(client):
    food, transport = cat_id(client, "Food"), cat_id(client, "Transport")
    post(client, "/periods", {"start_date": "2026-05-01"})
    with client.db() as conn:
        p1 = db.periods(conn)[0]["id"]
    post(client, "/budgets", {"period_id": p1, f"budget_{food}": "1000000",
                              f"default_{food}": "1500000", f"default_{transport}": "500000"})
    r = post(client, "/periods", {"start_date": "2026-06-01"}, follow_redirects=True)
    assert b"2 default budget(s) filled in" in r.data
    with client.db() as conn:
        p2 = [p["id"] for p in db.periods(conn)][1]
        got = dict(conn.execute("SELECT category_id, amount FROM budgets WHERE period_id = ?", (p2,)).fetchall())
        assert got == {food: 150_000_000, transport: 50_000_000}
        # Editing a period's budget doesn't change the defaults.
        assert dict(conn.execute("SELECT category_id, amount FROM default_budgets").fetchall()) == got

    # Fill empty from defaults only fills the missing ones.
    r = post(client, "/budgets/defaults/fill", {"period_id": p1}, follow_redirects=True)
    assert b"Filled 1 empty budget" in r.data
    with client.db() as conn:
        assert dict(conn.execute("SELECT category_id, amount FROM budgets WHERE period_id = ?", (p1,)).fetchall()) == {
            food: 100_000_000, transport: 50_000_000}
    # Save a period as the defaults.
    post(client, "/budgets/defaults/from-period", {"period_id": p1})
    with client.db() as conn:
        assert dict(conn.execute("SELECT category_id, amount FROM default_budgets").fetchall()) == {
            food: 100_000_000, transport: 50_000_000}
    assert client.get("/budgets").status_code == 200


def test_add_subcategory_from_row_button(client):
    eat = cat_id(client, "Eating Out")
    page = client.get("/categories").data.decode()
    assert f'name="parent_id" value="{eat}"' in page and "Add subcategory inside" in page
    r = post(client, "/categories", {"name": "Coffee", "parent_id": eat, "next": f"/categories#cat-{eat}"})
    assert r.status_code == 302 and r.headers["Location"].endswith(f"/categories#cat-{eat}")
    with client.db() as conn:
        assert tuple(conn.execute("SELECT parent_id, type FROM categories WHERE name = 'Coffee'").fetchone()) == (eat, "expense")
    page = client.get("/categories").data.decode()
    assert "Food › Eating Out › Coffee" in page


def test_dashboard_charts(client):
    food, eat, transport = cat_id(client, "Food"), cat_id(client, "Eating Out"), cat_id(client, "Transport")
    post(client, "/periods", {"start_date": "2026-05-01"})
    post(client, "/periods", {"start_date": "2026-06-01"})
    with client.db() as conn:
        p1, p2 = [p["id"] for p in db.periods(conn)]
    post(client, "/budgets", {"period_id": p2, f"budget_{food}": "500000"})
    for d, amt, cat in (("2026-05-10", "100000", eat), ("2026-06-10", "600000", eat), ("2026-06-11", "200000", transport)):
        post(client, "/transactions", {"type": "expense", "date": d, "amount": amt, "category_id": cat})
    page = client.get(f"/?period={p2}").data.decode()
    assert "Expenses by category" in page and page.count('class="slice ') == 2
    assert "Food: Rp 600,000 (75.0%)" in page and "Transport: Rp 200,000 (25.0%)" in page
    assert "Budget vs actual" in page
    assert "Food: spent Rp 600,000 of Rp 500,000 budget (over by Rp 100,000)" in page
    assert "Transport: spent Rp 200,000, no budget" in page
    empty = client.get(f"/?period={p1}").data.decode()
    assert "Food: Rp 100,000 (100.0%)" in empty



# ---------------------------------------------------------------- soft delete by ignore rules

def _import_all(client, text=BCA_LIKE, source="Bank Test"):
    pid = upload(client, text, source)
    rows = review_data(client, pid)["rows"]
    for r in rows:
        r["action"] = "add"   # keep the ATM row too
    confirm(client, pid, rows)


def test_reapply_hides_matching_transactions_and_restores_when_rule_changes(client):
    import os, time
    from budgeting import rules as RULES
    path = client.application.config["RULES_FILE"]
    RULES.save(path, [])                       # no rules while importing
    client.get("/")
    _import_all(client)
    assert len(tx_rows(client)) == 4
    RULES.save(path, [{"keyword": "TARIKAN ATM", "action": "ignore", "type": "any"}])
    os.utime(path, (time.time() + 5, time.time() + 5))
    page = client.get("/rules").data.decode()
    assert "<b>1</b> matching an ignore rule would be <b>hidden</b>" in page

    r = post(client, "/rules/reapply", follow_redirects=True)
    assert b"1 hidden (marked deleted, not removed)" in r.data
    rows = tx_rows(client)
    assert len(rows) == 4                                      # still in the database
    atm = next(t for t in rows if "ATM" in t["description"])
    assert atm["deleted_by"] == "rule:TARIKAN ATM" and atm["deleted_at"]
    listed = client.get("/transactions?view=all").data.decode()
    assert "TARIKAN ATM" not in listed                          # hidden from lists
    assert "TARIKAN ATM" in client.get("/transactions?view=deleted").data.decode()
    # Excluded from totals.
    post(client, "/periods", {"start_date": "2026-06-01"})
    assert "Rp 146,000" in client.get("/").data.decode()        # 26,000 + 100,000 + 20,000
    # Re-import still recognises it (not New).
    statuses = [x["status"] for x in review_data(client, upload(client, BCA_LIKE))["rows"]]
    assert statuses == ["unchanged"] * 4

    # Removing the ignore rule brings it back automatically on the next page load.
    RULES.save(path, [])
    os.utime(path, (time.time() + 10, time.time() + 10))
    r = client.get("/")
    assert next(t for t in tx_rows(client) if "ATM" in t["description"])["deleted_by"] is None
    assert b"visible again" in r.data


def test_manual_restore_is_not_rehidden(client):
    from budgeting import rules as RULES
    path = client.application.config["RULES_FILE"]
    RULES.save(path, [])
    client.get("/")
    _import_all(client)
    RULES.save(path, [{"keyword": "TARIKAN ATM", "action": "ignore", "type": "any"}])
    post(client, "/rules/reapply")
    atm = next(t for t in tx_rows(client) if "ATM" in t["description"])
    r = post(client, f"/transactions/{atm['id']}/restore", follow_redirects=True)
    assert b"won&#39;t hide it again" in r.data
    post(client, "/rules/reapply")
    atm = next(t for t in tx_rows(client) if "ATM" in t["description"])
    assert atm["deleted_by"] is None and atm["keep_override"] == 1


def test_manual_transactions_are_never_hidden(client):
    from budgeting import rules as RULES
    RULES.save(client.application.config["RULES_FILE"], [{"keyword": "atm", "action": "ignore", "type": "any"}])
    post(client, "/transactions", {"type": "expense", "date": "2026-06-05", "amount": "1000",
                                    "category_id": cat_id(client, "Food"), "note": "ATM fee"})
    post(client, "/rules/reapply")
    assert tx_rows(client)[0]["deleted_by"] is None


def test_dashboard_tree_starts_collapsed_with_child_alert_badge(client):
    cooking = cat_id(client, "Cooking")
    post(client, "/periods", {"start_date": "2026-06-01"})
    with client.db() as conn:
        pid = db.periods(conn)[0]["id"]
    post(client, "/budgets", {"period_id": pid, f"budget_{cooking}": "100000"})
    post(client, "/transactions", {"type": "expense", "date": "2026-06-05", "amount": "150000", "category_id": cooking})
    page = client.get("/").data.decode()
    assert 'data-tree-start-collapsed' in page and "Expand all" in page and "Collapse all" in page
    assert "subcategory over budget" in page


# ---------------------------------------------------------------- 004: leaf category, sorting, calculator in forms

def test_transactions_leaf_category_and_sorting(client):
    cooking, bills = cat_id(client, "Cooking"), cat_id(client, "Bills")
    for d, amt, cat, note in (("2026-06-01", "300000", cooking, "beras"), ("2026-06-03", "50000", bills, "air"),
                              ("2026-06-02", "1000000", bills, "listrik")):
        post(client, "/transactions", {"type": "expense", "date": d, "amount": amt, "category_id": cat, "note": note})
    page = client.get("/transactions?view=all").data.decode()
    assert '<span title="Food › Cooking">Cooking</span><span class="tx-src"> · Manual</span>' in page
    order = lambda html: [n for n in ("beras", "air", "listrik") if n in html and True] and \
        sorted(("beras", "air", "listrik"), key=lambda n: html.index(f">{n}</a></div>"))
    assert order(page) == ["air", "listrik", "beras"]                                   # default: newest first
    assert order(client.get("/transactions?view=all&sort=date&dir=asc").data.decode()) == ["beras", "listrik", "air"]
    assert order(client.get("/transactions?view=all&sort=amount&dir=desc").data.decode()) == ["listrik", "beras", "air"]
    assert order(client.get("/transactions?view=all&sort=description&dir=asc").data.decode()) == ["air", "beras", "listrik"]
    assert order(client.get("/transactions?view=all&sort=category&dir=asc").data.decode())[0] in ("air", "listrik")
    assert client.get("/transactions?sort=evil;drop&dir=x").status_code == 200   # unknown sort falls back to date


def test_amount_calculator_in_forms(client):
    food = cat_id(client, "Food")
    r = post(client, "/transactions", {"type": "expense", "date": "2026-06-05", "amount": "502325-100000",
                                        "category_id": food}, follow_redirects=True)
    assert b"Added expense of Rp 402,325" in r.data
    assert tx_rows(client)[0]["amount"] == 40_232_500
    r = post(client, "/transactions", {"type": "expense", "date": "2026-06-05", "amount": "5/0", "category_id": food},
             follow_redirects=True)
    assert b"divide by zero" in r.data and len(tx_rows(client)) == 1



# ---------------------------------------------------------------- 005: credit card offset, multi-file import

def test_credit_card_example_end_to_end(client):
    post(client, "/categories", {"name": "Subscriptions", "type": "expense"})
    post(client, "/categories", {"name": "Cicilan", "type": "expense"})
    subs, cicilan = cat_id(client, "Subscriptions"), cat_id(client, "Cicilan")
    post(client, "/periods", {"start_date": "2026-06-01"})
    with client.db() as conn:
        pid = db.periods(conn)[0]["id"]
    post(client, "/budgets", {"period_id": pid, f"budget_{subs}": "600000", f"budget_{cicilan}": "100000"})
    for note, amt in (("Netflix", "200000"), ("Claude", "300000")):
        post(client, "/transactions", {"type": "expense", "date": "2026-06-05", "amount": amt, "category_id": subs,
                                        "note": note, "payment": "card"})
    r = post(client, "/transactions", {"type": "expense", "date": "2026-06-25", "amount": "500000",
                                        "category_id": cicilan, "note": "Bayar kartu kredit", "payment": "bill"},
             follow_redirects=True)
    assert b"Budget exceeded" not in r.data                  # Cicilan isn't charged the Rp 500,000
    with client.db() as conn:
        assert [tuple(t) for t in conn.execute(
            "SELECT note, paid_by_card, card_payment, amount FROM transactions ORDER BY id")] == [
            ("Netflix", 1, 0, 20_000_000), ("Claude", 1, 0, 30_000_000), ("Bayar kartu kredit", 0, 1, 50_000_000)]
    page = client.get("/").data.decode()
    assert 'stat-value">Rp 500,000<' in page          # total expenses counted once
    listing = client.get("/transactions?view=all").data.decode()
    assert ("Card bill Rp 500,000 = Netflix Rp 200,000 (Subscriptions) + Claude Rp 300,000 (Subscriptions) + "
            "<b>Rp 0</b> to Credit Card") in listing
    assert listing.count("Card · same month (Jun 2026) · paid on 25 Jun") == 2
    bills = client.get("/transactions?view=all&card=bill").data.decode()
    assert "Bayar kartu kredit" in bills and bills.count("class=\"tx-item \"") == 1
    # 010: a card purchase the bill payments don't cover waits for a bill and counts nothing yet.
    post(client, "/transactions", {"type": "expense", "date": "2026-06-06", "amount": "150000", "category_id": subs,
                                    "note": "Spotify", "payment": "card"})
    page = client.get("/").data.decode()
    assert 'stat-value">Rp 500,000<' in page and "awaiting Rp 150,000" in page
    assert "Card · same month (Jun 2026) · awaiting bill" in client.get("/transactions?view=all").data.decode()


def test_card_bill_only_for_expenses(client):
    r = post(client, "/transactions", {"type": "income", "date": "2026-06-05", "amount": "1000",
                                        "category_id": cat_id(client, "Salary", "income"), "payment": "bill"},
             follow_redirects=True)
    assert b"Only an expense can be a credit card bill payment" in r.data and tx_rows(client) == []


CARD_CSV = ("Tanggal,Keterangan,Debit,Kredit\n"
            "01/06/2026,PEMBAYARAN KARTU KREDIT,\"500,000.00\",\n"
            "02/06/2026,Netflix,\"200,000.00\",\n")


def test_card_flags_in_review_and_card_bill_rule(client):
    from budgeting import rules as RULES
    RULES.save(client.application.config["RULES_FILE"], [
        {"keyword": "kartu kredit", "action": "card_bill", "category": "Bills", "type": "any"}])
    pid = upload(client, CARD_CSV)
    rows = review_data(client, pid)["rows"]
    assert rows[0]["payment"] == "bill" and rows[0]["category_id"] == cat_id(client, "Bills")
    rows[1]["payment"] = "card"
    confirm(client, pid, rows)
    flags = {t["description"]: (t["paid_by_card"], t["card_payment"]) for t in tx_rows(client)}
    assert flags == {"PEMBAYARAN KARTU KREDIT": (0, 1), "Netflix": (1, 0)}
    # Re-import keeps them unchanged (flags aren't part of the statement data).
    assert [r["status"] for r in review_data(client, upload(client, CARD_CSV))["rows"]] == ["unchanged", "unchanged"]


def test_reapply_marks_card_bill_payments(client):
    from budgeting import rules as RULES
    path = client.application.config["RULES_FILE"]
    RULES.save(path, [])
    client.get("/")
    pid = upload(client, CARD_CSV)
    confirm(client, pid, review_data(client, pid)["rows"])
    RULES.save(path, [{"keyword": "kartu kredit", "action": "card_bill", "category": "Bills", "type": "any"}])
    assert "<b>1</b> would be marked as credit card bill payments" in client.get("/rules").data.decode()
    r = post(client, "/rules/reapply", follow_redirects=True)
    assert b"1 marked as card bill payments" in r.data
    assert {t["description"]: t["card_payment"] for t in tx_rows(client)}["PEMBAYARAN KARTU KREDIT"] == 1


def test_multi_file_upload_queue(client):
    import io
    a = "Tanggal,Keterangan,Debit,Kredit\n01/06/2026,Kopi,\"10,000.00\",\n"
    b = "Tanggal,Keterangan,Debit,Kredit\n02/06/2026,Teh,\"5,000.00\",\n"
    r = post(client, "/import", {"file": [(io.BytesIO(a.encode()), "a.csv"), (io.BytesIO(b"not,a,statement"), "bad.csv"),
                                          (io.BytesIO(b.encode()), "b.csv")]},
             content_type="multipart/form-data", follow_redirects=True)
    page = r.data.decode()
    assert "File 1 of 2" in page and "bad.csv:" in page and "2 of 3 file(s) extracted" in page
    first = int(re.search(r"/import/(\d+)/confirm", page).group(1))
    resp = confirm(client, first, review_data(client, first)["rows"]).get_json()
    second = int(re.search(r"/import/(\d+)$", resp["redirect"]).group(1))
    assert second != first
    assert "File 2 of 2" in client.get(f"/import/{second}").data.decode()
    assert "Waiting for review" in client.get("/import").data.decode()
    resp = confirm(client, second, review_data(client, second)["rows"]).get_json()
    assert "/transactions" in resp["redirect"]
    with client.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM imports").fetchone()[0] == 2
    assert len(tx_rows(client)) == 2



def test_card_bill_remainder_counts_under_credit_card(client):
    post(client, "/categories", {"name": "Subscriptions", "type": "expense"})
    post(client, "/categories", {"name": "Cicilan", "type": "expense"})
    subs, cicilan = cat_id(client, "Subscriptions"), cat_id(client, "Cicilan")
    post(client, "/periods", {"start_date": "2026-06-01"})
    for note, amt in (("Netflix", "200000"), ("Claude", "300000")):
        post(client, "/transactions", {"type": "expense", "date": "2026-06-05", "amount": amt, "category_id": subs,
                                        "note": note, "payment": "card"})
    post(client, "/transactions", {"type": "expense", "date": "2026-06-25", "amount": "600000", "category_id": cicilan,
                                    "note": "Bayar kartu kredit", "payment": "bill"})
    page = client.get("/").data.decode()
    card = cat_id(client, "Credit Card")
    assert 'stat-value">Rp 600,000<' in page                 # 500,000 subscriptions + 100,000 credit card
    assert "Credit Card: Rp 100,000" in page and "Subscriptions: Rp 500,000" in page and "Cicilan:" not in page
    listing = client.get("/transactions?view=all").data.decode()
    assert "Claude Rp 300,000 (Subscriptions) + <b>Rp 100,000</b> to Credit Card" in listing
    post(client, f"/categories/{card}/edit", {"name": "Kartu Kredit"})   # renaming keeps it as the remainder category
    assert "Kartu Kredit: Rp 100,000" in client.get("/").data.decode()



def test_period_day_counts_shown(client):
    post(client, "/periods", {"start_date": "2026-05-01"})
    post(client, "/periods", {"start_date": "2026-06-01"})
    page = client.get("/periods").data.decode()
    assert 'class="cat-meta">31 days' in page and 'class="kebab"' in page   # May: 1-31 inclusive
    with client.db() as conn:
        may = db.periods(conn)[0]["id"]
    assert "31 days" in client.get(f"/?period={may}").data.decode()
    with client.db() as conn:
        june = db.periods(conn)[1]["id"]
    assert "days so far" in client.get(f"/?period={june}").data.decode()   # open period (no end date)


# ---------------------------------------------------------------- 009 US1: phone layout + Add to Home Screen

def test_pages_link_manifest_and_home_screen_icon(client):
    html = client.get("/").get_data(as_text=True)
    assert 'rel="manifest"' in html and "manifest.webmanifest" in html
    assert 'rel="apple-touch-icon"' in html and "icons/apple-touch-icon.png" in html
    assert 'name="apple-mobile-web-app-title" content="Budget"' in html
    assert "viewport-fit=cover" in html
    assert 'id="menu-toggle"' in html and 'class="menu-btn' in html


def test_manifest_is_valid_and_icons_exist(client):
    import json
    r = client.get("/static/manifest.webmanifest")
    assert r.status_code == 200 and r.mimetype == "application/manifest+json"
    m = json.loads(r.get_data(as_text=True))
    assert m["display"] == "standalone" and m["start_url"] == "/" and m["name"] == "Budget"
    for icon in m["icons"]:
        assert client.get("/static/" + icon["src"]).status_code == 200
    assert client.get("/static/icons/apple-touch-icon.png").status_code == 200


def test_transaction_rows_are_phone_cards_and_tappable(client):
    food = cat_id(client, "Food")
    post(client, "/transactions", {"type": "expense", "date": "2026-06-05", "amount": "25,000",
                                   "category_id": food, "note": "Lunch"})
    html = client.get("/transactions?period=all").get_data(as_text=True)
    [tx] = tx_rows(client)
    assert re.search(r'<div id="row-%d" [^>]*class="tx-item " data-phone-href="/transactions/%d\?[^"]*" data-href="/transactions/%d/edit' % (tx["id"], tx["id"], tx["id"]), html)
    assert 'class="kebab"' in html and ">Split</a>" in html and ">Delete</button>" in html
    # Search, quick-filter chips and date groups (014b).
    assert 'class="date-head">05 Jun 2026<' in html and 'class="chip on"' in html
    assert "Lunch" in client.get("/transactions?view=all&q=lun").get_data(as_text=True)
    assert "Lunch</a>" not in client.get("/transactions?view=all&q=dinner").get_data(as_text=True)


def test_amount_fields_bring_up_the_numeric_keypad(client):
    html = client.get("/transactions").get_data(as_text=True)
    assert re.search(r'<input id="add-amount"[^>]*inputmode="decimal"', html)


def test_budgets_become_phone_cards(client):
    post(client, "/periods", {"start_date": "2026-06-01"})
    html = client.get("/budgets").get_data(as_text=True)
    assert 'class="table budget-edit"' in html
    assert 'data-label="Budget"' in html and 'data-label="Default"' in html


# ---------------------------------------------------------------- 012: income in Budgets and max budget

def _period(client, start="2026-11-26"):
    post(client, "/periods", {"start_date": start})
    with client.db() as conn:
        return next(r["id"] for r in db.periods(conn) if r["start_date"] == start)


def test_income_expected_saved_defaults_and_copy(client):
    salary, other = cat_id(client, "Salary", "income"), cat_id(client, "Other Income", "income")
    pid = _period(client)
    post(client, "/budgets", {"period_id": pid, f"budget_{salary}": "10.000.000", f"default_{salary}": "10.000.000",
                              f"budget_{other}": "500.000", f"default_{other}": ""})
    with client.db() as conn:
        assert dict(conn.execute("SELECT category_id, amount FROM budgets WHERE period_id = ?", (pid,)).fetchall()) \
            == {salary: 1_000_000_000, other: 50_000_000}
        assert dict(conn.execute("SELECT category_id, amount FROM default_budgets").fetchall()) == {salary: 1_000_000_000}
    page = client.get(f"/budgets?period={pid}").get_data(as_text=True)
    assert "Income category" in page and "Expected this period" in page and "Received so far" in page
    # A new period starts with the income default; copy carries income rows too.
    pid2 = _period(client, "2026-12-26")
    with client.db() as conn:
        assert conn.execute("SELECT amount FROM budgets WHERE period_id = ? AND category_id = ?",
                            (pid2, salary)).fetchone()[0] == 1_000_000_000
    post(client, "/budgets/copy", {"period_id": pid2, "from_period_id": pid})
    with client.db() as conn:
        assert conn.execute("SELECT amount FROM budgets WHERE period_id = ? AND category_id = ?",
                            (pid2, other)).fetchone()[0] == 50_000_000


def test_income_never_raises_alerts(client):
    salary = cat_id(client, "Salary", "income")
    pid = _period(client)
    post(client, "/budgets", {"period_id": pid, f"budget_{salary}": "1.000.000"})
    r = post(client, "/transactions", {"type": "income", "date": "2026-11-26", "amount": "2.000.000",
                                       "category_id": salary}, follow_redirects=True)
    assert b"Budget exceeded" not in r.data and b"Heads up" not in r.data


def test_max_budget_card_and_dashboard(client):
    salary, other = cat_id(client, "Salary", "income"), cat_id(client, "Other Income", "income")
    food, transport = cat_id(client, "Food"), cat_id(client, "Transport")
    pid = _period(client)
    page = client.get(f"/budgets?period={pid}").get_data(as_text=True)
    assert "Set expected income below to see your max budget." in page
    post(client, "/budgets", {"period_id": pid, f"budget_{salary}": "10.000.000", f"budget_{other}": "500.000",
                              f"budget_{food}": "7.000.000", f"budget_{transport}": "2.800.000"})
    page = client.get(f"/budgets?period={pid}").get_data(as_text=True)
    assert "Max budget (income)" in page and "Rp 10,500,000" in page
    assert "Unallocated Rp 700,000" in page
    assert "Expected income not yet received: Rp 10,500,000" in page
    post(client, "/transactions", {"type": "expense", "date": "2026-11-27", "amount": "6.200.000", "category_id": food})
    page = client.get(f"/budgets?period={pid}").get_data(as_text=True)
    assert "Left of income Rp 4,300,000" in page and "59% of income" in page
    dash = client.get(f"/?period={pid}").get_data(as_text=True)
    assert "Left of income" in dash and "Rp 4,300,000" in dash and "Max budget Rp 10,500,000" in dash
    # Over-allocated and overspent
    post(client, "/budgets", {"period_id": pid, f"budget_{salary}": "10.000.000", f"budget_{other}": "500.000",
                              f"budget_{food}": "8.700.000", f"budget_{transport}": "2.800.000"})
    page = client.get(f"/budgets?period={pid}").get_data(as_text=True)
    assert "Over-allocated by Rp 1,000,000" in page
    post(client, "/transactions", {"type": "expense", "date": "2026-11-28", "amount": "4.800.000", "category_id": food})
    page = client.get(f"/budgets?period={pid}").get_data(as_text=True)
    assert "Overspent by Rp 500,000" in page and "is-exceeded" in page
    assert "Overspent" in client.get(f"/?period={pid}").get_data(as_text=True)


def test_max_budget_bar_warning_level(client):
    salary, food = cat_id(client, "Salary", "income"), cat_id(client, "Food")
    pid = _period(client)
    post(client, "/budgets", {"period_id": pid, f"budget_{salary}": "10.000.000"})
    post(client, "/transactions", {"type": "expense", "date": "2026-11-27", "amount": "8.500.000", "category_id": food})
    page = client.get(f"/budgets?period={pid}").get_data(as_text=True)
    assert "is-warning" in page and "85% of income" in page


# ---------------------------------------------------------------- 010: playground and credit card billing plans

def _periods_010(client):
    """26 Oct–25 Nov, 26 Nov–25 Dec 2026 and 26 Dec 2026–25 Jan 2027, all closed."""
    for s, e in (("2026-10-26", "2026-11-25"), ("2026-11-26", "2026-12-25"), ("2026-12-26", "2027-01-25")):
        post(client, "/periods", {"start_date": s, "end_date": e})
    with client.db() as conn:
        return {r["start_date"][:7]: r["id"] for r in db.periods(conn)}   # '2026-10' -> Nov period, ...


def _cats_010(client):
    for n in ("Unexpected", "Subscriptions", "Cicilan", "Lebaran"):
        post(client, "/categories", {"name": n, "type": "expense"})
    return {n: cat_id(client, n) for n in ("Unexpected", "Subscriptions", "Cicilan", "Lebaran")}


def _spent(client, pid, name):
    page = client.get(f"/budgets?period={pid}").get_data(as_text=True)
    m = re.search(r'<span>' + re.escape(name) + r'</span>.*?data-label="Spent">([^<]+)<', page, re.S)
    return m.group(1).strip() if m else None


def test_upgrade_adds_plan_columns_with_backup_and_notice(tmp_path):
    path = tmp_path / "old.db"
    create_app(path)
    with db.connect(path) as conn:
        subs = conn.execute("INSERT INTO categories (name, type) VALUES ('Subscriptions', 'expense')").lastrowid
        cic = conn.execute("INSERT INTO categories (name, type) VALUES ('Cicilan', 'expense')").lastrowid
        conn.execute("INSERT INTO periods (start_date, end_date) VALUES ('2026-05-01', '2026-05-31')")
        conn.execute("INSERT INTO periods (start_date, end_date) VALUES ('2026-06-01', '2026-06-30')")
        # May: fully covered (unchanged). June: purchase larger than the bill (changes).
        for d, a, c, card, bill in (("2026-05-05", 50_000_000, subs, 1, 0), ("2026-05-25", 50_000_000, cic, 0, 1),
                                    ("2026-06-05", 70_000_000, subs, 1, 0), ("2026-06-25", 50_000_000, cic, 0, 1)):
            conn.execute("INSERT INTO transactions (date, type, amount, category_id, paid_by_card, card_payment) "
                         "VALUES (?, 'expense', ?, ?, ?, ?)", (d, a, c, card, bill))
        conn.execute("ALTER TABLE transactions DROP COLUMN card_billing")
        conn.execute("ALTER TABLE transactions DROP COLUMN card_installments")
        conn.commit()
    app = create_app(path)
    assert list(tmp_path.glob("old.backup-*.db"))
    with db.connect(path) as conn:
        assert {r["card_billing"] for r in conn.execute("SELECT card_billing FROM transactions")} == {"this"}
        assert conn.execute("SELECT COUNT(*) FROM planned_items").fetchone()[0] == 0
        notice = json.loads(conn.execute("SELECT value FROM settings WHERE key = 'upgrade_010_notice'").fetchone()[0])
    assert [(n["label"][:6], n["before"]["expense"], n["after"]["expense"]) for n in notice] == \
        [("01 Jun", 70_000_000, 50_000_000)]
    c = app.test_client()
    with c.session_transaction() as s:
        s["csrf"] = "t"
    with db.connect(path) as conn:
        june = db.periods(conn)[1]["id"]
    page = c.get(f"/?period={june}").get_data(as_text=True)
    assert "After the credit card update" in page and "Rp 700,000 → Rp 500,000" in page
    c.post("/notices/upgrade-010/dismiss", data={"csrf_token": "t"})
    assert "After the credit card update" not in c.get(f"/?period={june}").get_data(as_text=True)


def test_playground_items_feed_period_budgets(client):
    cats = _cats_010(client)
    r = post(client, "/playground/items", {"first_month": "2027-03", "category_id": cats["Lebaran"], "amount": "6.000.000",
                                           "note": "THR"}, follow_redirects=True)
    page = r.get_data(as_text=True)
    assert "Planned Rp 6,000,000 for Lebaran in Mar 2027." in page and "No period yet" in page
    # Validation
    for data, msg in (({"first_month": "2027-13"}, "Choose a month."), ({"category_id": 99999},
                      "Choose a category."), ({"amount": "abc"}, "is not a valid amount")):
        form = dict({"first_month": "2027-03", "category_id": cats["Lebaran"], "amount": "1000"}, **data)
        assert msg in post(client, "/playground/items", form, follow_redirects=True).get_data(as_text=True)
    # The period ending in March 2027 gets the planned amount on top of its own budget.
    post(client, "/periods", {"start_date": "2027-02-26", "end_date": "2027-03-25"})
    with client.db() as conn:
        pid = db.periods(conn)[0]["id"]
    post(client, "/budgets", {"period_id": pid, f"budget_{cats['Lebaran']}": "500.000"})
    page = client.get(f"/budgets?period={pid}").get_data(as_text=True)
    assert "Rp 500,000 + Rp 6,000,000 planned = Rp 6,500,000" in page
    # Own budgets only for copy/defaults
    post(client, "/budgets/defaults/from-period", {"period_id": pid})
    with client.db() as conn:
        assert conn.execute("SELECT amount FROM default_budgets WHERE category_id = ?",
                            (cats["Lebaran"],)).fetchone()[0] == 50_000_000
    # A category with planned items can't be deleted.
    r = post(client, f"/categories/{cats['Lebaran']}/delete", follow_redirects=True)
    assert b"planned items in the playground" in r.data


def test_spread_and_draft(client):
    cats = _cats_010(client)
    r = post(client, "/playground/items", {"first_month": "2026-11", "category_id": cats["Lebaran"], "amount": "6.000.000",
                                           "months": "4"}, follow_redirects=True)
    assert b"spread over 4 months" in r.data
    page = client.get("/playground?from=2026-11").get_data(as_text=True)
    assert page.count("Rp 1,500,000") >= 4 and "4/4" in page
    with client.db() as conn:
        item = conn.execute("SELECT id FROM planned_items").fetchone()[0]
    post(client, f"/playground/items/{item}/edit", {"first_month": "2026-11", "category_id": cats["Lebaran"],
                                                    "amount": "6.000.000", "months": "3"})
    page = client.get("/playground?from=2026-11").get_data(as_text=True)
    assert "Rp 2,000,000" in page and "3/3" in page and "4/4" not in page
    assert b"Choose between 1 and 36 months." in post(client, "/playground/items", {
        "first_month": "2026-11", "category_id": cats["Lebaran"], "amount": "1000", "months": "40"},
        follow_redirects=True).data
    post(client, "/playground/items", {"first_month": "2027-02", "category_id": cats["Unexpected"], "amount": "1.000.000",
                                       "months": "3"})
    assert "Rp 333,334" in client.get("/playground?from=2027-02").get_data(as_text=True)
    # Draft drops out of the budgets and back
    pids = _periods_010(client)
    nov = pids["2026-10"]
    assert "Rp 2,000,000 planned" in client.get(f"/budgets?period={nov}").get_data(as_text=True)
    post(client, f"/playground/items/{item}/draft")
    page = client.get(f"/budgets?period={nov}").get_data(as_text=True)
    assert "Rp 2,000,000 planned" not in page
    assert "incl. drafts" in client.get("/playground?from=2026-11").get_data(as_text=True)
    post(client, f"/playground/items/{item}/draft")
    assert "Rp 2,000,000 planned" in client.get(f"/budgets?period={nov}").get_data(as_text=True)
    r = post(client, f"/playground/items/{item}/delete", follow_redirects=True)
    assert b"Deleted all 3 parts." in r.data


def test_card_plan_installments(client, fixed_today):
    fixed_today("2026-11-29")
    cats = _cats_010(client)
    pids = _periods_010(client)
    nov, dec = pids["2026-10"], pids["2026-11"]
    post(client, "/budgets", {"period_id": dec, f"budget_{cats['Unexpected']}": "500.000"})
    phone = {"type": "expense", "date": "2026-11-10", "amount": "15.000.000", "category_id": cats["Unexpected"],
             "note": "Phone", "payment": "card", "card_billing": "next", "card_installments": "3"}
    post(client, "/transactions", phone)
    with client.db() as conn:
        tx = conn.execute("SELECT id, card_billing, card_installments FROM transactions").fetchone()
    assert (tx["card_billing"], tx["card_installments"]) == ("next", 3)
    assert "Card · 3× from Dec 2026 · awaiting bill" in client.get("/transactions?view=all").get_data(as_text=True)
    page = client.get("/playground?from=2026-12").get_data(as_text=True)
    assert "Phone 1/3" in page and "Phone 3/3" in page and "badge-card" in page
    assert _spent(client, nov, "Unexpected") == "Rp 0" and _spent(client, dec, "Unexpected") == "Rp 0"
    page = client.get(f"/budgets?period={dec}").get_data(as_text=True)
    assert "planned =" not in page  # 013: card items no longer raise the budget
    assert "+ Rp 5,000,000 pending on card" in page and "(incl. card)" in page
    # Edit to 2 installments
    post(client, f"/transactions/{tx['id']}/edit", dict(phone, card_installments="2"))
    page = client.get("/playground?from=2026-12").get_data(as_text=True)
    assert "Phone 2/2" in page and "Rp 7,500,000" in page and "Phone 3/3" not in page
    # Too small for the installments
    r = post(client, "/transactions", dict(phone, amount="2", card_installments="3"), follow_redirects=True)
    assert b"Each part must be at least Rp 1." in r.data
    # Payment "none" resets the plan
    post(client, f"/transactions/{tx['id']}/edit", dict(phone, payment="none"))
    with client.db() as conn:
        assert tuple(conn.execute("SELECT card_billing, card_installments FROM transactions WHERE id = ?",
                                  (tx["id"],)).fetchone()) == ("this", 1)


def test_bill_payment_pays_items_in_original_categories(client):
    cats = _cats_010(client)
    pids = _periods_010(client)
    dec, jan = pids["2026-11"], pids["2026-12"]
    post(client, "/transactions", {"type": "expense", "date": "2026-11-10", "amount": "15.000.000", "note": "Phone",
                                   "category_id": cats["Unexpected"], "payment": "card", "card_billing": "next",
                                   "card_installments": "3"})
    post(client, "/transactions", {"type": "expense", "date": "2026-12-01", "amount": "200.000", "note": "Netflix",
                                   "category_id": cats["Subscriptions"], "payment": "card"})
    assert "Credit card bill: <b>Rp 5,200,000</b>" in client.get("/playground?from=2026-12").get_data(as_text=True)
    bill = {"type": "expense", "date": "2026-12-15", "amount": "5.200.000", "category_id": cats["Cicilan"],
            "note": "Bayar kartu", "payment": "bill"}
    post(client, "/transactions", bill)
    dash = client.get(f"/?period={dec}").get_data(as_text=True)
    assert 'stat-value">Rp 5,200,000<' in dash
    assert "Credit card bill this period: Rp 5,200,000</b> · paid Rp 5,200,000" in dash
    assert _spent(client, dec, "Unexpected") == "Rp 5,000,000" and _spent(client, dec, "Subscriptions") == "Rp 200,000"
    assert _spent(client, dec, "Cicilan") == "Rp 0"
    listing = client.get("/transactions?view=all").get_data(as_text=True)
    assert "Card · 3× from Dec 2026 · 1 of 3 paid" in listing and "Card · same month (Dec 2026) · paid on 15 Dec" in listing
    assert "Phone 1/3 Rp 5,000,000 (Unexpected) + Netflix Rp 200,000 (Subscriptions) + <b>Rp 0</b> to Credit Card" in listing
    with client.db() as conn:
        bid = conn.execute("SELECT id FROM transactions WHERE card_payment = 1").fetchone()[0]
    post(client, f"/transactions/{bid}/edit", dict(bill, amount="5.300.000"))
    assert _spent(client, dec, "Credit Card") == "Rp 100,000"
    post(client, f"/transactions/{bid}/edit", dict(bill, amount="3.000.000"))
    assert _spent(client, dec, "Unexpected") == "Rp 3,000,000" and _spent(client, dec, "Subscriptions") == "Rp 0"
    assert "awaiting Rp 2,200,000" in client.get(f"/?period={dec}").get_data(as_text=True)
    # Paid late: the January bill pays December's leftovers first, counted in January.
    post(client, f"/transactions/{bid}/delete")
    post(client, "/transactions", dict(bill, date="2027-01-15", amount="10.200.000"))
    assert _spent(client, dec, "Unexpected") == "Rp 0"
    assert _spent(client, jan, "Unexpected") == "Rp 10,000,000" and _spent(client, jan, "Subscriptions") == "Rp 200,000"
    dash = client.get(f"/?period={jan}").get_data(as_text=True)
    assert "carried from earlier months" in dash or "paid Rp 10,200,000" in dash


def test_bill_payment_triggers_alert_on_original_category(client):
    cats = _cats_010(client)
    pids = _periods_010(client)
    dec = pids["2026-11"]
    post(client, "/budgets", {"period_id": dec, f"budget_{cats['Subscriptions']}": "100.000"})
    post(client, "/transactions", {"type": "expense", "date": "2026-12-01", "amount": "200.000", "note": "Netflix",
                                   "category_id": cats["Subscriptions"], "payment": "card"})
    r = post(client, "/transactions", {"type": "expense", "date": "2026-12-15", "amount": "200.000",
                                       "category_id": cats["Cicilan"], "payment": "bill"}, follow_redirects=True)
    assert b"Budget exceeded: Subscriptions" in r.data


# ---------------------------------------------------------------- 012 US4: income in the playground

def test_playground_income_raises_max_budget(client):
    post(client, "/categories", {"name": "THR", "type": "income"})
    thr, food = cat_id(client, "THR", "income"), cat_id(client, "Food")
    r = post(client, "/playground/items", {"first_month": "2027-03", "category_id": thr, "amount": "10.000.000"},
             follow_redirects=True)
    assert b"Planned Rp 10,000,000 for THR in Mar 2027." in r.data
    post(client, "/playground/items", {"first_month": "2027-03", "category_id": food, "amount": "6.000.000"})
    page = client.get("/playground?from=2027-03").get_data(as_text=True)
    assert "Planned income" in page and "Planned net" in page and "Rp 4,000,000" in page and "badge-ok\">income" in page
    post(client, "/periods", {"start_date": "2027-02-26", "end_date": "2027-03-25"})
    with client.db() as conn:
        pid = db.periods(conn)[0]["id"]
    page = client.get(f"/budgets?period={pid}").get_data(as_text=True)
    assert "Rp 0 + Rp 10,000,000 planned = Rp 10,000,000" in page
    assert 'Max budget (income)</div>\n    <div class="stat-value">Rp 10,000,000<' in page and "Unallocated Rp 4,000,000" in page
    # Received more than planned counts the larger amount.
    post(client, "/transactions", {"type": "income", "date": "2027-03-01", "amount": "12.000.000", "category_id": thr})
    assert 'Max budget (income)</div>\n    <div class="stat-value">Rp 12,000,000<' in client.get(f"/budgets?period={pid}").get_data(as_text=True)
    # A draft income item doesn't count.
    with client.db() as conn:
        item = conn.execute("SELECT id FROM planned_items WHERE category_id = ?", (thr,)).fetchone()[0]
    post(client, f"/playground/items/{item}/draft")
    page = client.get(f"/budgets?period={pid}").get_data(as_text=True)
    assert "Rp 10,000,000 planned" not in page
    # Income never goes into expense budgets or the card line.
    assert "Credit card bill" not in client.get("/playground?from=2027-03").get_data(as_text=True)


def test_max_budget_shows_committed_card_items(client):
    post(client, "/categories", {"name": "Unexpected", "type": "expense"})
    unexp, salary = cat_id(client, "Unexpected"), cat_id(client, "Salary", "income")
    post(client, "/periods", {"start_date": "2026-11-26", "end_date": "2026-12-25"})
    with client.db() as conn:
        pid = db.periods(conn)[0]["id"]
    post(client, "/budgets", {"period_id": pid, f"budget_{salary}": "4.000.000"})
    post(client, "/transactions", {"type": "expense", "date": "2026-11-30", "amount": "3.000.000", "category_id": unexp})
    post(client, "/transactions", {"type": "expense", "date": "2026-12-01", "amount": "2.000.000", "category_id": unexp,
                                   "payment": "card"})
    page = client.get(f"/budgets?period={pid}").get_data(as_text=True)
    assert "Committed on card (awaiting bill) Rp 2,000,000" in page and "left after card -Rp 1,000,000" in page
    assert "Will be overspent once card bills are paid" in page


# ---------------------------------------------------------------- feature 013: pending card amounts

def _shop_013(client, fixed_today, today="2026-11-29"):
    """Shopping category, periods Nov (26 Oct–25 Nov), Dec (26 Nov–25 Dec), Jan; Shopping budget 700k in Jan."""
    fixed_today(today)
    post(client, "/categories", {"name": "Shopping", "type": "expense"})
    post(client, "/categories", {"name": "Cicilan", "type": "expense"})
    shop, cic = cat_id(client, "Shopping"), cat_id(client, "Cicilan")
    pids = _periods_010(client)
    dec, jan = pids["2026-11"], pids["2026-12"]
    post(client, "/budgets", {"period_id": jan, f"budget_{shop}": "700.000"})
    return shop, cic, dec, jan


def _row_013(page, name):
    page = page[page.find('id="dashboard-tree"'):]
    m = re.search(r">" + re.escape(name) + r"</(?:a|span)>.*?<!--/row-->", page, re.S)
    return m.group(0) if m else ""


def test_owner_example_pending_in_billing_period(client, fixed_today):
    shop, _, dec, jan = _shop_013(client, fixed_today)
    post(client, "/transactions", {"type": "expense", "date": "2026-11-29", "amount": "300.000", "note": "Perfume",
                                   "category_id": shop, "payment": "card", "card_billing": "next"})
    page = client.get(f"/?period={jan}").get_data(as_text=True)
    row = _row_013(page, "Shopping")
    assert "+ Rp 300,000 pending on card" in row and "Rp 400,000" in row and "Rp 700,000" in row
    assert "bar-pending" in row and "(incl. card)" in row
    assert "Pending on card this period: <b>Rp 300,000</b>" in page
    assert _spent(client, jan, "Shopping") == "Rp 0"
    # The purchase month shows nothing pending for it; expense totals are unchanged.
    dec_page = client.get(f"/?period={dec}").get_data(as_text=True)
    assert "pending on card" not in _row_013(dec_page, "Shopping")
    assert 'stat-value">Rp 0<' in dec_page
    # The budget itself is not raised.
    assert "planned =" not in client.get(f"/budgets?period={jan}").get_data(as_text=True)


def test_this_period_card_purchase_is_pending_now(client, fixed_today):
    shop, _, dec, _ = _shop_013(client, fixed_today)
    post(client, "/budgets", {"period_id": dec, f"budget_{shop}": "1.000.000"})
    post(client, "/transactions", {"type": "expense", "date": "2026-11-29", "amount": "250.000",
                                   "category_id": shop, "payment": "card"})
    row = _row_013(client.get(f"/?period={dec}").get_data(as_text=True), "Shopping")
    assert "+ Rp 250,000 pending on card" in row and "Rp 750,000" in row


def test_partial_and_full_bill_payment_keep_left(client, fixed_today):
    shop, cic, _, jan = _shop_013(client, fixed_today)
    post(client, "/transactions", {"type": "expense", "date": "2026-11-29", "amount": "300.000", "note": "Perfume",
                                   "category_id": shop, "payment": "card", "card_billing": "next"})
    fixed_today("2027-01-05")  # in the Jan period now
    post(client, "/transactions", {"type": "expense", "date": "2027-01-05", "amount": "100.000",
                                   "category_id": cic, "payment": "bill"})
    row = _row_013(client.get(f"/?period={jan}").get_data(as_text=True), "Shopping")
    assert "+ Rp 200,000 pending on card" in row and "Rp 400,000" in row
    assert _spent(client, jan, "Shopping") == "Rp 100,000"
    post(client, "/transactions", {"type": "expense", "date": "2027-01-06", "amount": "200.000",
                                   "category_id": cic, "payment": "bill"})
    row = _row_013(client.get(f"/?period={jan}").get_data(as_text=True), "Shopping")
    assert "pending on card" not in row and "Rp 400,000" in row
    assert _spent(client, jan, "Shopping") == "Rp 300,000"


def test_alerts_include_pending_and_do_not_repeat(client, fixed_today):
    shop, cic, dec, _ = _shop_013(client, fixed_today)
    post(client, "/budgets", {"period_id": dec, f"budget_{shop}": "700.000"})
    r = post(client, "/transactions", {"type": "expense", "date": "2026-11-29", "amount": "600.000",
                                       "category_id": shop, "payment": "card"}, follow_redirects=True)
    text = r.get_data(as_text=True)
    assert "Heads up: Shopping has reached 86% of its budget" in text
    assert "including Rp 600,000 pending on card" in text
    assert "Warning · 86% (incl. card)" in client.get(f"/?period={dec}").get_data(as_text=True)
    # Paying the bill moves pending to spent: same level, no second popup.
    r = post(client, "/transactions", {"type": "expense", "date": "2026-11-30", "amount": "600.000",
                                       "category_id": cic, "payment": "bill"}, follow_redirects=True)
    assert "Heads up: Shopping" not in r.get_data(as_text=True)
    page = client.get(f"/?period={dec}").get_data(as_text=True)
    assert "Warning · 86%</span>" in page and "(incl. card)" not in _row_013(page, "Shopping")
    r = post(client, "/transactions", {"type": "expense", "date": "2026-11-30", "amount": "200.000",
                                       "category_id": shop, "payment": "card"}, follow_redirects=True)
    text = r.get_data(as_text=True)
    assert "Budget exceeded: Shopping has used Rp 800,000" in text and "including Rp 200,000 pending on card" in text
    assert "Rp 100,000 over" in _row_013(client.get(f"/?period={dec}").get_data(as_text=True), "Shopping")


def test_unpaid_item_carries_to_current_period(client, fixed_today):
    shop, cic, dec, jan = _shop_013(client, fixed_today)
    post(client, "/transactions", {"type": "expense", "date": "2026-11-28", "amount": "300.000", "note": "Perfume",
                                   "category_id": shop, "payment": "card"})   # billed Dec, this period
    fixed_today("2027-01-05")
    page = client.get(f"/?period={jan}").get_data(as_text=True)
    assert "+ Rp 300,000 pending on card" in _row_013(page, "Shopping") and "carried from Dec 2026" in page
    dec_page = client.get(f"/?period={dec}").get_data(as_text=True)
    assert "pending on card" not in _row_013(dec_page, "Shopping")
    assert "Card items not paid in this period (1)" in dec_page and "Rp 300,000 not paid in this period" in dec_page
    post(client, "/transactions", {"type": "expense", "date": "2027-01-06", "amount": "300.000",
                                   "category_id": cic, "payment": "bill"})
    page = client.get(f"/?period={jan}").get_data(as_text=True)
    assert "carried from Dec 2026" not in page and _spent(client, jan, "Shopping") == "Rp 300,000"


def test_max_budget_committed_equals_pending(client, fixed_today):
    shop, _, _, jan = _shop_013(client, fixed_today)
    salary = cat_id(client, "Salary", "income")
    post(client, "/budgets", {"period_id": jan, f"budget_{salary}": "1.000.000"})
    post(client, "/transactions", {"type": "expense", "date": "2026-11-29", "amount": "300.000",
                                   "category_id": shop, "payment": "card", "card_billing": "next"})
    page = client.get(f"/budgets?period={jan}").get_data(as_text=True)
    assert "Committed on card (awaiting bill) Rp 300,000" in page and "left after card Rp 700,000" in page


# ---------------------------------------------------------------- 014: sidebar, theme, settings

def test_sidebar_has_icons_groups_and_settings(client):
    html = client.get("/").get_data(as_text=True)
    assert 'class="side"' in html and 'aria-label="Main menu"' in html
    for label in ("Dashboard", "Transactions", "Budgets", "Playground", "Import", "Periods", "Categories", "Settings"):
        assert f'<span class="lbl">{label}</span>' in html
    assert ">Manage<" in html and html.count('class="ic') >= 9
    assert 'aria-current="page"' in html and "data-collapse-nav" in html
    assert 'href="#top"' in html and 'href="#bottom"' in html and 'id="bottom"' in html


def test_theme_and_menu_preferences_are_cookies(client):
    html = client.get("/").get_data(as_text=True)
    assert "data-theme=" not in html.split("<head>")[0]  # system: no attribute
    r = post(client, "/ui", {"theme": "dark", "next": "/budgets"})
    assert r.status_code == 302 and r.headers["Location"].endswith("/budgets")
    assert "ui_theme=dark" in r.headers.get("Set-Cookie", "")
    html = client.get("/").get_data(as_text=True)
    assert '<html lang="en" data-theme="dark">' in html
    post(client, "/ui", {"collapsed": "1"})
    assert 'class="nav-collapsed' in client.get("/").get_data(as_text=True)
    post(client, "/ui", {"collapsed": "0", "theme": "bogus"})
    html = client.get("/").get_data(as_text=True)
    assert 'class="nav-collapsed' not in html and 'data-theme="dark"' in html
    r = post(client, "/ui", {"theme": "light", "next": "//evil.example"})
    assert r.headers["Location"].endswith("/")
    r = client.post("/ui", data={"theme": "system", "csrf_token": client.csrf}, headers={"X-Requested-With": "fetch"})
    assert r.status_code == 204


def test_settings_tabs_and_profile(client):
    page = client.get("/settings").get_data(as_text=True)
    assert "Profile &amp; account" in page and "Appearance" in page and 'href="/rules"' in page
    r = post(client, "/settings/profile", {"display_name": "  Andi   W "}, follow_redirects=True)
    assert b"Profile saved." in r.data
    html = client.get("/").get_data(as_text=True)
    assert '<span class="lbl">Andi W</span>' in html and ">A</span>" in html
    r = post(client, "/settings/profile", {"display_name": "x" * 41}, follow_redirects=True)
    assert b"at most 40 characters" in r.data
    page = client.get("/settings/appearance").get_data(as_text=True)
    assert 'name="theme" value="dark"' in page and "Hide the menu" in page
    rules = client.get("/rules").get_data(as_text=True)
    assert "Settings" in rules and 'class="tab on" href="/rules"' in rules


def test_dashboard_attention_recent_and_charts_toggle(client):
    food = cat_id(client, "Food")
    post(client, "/periods", {"start_date": "2026-06-01", "end_date": "2026-06-30"})
    with client.db() as conn:
        pid = db.periods(conn)[0]["id"]
    post(client, "/budgets", {"period_id": pid, f"budget_{food}": "100.000"})
    post(client, "/transactions", {"type": "expense", "date": "2026-06-05", "amount": "95.000", "category_id": food,
                                   "note": "Groceries"})
    html = client.get(f"/?period={pid}").get_data(as_text=True)
    assert "1 thing needs attention." in html and "Food</a> has used 95% of its budget." in html
    assert "Recent transactions" in html and "Groceries" in html
    assert 'class="card charts-toggle"' in html
    assert 'class="nav-count"' not in html  # warning only, nothing over budget
    post(client, "/transactions", {"type": "expense", "date": "2026-06-06", "amount": "10.000", "category_id": food})
    assert '<span class="nav-count" title="1 over budget">1</span>' in client.get(f"/?period={pid}").get_data(as_text=True)


# ---------------------------------------------------------------- 015: clear budgets

def _budgets_015(client):
    food, salary = cat_id(client, "Food"), cat_id(client, "Salary", "income")
    nov = _period(client, "2026-10-26")
    dec = _period(client, "2026-11-26")
    for pid in (nov, dec):
        post(client, "/budgets", {"period_id": pid, f"budget_{food}": "2.500.000", f"budget_{salary}": "10.000.000",
                                  f"default_{food}": "2.000.000"})
    return food, salary, nov, dec


def _rows_015(client, pid):
    with client.db() as conn:
        return dict(conn.execute("SELECT category_id, amount FROM budgets WHERE period_id = ?", (pid,)).fetchall())


def _defaults_015(client):
    with client.db() as conn:
        return dict(conn.execute("SELECT category_id, amount FROM default_budgets").fetchall())


def test_clear_budgets_selected_period_only_and_undo(client):
    food, salary, nov, dec = _budgets_015(client)
    page = client.get(f"/budgets?period={dec}").get_data(as_text=True)
    assert "Clear budgets for" in page and "(1 set)" in page and 'data-clear-input' in page
    r = post(client, "/budgets/clear", {"period_id": dec, "expense": "1", "income": "1"}, follow_redirects=True)
    text = r.get_data(as_text=True)
    assert "Cleared 2 budgets for" in text and ">Undo</button>" in text
    assert _rows_015(client, dec) == {}
    assert _rows_015(client, nov) == {food: 250_000_000, salary: 1_000_000_000}   # other period untouched
    assert _defaults_015(client) == {food: 200_000_000}                            # defaults untouched
    r = post(client, "/budgets/clear/undo", follow_redirects=True)
    assert "Restored 2 budgets." in r.get_data(as_text=True)
    assert _rows_015(client, dec) == {food: 250_000_000, salary: 1_000_000_000}
    # Undo only once.
    assert "nothing to undo" in post(client, "/budgets/clear/undo", follow_redirects=True).get_data(as_text=True)


def test_clear_expense_only_keeps_income_and_can_clear_defaults(client):
    food, salary, _, dec = _budgets_015(client)
    post(client, "/budgets/clear", {"period_id": dec, "expense": "1"})
    assert _rows_015(client, dec) == {salary: 1_000_000_000}
    post(client, "/budgets/clear", {"period_id": dec, "income": "1", "defaults": "1"})
    assert _rows_015(client, dec) == {} and _defaults_015(client) == {}
    post(client, "/budgets/clear/undo")
    assert _rows_015(client, dec) == {salary: 1_000_000_000} and _defaults_015(client) == {food: 200_000_000}


def test_saving_budgets_drops_the_undo(client):
    food, _, _, dec = _budgets_015(client)
    post(client, "/budgets/clear", {"period_id": dec, "expense": "1", "income": "1"})
    post(client, "/budgets", {"period_id": dec, f"budget_{food}": "100.000"})
    assert ">Undo</button>" not in client.get(f"/budgets?period={dec}").get_data(as_text=True)
    post(client, "/budgets/clear/undo")
    assert _rows_015(client, dec) == {food: 10_000_000}       # new input not overwritten


def test_clear_with_nothing_to_clear(client):
    dec = _period(client, "2026-11-26")
    page = client.get(f"/budgets?period={dec}").get_data(as_text=True)
    assert 'disabled title="No budgets to clear"' in page
    r = post(client, "/budgets/clear", {"period_id": dec, "expense": "1"}, follow_redirects=True)
    assert "Nothing to clear." in r.get_data(as_text=True)
    assert client.post("/budgets/clear", data={"period_id": dec, "expense": "1"}).status_code == 400   # CSRF


# ---------------------------------------------------------------- 016: paid for friends

from html import unescape
from budgeting.app import period_list, period_summary


def _t(r):
    return unescape(r.get_data(as_text=True))


def _sum016(client, pid):
    with client.db() as conn:
        p = next(x for x in period_list(conn) if x["id"] == pid)
        return period_summary(conn, p)


def _row016(s, name):
    return next((r for r in s["rows"] if r["name"] == name), None)


def _netflix016(client, fixed_today, card=True, today="2026-12-20"):
    """Netflix 186,000 on 1 Dec (Dec period = 26 Nov-25 Dec), shared equally with 4 friends."""
    fixed_today(today)
    pids = _periods_010(client)
    dec, jan = pids["2026-11"], pids["2026-12"]
    ent = cat_id(client, "Entertainment")
    post(client, "/transactions", dict({"type": "expense", "date": "2026-12-01", "amount": "186.000", "category_id": ent,
                                        "note": "Netflix"}, **({"payment": "card"} if card else {})))
    [tx] = [t for t in tx_rows(client) if t["note"] == "Netflix"]
    form = {"my_amount": "37.200", "my_category": ent, "friend_name": ["Andi", "Budi", "Citra", "Dewi"],
            "friend_amount": ["37.200"] * 4}
    r = post(client, f"/transactions/{tx['id']}/share", form, follow_redirects=True)
    assert "They owe you Rp 148,800 in total." in _t(r)
    return dec, jan, ent


def _income016(client, d, amount, note):
    post(client, "/transactions", {"type": "income", "date": d, "amount": amount,
                                   "category_id": cat_id(client, "Other Income", "income"), "note": note})
    with client.db() as conn:
        return conn.execute("SELECT id FROM transactions WHERE note = ?", (note,)).fetchone()[0]


def test_share_netflix_keeps_card_and_bill_total(client, fixed_today):
    dec, _, ent = _netflix016(client, fixed_today)
    rows = [t for t in tx_rows(client) if t["note"].startswith("Netflix")]
    assert sorted(t["amount"] for t in rows) == [3_720_000] * 5 and all(t["paid_by_card"] for t in rows)
    with client.db() as conn:
        assert [s["person"] for s in db.all_shares(conn)] == ["Andi", "Budi", "Citra", "Dewi"]
        paid_cat = db.friends_paid_category_id(conn)
    assert sum(t["category_id"] == paid_cat for t in rows) == 4
    # Pending on card: 37,200 in Entertainment, 148,800 in Paid for friends.
    s = _sum016(client, dec)
    assert _row016(s, "Entertainment")["pending"] == 3_720_000 and _row016(s, "Paid for friends")["pending"] == 14_880_000
    # The card bill payment still pays the full 186,000.
    cic = cat_id(client, "Other Expense")
    post(client, "/transactions", {"type": "expense", "date": "2026-12-15", "amount": "186.000", "category_id": cic,
                                   "payment": "bill"})
    s = _sum016(client, dec)
    assert _row016(s, "Entertainment")["spent"] == 3_720_000 and _row016(s, "Paid for friends")["spent"] == 14_880_000
    assert _row016(s, "Other Expense")["spent"] == 0
    page = _t(client.get("/transactions?view=all"))
    assert "owed by Andi · open" in page and "Share with friends…" in page


def test_share_validation(client, fixed_today):
    fixed_today("2026-12-20")
    ent = cat_id(client, "Entertainment")
    post(client, "/transactions", {"type": "expense", "date": "2026-12-01", "amount": "100.000", "category_id": ent, "note": "Dinner"})
    [tx] = tx_rows(client)
    r = post(client, f"/transactions/{tx['id']}/share", {"my_amount": "50.000", "my_category": ent,
                                                       "friend_name": ["Andi"], "friend_amount": ["40.000"]}, follow_redirects=True)
    assert "Shares add up to Rp 90,000, the total is Rp 100,000." in _t(r)
    r = post(client, f"/transactions/{tx['id']}/share", {"my_amount": "", "my_category": ent,
                                                       "friend_name": ["Andi", "andi"], "friend_amount": ["50.000", "50.000"]},
             follow_redirects=True)
    assert "is listed twice" in _t(r)
    assert len(tx_rows(client)) == 1
    # Unequal shares with no share for me.
    post(client, f"/transactions/{tx['id']}/share", {"my_amount": "", "my_category": ent,
                                                   "friend_name": ["Andi", "Budi"], "friend_amount": ["60.000", "40.000"]})
    assert sorted(t["amount"] for t in tx_rows(client)) == [4_000_000, 6_000_000]
    share_tx = tx_rows(client)[0]["id"]
    # A share can't be shared again or split.
    assert "already a friend" in _t(post(client, f"/transactions/{share_tx}/share", {}, follow_redirects=True))
    assert "can't be split" in _t(client.get(f"/transactions/{share_tx}/split", follow_redirects=True))


def test_repayments_cancel_paid_for_friends_not_income(client, fixed_today):
    dec, jan, _ = _netflix016(client, fixed_today, card=False)
    before = _sum016(client, dec)
    assert _row016(before, "Paid for friends")["spent"] == 14_880_000
    # Andi's transfer is imported/typed as normal income, then linked.
    t1 = _income016(client, "2026-12-03", "37.200", "BI-FAST ANDI")
    r = post(client, f"/transactions/{t1}/repayment", {"person": "Andi"}, follow_redirects=True)
    assert "Linked Rp 37,200 as Andi's repayment." in _t(r)
    # Budi and Citra via Record repayment; Dewi pays more than she owes by transfer.
    post(client, "/owed/repay", {"person": "Budi", "date": "2026-12-04", "amount": "37.200"})
    post(client, "/owed/repay", {"person": "Citra", "date": "2026-12-05", "amount": "37.200"})
    t4 = _income016(client, "2026-12-06", "50.000", "TRF DEWI")
    r = post(client, f"/transactions/{t4}/repayment", {"person": "Dewi"}, follow_redirects=True)
    assert "The other Rp 12,800 stays as income." in _t(r)
    s = _sum016(client, dec)
    assert _row016(s, "Paid for friends")["spent"] == 0
    assert s["income"] == before["income"] + 1_280_000            # only Dewi's extra 12,800 is income
    assert s["expense"] == before["expense"] - 14_880_000
    page = _t(client.get("/owed"))
    assert "Friends owe you" in page and "all paid ✓" in page
    # Unlink puts Andi back as owing, and his transfer counts as income again.
    post(client, f"/transactions/{t1}/unlink-repayment")
    s = _sum016(client, dec)
    assert _row016(s, "Paid for friends")["spent"] == 3_720_000 and s["income"] == before["income"] + 1_280_000 + 3_720_000


def test_late_repayment_lowers_original_period(client, fixed_today):
    dec, jan, _ = _netflix016(client, fixed_today, card=False, today="2027-01-05")
    jan_before = _sum016(client, jan)
    r = post(client, "/owed/repay", {"person": "Andi", "date": "2027-01-03", "amount": "37.200"}, follow_redirects=True)
    assert "Andi is all paid up." in _t(r)
    assert _row016(_sum016(client, dec), "Paid for friends")["spent"] == 11_160_000
    jan_after = _sum016(client, jan)
    assert (jan_after["income"], jan_after["expense"]) == (jan_before["income"], jan_before["expense"])
    # More than owed is refused; partial is fine.
    r = post(client, "/owed/repay", {"person": "Budi", "date": "2027-01-03", "amount": "50.000"}, follow_redirects=True)
    assert "Budi owes Rp 37,200; this is Rp 50,000." in _t(r)
    r = post(client, "/owed/repay", {"person": "Budi", "date": "2027-01-03", "amount": "20.000"}, follow_redirects=True)
    assert "They still owe Rp 17,200." in _t(r)


def test_repaid_before_card_bill_lowers_pending(client, fixed_today):
    dec, _, _ = _netflix016(client, fixed_today)
    post(client, "/owed/repay", {"person": "Andi", "date": "2026-12-03", "amount": "37.200"})
    s = _sum016(client, dec)
    assert _row016(s, "Paid for friends")["pending"] == 11_160_000 and _row016(s, "Paid for friends")["spent"] == 0
    assert s["income"] == 0


def test_forgive_owed_page_nav_dashboard(client, fixed_today):
    dec, _, _ = _netflix016(client, fixed_today, card=False)
    html = _t(client.get("/"))
    assert "Friends owe you Rp 148,800" in html and 'title="4 shared purchase(s) still owed">4<' in html
    with client.db() as conn:
        andi = next(s for s in db.all_shares(conn) if s["person"] == "Andi")
    post(client, f"/shares/{andi['id']}/forgive", {"on": "1"})
    page = _t(client.get("/owed"))
    assert "forgiven" in page and "Rp 111,600" in page
    assert _row016(_sum016(client, dec), "Paid for friends")["spent"] == 14_880_000   # forgiven stays my expense
    post(client, f"/shares/{andi['id']}/forgive", {"on": "0"})
    assert "Rp 148,800" in _t(client.get("/owed"))
    # Deleting a share removes it from what is owed.
    post(client, f"/transactions/{andi['tx_id']}/delete")
    assert "Rp 111,600" in _t(client.get("/owed"))
    assert client.post(f"/shares/{andi['id']}/forgive", data={"on": "1"}).status_code == 400   # CSRF
