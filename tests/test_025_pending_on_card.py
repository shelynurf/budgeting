"""025: card purchases billed in a period are listed there as "Pending on card"."""
import pytest

from budgeting import db
from budgeting.app import create_app


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    from datetime import date
    import budgeting.app as app_module
    monkeypatch.setattr(app_module, "today", lambda: date(2026, 12, 10))
    path = str(tmp_path / "b.db")
    app = create_app(path)
    app.config["TESTING"] = True
    c = app.test_client()
    with c.session_transaction() as s:
        s["csrf"] = "t"
    post = lambda url, data: c.post(url, data={**data, "csrf_token": "t"})
    post("/categories", {"name": "Subscriptions", "type": "expense"})
    post("/periods", {"start_date": "2026-10-26", "end_date": "2026-11-25", "name": "Nov 2026"})
    post("/periods", {"start_date": "2026-11-26", "name": "Dec 2026"})
    with db.connect(path) as conn:
        subs = conn.execute("SELECT id FROM categories WHERE name = 'Subscriptions'").fetchone()[0]
        pids = [r[0] for r in conn.execute("SELECT id FROM periods ORDER BY start_date")]
    post("/transactions", {"type": "expense", "date": "2026-11-10", "amount": "186000", "category_id": subs,
                           "note": "Netflix", "payment": "card", "card_billing": "next"})
    post("/transactions", {"type": "expense", "date": "2026-11-12", "amount": "50000", "category_id": subs,
                           "note": "Spotify", "payment": "card"})
    with db.connect(path) as conn:
        ids = {r[1]: r[0] for r in conn.execute("SELECT id, note FROM transactions")}
    ids["cat"] = subs
    return c, post, pids, ids


def test_pending_view_lists_items_billed_in_the_period(ctx):
    c, post, (nov, dec), ids = ctx
    html = c.get(f"/transactions?period={dec}&card=pending").get_data(as_text=True)
    assert f'id="row-{ids["Netflix"]}"' in html and "bought 10 Nov 2026" in html
    assert "unpaid" in html
    # Spotify was billed in November and is still unpaid: leftover carried into the current period (030).
    assert f'id="row-{ids["Spotify"]}"' in html and "From Nov 2026" in html
    assert "Pending on card · 2 · Rp 236,000" in html
    # November's view lists only Spotify (billed there), not Netflix.
    nov_html = c.get(f"/transactions?period={nov}&card=pending").get_data(as_text=True)
    assert f'id="row-{ids["Spotify"]}"' in nov_html and f'id="row-{ids["Netflix"]}"' not in nov_html


def test_pointer_line_and_paid_items_stay_with_paid_date(ctx):
    c, post, (nov, dec), ids = ctx
    html = c.get(f"/transactions?period={dec}").get_data(as_text=True)
    assert "pending on card on this period&#39;s bill" in html or "pending on card on this period's bill" in html
    assert "See them" in html
    r = post("/transactions", {"type": "expense", "date": "2026-12-05", "amount": "236000",
                               "category_id": ids["cat"], "note": "Bayar kartu", "payment": "bill"})
    assert r.status_code == 302
    html = c.get(f"/transactions?period={dec}&card=pending").get_data(as_text=True)
    assert html.count("paid on 05 Dec 2026") == 2  # Netflix (December) and Spotify (November leftover)
    # Spotify was billed in November: it stays there, paid on the December date.
    nov_html = c.get(f"/transactions?period={nov}&card=pending").get_data(as_text=True)
    assert "paid later on 05 Dec 2026" in nov_html  # 030: unpaid at the end of November
    assert "On the card bill" in html  # nothing left pending
    assert "See them" not in c.get(f"/transactions?period={dec}").get_data(as_text=True)


def test_dashboard_card_links_to_pending_view(ctx):
    c, post, (nov, dec), ids = ctx
    html = c.get(f"/?period={dec}").get_data(as_text=True)
    assert f"/transactions?period={dec}&amp;card=pending" in html
