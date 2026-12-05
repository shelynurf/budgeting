"""030: the card bill check on Transactions › Pending on card for one period."""
import pytest

from budgeting import db
from budgeting.app import create_app


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    from datetime import date
    import budgeting.app as app_module
    monkeypatch.setattr(app_module, "today", lambda: date(2026, 12, 20))
    path = str(tmp_path / "b.db")
    app = create_app(path)
    app.config["TESTING"] = True
    c = app.test_client()
    with c.session_transaction() as s:
        s["csrf"] = "t"
    post = lambda url, data: c.post(url, data={**data, "csrf_token": "t"})
    post("/categories", {"name": "Subscriptions", "type": "expense"})
    post("/periods", {"start_date": "2026-10-26", "end_date": "2026-11-25"})
    post("/periods", {"start_date": "2026-11-26"})
    with db.connect(path) as conn:
        subs = conn.execute("SELECT id FROM categories WHERE name = 'Subscriptions'").fetchone()[0]
        nov, dec = [r[0] for r in conn.execute("SELECT id FROM periods ORDER BY start_date")]
    add = lambda d, amt, note, pay: post("/transactions", {"type": "expense", "date": d, "amount": amt,
                                                          "category_id": subs, "note": note, "payment": pay})
    add("2026-11-01", "300000", "Shoes", "card")
    add("2026-11-03", "100000", "Pizza", "card")
    add("2026-11-10", "300000", "Bayar kartu", "bill")       # pays Shoes; Pizza is left over
    add("2026-11-20", "50000", "Late buy", "card")           # bought after the last November payment
    add("2026-12-01", "70000", "Netflix", "card")
    add("2026-12-05", "100000", "Bayar kartu Des", "bill")   # pays Pizza (Nov leftover) first
    add("2026-11-15", "250000", "", "normal")
    with db.connect(path) as conn:
        conn.execute("UPDATE transactions SET description = 'TRSF KARTU KREDIT/PL BCA CARD' WHERE note = ''")
        conn.commit()
    return c, nov, dec


def test_november_summary_and_hints(ctx):
    c, nov, dec = ctx
    html = c.get(f"/transactions?period={nov}&card=pending").get_data(as_text=True)
    assert "Total bill" in html and "Rp 450,000" in html          # 300k + 100k + 50k
    assert "Rp 150,000" in html                                     # unpaid at the end of November
    assert "No leftover from earlier periods ✓" in html
    assert "Rp 300,000 for Nov 2026 items" in html
    assert "looks like a card bill payment but isn&#39;t marked" in html or "looks like a card bill payment but isn't marked" in html
    assert "Late buy was bought on 20 Nov 2026, after the last bill payment" in html
    assert "paid later on 05 Dec 2026" in html                      # Pizza


def test_december_shows_leftover_below(ctx):
    c, nov, dec = ctx
    html = c.get(f"/transactions?period={dec}&card=pending").get_data(as_text=True)
    assert html.index("This period&#39;s bill") < html.index("Leftover from earlier periods") \
        if "This period&#39;s bill" in html else html.index("This period's bill") < html.index("Leftover from earlier periods")
    assert "From Nov 2026" in html
    assert "Rp 100,000 for Nov 2026 items" in html
    assert "incl. Rp 150,000 leftover" in html                     # Pizza 100k + Late buy 50k


def test_029_same_month_wording(ctx):
    c, nov, dec = ctx
    html = c.get(f"/transactions?period={nov}").get_data(as_text=True)
    assert "Same month as the purchase</option>" in html and ">This period</option>" not in html
    assert '["2026-11-26", null, "Dec 2026"]' in html          # period months for the preview
    # Pizza was carried into December, but its plan still names November.
    assert "Card · same month (Nov 2026)" in c.get("/transactions?view=all").get_data(as_text=True)
