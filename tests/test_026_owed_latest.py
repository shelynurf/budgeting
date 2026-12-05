"""026: Owed to me shows the 3 latest purchases and repayments, with Show all, and links to transactions."""
import re

from budgeting import db
from test_app import _periods_010, _t, cat_id, client, fixed_today, post, tx_rows  # noqa: F401


def _shared(client, fixed_today, n=5):
    fixed_today("2026-12-20")
    _periods_010(client)
    ent = cat_id(client, "Entertainment")
    for i in range(n):
        post(client, "/transactions", {"type": "expense", "date": f"2026-12-0{i + 1}", "amount": "100.000",
                                        "category_id": ent, "note": f"Dinner {i + 1}"})
    for t in tx_rows(client):
        if t["note"].startswith("Dinner"):
            post(client, f"/transactions/{t['id']}/share", {"my_amount": "20.000", "my_category": ent,
                                                            "label": t["note"]})
    with client.db() as conn:
        return {s["name"]: s for s in db.all_shares(conn)}


def test_three_latest_open_purchases_then_show_all(client, fixed_today):
    shares = _shared(client, fixed_today)
    page = _t(client.get("/owed"))
    cards = re.findall(r'<section id="share-\d+" class="card owed-card[^"]*"( data-more hidden)?>.*?<h2><a[^>]*>([^<]+)</a></h2>', page, re.S)
    assert [name for hidden, name in cards if not hidden] == ["Dinner 5", "Dinner 4", "Dinner 3"]
    assert 'data-show-all="owed-open">Show all (5)' in page
    assert page.count("data-more hidden") == 2
    assert "Rp 400,000" in page  # the total counts every purchase
    assert "Show transactions" not in page
    # Each purchase links to its transaction row (all periods); phones open the transaction page.
    s = shares["Dinner 1"]
    assert f'href="/transactions?view=all#row-{s["tx_id"]}"' in page
    assert f'data-phone-href="/transactions/{s["tx_id"]}?next=/owed"' in page


def test_three_latest_repayments_and_links(client, fixed_today):
    shares = _shared(client, fixed_today, n=1)
    sid = shares["Dinner 1"]["id"]
    for d in range(1, 6):
        r = post(client, "/owed/repay", {"share_id": sid, "amount": "10.000", "date": f"2026-12-1{d}"})
    assert r.headers["Location"].endswith(f"/owed#share-{sid}")
    page = _t(client.get("/owed"))
    assert f'data-show-all="pays-{sid}">Show all 5 repayments' in page
    dates = re.findall(r"<li(?: data-more hidden)?><span><b>[^<]+</b> <span class=\"muted\">· <a[^>]*>([^<]+)</a>", page)
    assert dates[:3] == ["15 Dec 2026", "14 Dec 2026", "13 Dec 2026"]
    repay_ids = [t["id"] for t in tx_rows(client) if t["type"] == "income"]
    for tid in repay_ids:
        assert f"#row-{tid}" in page


def test_028_plus_button_and_repay_page(client, fixed_today):
    shares = _shared(client, fixed_today, n=1)
    sid = shares["Dinner 1"]["id"]
    page = _t(client.get("/owed"))
    assert f'data-open-details="repay-{sid}"' in page and f'href="/owed/{sid}/repay"' in page
    assert f'<details class="repay-box" id="repay-{sid}">' in page  # closed until + is pressed
    phone = _t(client.get(f"/owed/{sid}/repay"))
    assert 'name="page" value="1"' in phone and "Dinner 1" in phone
    r = post(client, "/owed/repay", {"share_id": sid, "amount": "999.000", "date": "2026-12-11"})
    assert r.headers["Location"].endswith(f"/owed?repay={sid}#share-{sid}")
    assert f'id="repay-{sid}" open' in _t(client.get(f"/owed?repay={sid}"))
    r = post(client, "/owed/repay", {"share_id": sid, "amount": "999.000", "date": "2026-12-11", "page": "1"})
    assert r.headers["Location"].endswith(f"/owed/{sid}/repay")
