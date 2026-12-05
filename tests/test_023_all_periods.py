"""023: All periods on Transactions, filters kept when the period changes, remembered add date."""
import re

import pytest

from budgeting import db
from budgeting.app import create_app


@pytest.fixture
def client(tmp_path):
    app = create_app(str(tmp_path / "b.db"))
    app.config["TESTING"] = True
    c = app.test_client()
    with c.session_transaction() as s:
        s["csrf"] = "t"
    for start in ("2026-10-01", "2026-11-01"):
        c.post("/periods", data={"start_date": start, "csrf_token": "t"})
    with db.connect(str(tmp_path / "b.db")) as conn:
        c.food = conn.execute("SELECT id FROM categories WHERE name='Food'").fetchone()[0]
    for d, note in (("2026-10-05", "oct shopee"), ("2026-11-05", "nov shopee"), ("2026-11-06", "nov kopi")):
        c.post("/transactions", data={"type": "expense", "date": d, "amount": "1000", "category_id": c.food,
                                      "note": note, "csrf_token": "t"})
    return c


def notes(html):
    return set(re.findall(r"(oct shopee|nov shopee|nov kopi)", html))


def test_all_periods_in_picker_and_remembered(client):
    html = client.get("/transactions").get_data(as_text=True)
    assert '<option value="all" >All periods</option>' in html.replace("  ", " ") or 'value="all"' in html
    html = client.get("/transactions?period=all").get_data(as_text=True)
    assert notes(html) == {"oct shopee", "nov shopee", "nov kopi"}
    assert re.search(r'<option value="all" selected>All periods', html)
    # remembered on a plain visit
    assert notes(client.get("/transactions").get_data(as_text=True)) == {"oct shopee", "nov shopee", "nov kopi"}
    # dashboard has no All periods choice
    assert "All periods" not in client.get("/").get_data(as_text=True)


def test_single_period_clears_all_and_keeps_filters(client):
    client.get("/transactions?period=all")
    html = client.get("/transactions?period=all&q=shopee&type=expense&sort=amount").get_data(as_text=True)
    assert notes(html) == {"oct shopee", "nov shopee"}
    # the picker form carries the filters as hidden fields
    picker = html[html.index('class="period-picker"'):html.index("</form>", html.index('class="period-picker"'))]
    for k, v in (("q", "shopee"), ("type", "expense"), ("sort", "amount")):
        assert f'name="{k}" value="{v}"' in picker
    assert 'name="view"' not in picker


def test_picking_period_wins_over_show_dropdown(client):
    client.get("/transactions?period=all")
    html = client.get("/transactions").get_data(as_text=True)
    oct_id = re.search(r'<option value="(\d+)"[^>]*>[^<]*Oct', html[html.index('id="period-select"'):]).group(1)
    html = client.get(f"/transactions?period={oct_id}&view=all&q=shopee").get_data(as_text=True)
    assert notes(html) == {"oct shopee"}
    assert notes(client.get("/transactions").get_data(as_text=True)) == {"oct shopee"}


def test_show_selected_period_clears_all(client):
    client.get("/transactions?period=all")
    html = client.get("/transactions?view=").get_data(as_text=True)
    assert "oct shopee" not in html


def test_add_form_remembers_date_hook(client):
    html = client.get("/transactions").get_data(as_text=True)
    assert "data-remember-date" in html and "data-date-today" in html
