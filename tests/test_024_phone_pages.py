"""024: phone item pages: transaction page, Filters page."""
import re

import pytest

from budgeting import db
from budgeting.app import create_app


@pytest.fixture
def ctx(tmp_path):
    path = str(tmp_path / "b.db")
    app = create_app(path)
    app.config["TESTING"] = True
    c = app.test_client()
    with c.session_transaction() as s:
        s["csrf"] = "t"
    c.post("/periods", data={"start_date": "2026-11-26", "csrf_token": "t"})
    with db.connect(path) as conn:
        cats = {r[1]: r[0] for r in conn.execute("SELECT id, name FROM categories")}
    for d, note in (("2026-11-27", "kopi"), ("2026-11-28", "bensin")):
        c.post("/transactions", data={"type": "expense", "date": d, "amount": "25000", "category_id": cats["Food"],
                                      "note": note, "csrf_token": "t"})
    with db.connect(path) as conn:
        ids = [r[0] for r in conn.execute("SELECT id FROM transactions ORDER BY date")]
    return c, ids


def test_row_links_to_transaction_page_with_actions(ctx):
    c, ids = ctx
    html = c.get("/transactions").get_data(as_text=True)
    m = re.search(r'id="row-%d"[^>]*data-phone-href="([^"]+)"' % ids[0], html)
    assert m
    page = c.get(m.group(1).replace("&amp;", "&")).get_data(as_text=True)
    assert "Rp 25,000" in page and "<dt>Category</dt><dd>Food</dd>" in page and "<dt>Account</dt><dd>Manual</dd>" in page
    for action in ("Edit", "Split", "Share with friends", "Delete"):
        assert action in page
    assert f'#row-{ids[0]}' in page  # back and actions return to the row (020)


def test_unknown_transaction_404(ctx):
    c, ids = ctx
    assert c.get("/transactions/99999").status_code == 404


def test_filters_page_keeps_current_filters(ctx):
    c, ids = ctx
    html = c.get("/transactions?q=kopi&type=expense&sort=amount&dir=asc").get_data(as_text=True)
    assert "Filters · 1" in html and 'href="/transactions/filters?' in html
    page = c.get("/transactions/filters?q=kopi&type=expense&sort=amount&dir=asc").get_data(as_text=True)
    assert 'name="q" value="kopi"' in page and 'name="type" value="expense"' in page
    assert re.search(r'value="amount" data-dir="asc" selected', page)
    assert 'action="/transactions"' in page


def test_playground_item_and_add_pages(ctx):
    c, ids = ctx
    import re as _re
    from budgeting import db as _db
    c.post("/playground/items", data={"first_month": "2027-02", "months": "3", "category_id": 1, "amount": "600000",
                                      "note": "Laptop", "from": "2026-12", "csrf_token": "t"})
    html = c.get("/playground?from=2026-12").get_data(as_text=True)
    m = _re.search(r'data-phone-href="(/playground/items/\d+[^"]*)"', html)
    assert m and 'pg-month pg-empty' in html and "/playground/add?month=" in html
    page = c.get(m.group(1).replace("&amp;", "&")).get_data(as_text=True)
    assert 'value="Laptop"' in page and "Delete" in page and "Make it a draft" in page
    add = c.get("/playground/add?month=2027-05").get_data(as_text=True)
    assert 'value="2027-05"' in add and 'action="/playground/items"' in add


def test_dashboard_rows_open_pages(ctx):
    c, ids = ctx
    html = c.get("/").get_data(as_text=True)
    assert f'data-phone-href="/transactions/{ids[1]}?next=' in html
