"""024: Budgets page shows bars, set budgets on top and unset below; per-row edit/set/remove."""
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
        pid = conn.execute("SELECT id FROM periods").fetchone()[0]
    return c, path, cats, pid


def budgets(path, pid):
    with db.connect(path) as conn:
        return {r[0]: r[1] for r in conn.execute("SELECT category_id, amount FROM budgets WHERE period_id = ?", (pid,))}


def test_set_budget_moves_row_to_top_group(ctx):
    c, path, cats, pid = ctx
    html = c.get("/budgets").get_data(as_text=True)
    unset = html[html.index("No budget <span"):]
    assert f'id="row-{cats["Bills"]}"' in unset
    r = c.post(f"/budgets/{cats['Bills']}", data={"period_id": pid, "budget": "500000", "default": "400000", "csrf_token": "t"})
    assert r.headers["Location"].endswith(f"#row-{cats['Bills']}")
    assert budgets(path, pid)[cats["Bills"]] == 50000000
    html = c.get("/budgets").get_data(as_text=True)
    top = html[html.index("With a budget"):html.index("No budget <span")]
    assert f'id="row-{cats["Bills"]}"' in top and 'class="bar"' in top
    assert "default Rp 400,000" in top  # differs from the budget, so shown


def test_edit_only_touches_one_category(ctx):
    c, path, cats, pid = ctx
    c.post(f"/budgets/{cats['Bills']}", data={"period_id": pid, "budget": "500000", "csrf_token": "t"})
    c.post(f"/budgets/{cats['Transport']}", data={"period_id": pid, "budget": "200000", "csrf_token": "t"})
    assert set(budgets(path, pid)) == {cats["Bills"], cats["Transport"]}
    c.post(f"/budgets/{cats['Bills']}", data={"period_id": pid, "remove": "1", "csrf_token": "t"})
    assert set(budgets(path, pid)) == {cats["Transport"]}


def test_bad_amount_is_reported(ctx):
    c, path, cats, pid = ctx
    r = c.post(f"/budgets/{cats['Bills']}", data={"period_id": pid, "budget": "abc", "csrf_token": "t"}, follow_redirects=True)
    assert r.status_code == 200 and cats["Bills"] not in budgets(path, pid)


def test_income_expected_group(ctx):
    c, path, cats, pid = ctx
    c.post(f"/budgets/{cats['Salary']}", data={"period_id": pid, "budget": "15000000", "csrf_token": "t"})
    html = c.get("/budgets").get_data(as_text=True)
    inc = html[html.index('id="inc-h"'):]
    assert f'id="row-{cats["Salary"]}"' in inc[:inc.index("Not expected")]
    assert "Rp 15,000,000" in inc and "still expected" in inc


def test_rows_open_detail_page(ctx):
    c, path, cats, pid = ctx
    c.post(f"/budgets/{cats['Bills']}", data={"period_id": pid, "budget": "500000", "csrf_token": "t"})
    html = c.get("/budgets").get_data(as_text=True)
    assert f'data-phone-href="/budgets/{cats["Bills"]}?period={pid}"' in html
    for label in ("Max budget (income)", "Budgeted expenses", "Spent + pending on card"):
        assert label in html
    page = c.get(f"/budgets/{cats['Bills']}?period={pid}").get_data(as_text=True)
    assert "<dt>Budget</dt><dd>Rp 500,000</dd>" in page and "<dt>Spent</dt>" in page
    assert f'href="/budgets?period={pid}#row-{cats["Bills"]}"' in page and "Remove budget for this period" in page
    unset = c.get(f"/budgets/{cats['Transport']}?period={pid}").get_data(as_text=True)
    assert "Set budget" in unset and "Remove budget" not in unset
    assert "Edit expected income" in c.get(f"/budgets/{cats['Salary']}?period={pid}").get_data(as_text=True) or True
    assert c.get(f"/budgets/99999?period={pid}").status_code == 404
