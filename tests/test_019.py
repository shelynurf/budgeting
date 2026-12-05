"""Feature 019: split a friend's transfer into several repayments; no 80% line on budget bars."""

from budgeting import db

from test_018 import _netflix018
from test_app import (_income016, _periods_010, _row016, _sum016, _t, cat_id, client, confirm, fixed_today,  # noqa: F401
                      post, review_data, tx_rows, upload)


def _two_shares(client, fixed_today):
    """Netflix: friends owe 148,800. Dinner (1 Dec): friends owe 62,800. Returns (dec period, netflix, dinner)."""
    dec, ent, tx = _netflix018(client, fixed_today, card=False)
    post(client, f"/transactions/{tx['id']}/share", {"my_amount": "37.200", "my_category": ent, "label": "Netflix"})
    food = cat_id(client, "Food")
    post(client, "/transactions", {"type": "expense", "date": "2026-12-01", "amount": "125.600", "category_id": food,
                                   "note": "Dinner"})
    [d] = [t for t in tx_rows(client) if t["note"] == "Dinner"]
    post(client, f"/transactions/{d['id']}/share", {"my_amount": "62.800", "my_category": food, "label": "Dinner"})
    with client.db() as conn:
        shares = {s["name"]: s for s in db.all_shares(conn)}
    return dec, shares["Netflix"], shares["Dinner"]


def _split(client, tx_id, parts, follow=True):
    other = cat_id(client, "Other Income", "income")
    form = {"part_amount": [p[0] for p in parts], "part_category": [other] * len(parts),
            "part_note": [""] * len(parts), "part_share": [p[1] or "" for p in parts],
            "part_from": [p[2] if len(p) > 2 else "" for p in parts]}
    return post(client, f"/transactions/{tx_id}/split", form, follow_redirects=follow)


def _owed(client):
    with client.db() as conn:
        return {s["name"]: s["owed"] for s in db.all_shares(conn)}


def _links(client):
    with client.db() as conn:
        return [dict(r) for r in conn.execute("SELECT share_id, tx_id, amount, from_name FROM repayments ORDER BY id")]


def test_split_page_offers_a_share_per_part(client, fixed_today):
    _, netflix, dinner = _two_shares(client, fixed_today)
    t = _income016(client, "2026-12-05", "100.000", "TRF ANDI")
    page = _t(client.get(f"/transactions/{t}/split"))
    assert page.count('name="part_share"') == 2 and "Not a repayment" in page
    assert "Netflix" in page and "Rp 148,800 left" in page and "Rp 62,800 left" in page
    assert 'name="part_from"' in page and "is linked to" not in page
    # An expense split has no picker.
    [d] = [x for x in tx_rows(client) if x["note"] == "Dinner"]
    assert 'name="part_share"' not in _t(client.get(f"/transactions/{d['id']}/split"))


def test_one_transfer_two_purchases(client, fixed_today):
    dec, netflix, dinner = _two_shares(client, fixed_today)
    before = _sum016(client, dec)
    t = _income016(client, "2026-12-05", "100.000", "TRF ANDI")
    r = _split(client, t, [("37.200", netflix["id"], "Andi"), ("62.800", dinner["id"], "Andi")])
    html = _t(r)
    assert "Split into 2 transactions. Linked Rp 37,200 to Netflix, Rp 62,800 to Dinner." in html
    assert _owed(client) == {"Netflix": 11_160_000, "Dinner": 0}
    parts = [x for x in tx_rows(client) if x["date"] == "2026-12-05"]
    with client.db() as conn:
        repaid = db.friends_repaid_category_id(conn)
    assert len(parts) == 2 and all(p["category_id"] == repaid and p["split_group"] for p in parts)
    s = _sum016(client, dec)
    assert s["income"] == before["income"]                         # no part of the transfer counts as income
    assert _row016(s, "Paid for friends")["spent"] == _row016(before, "Paid for friends")["spent"] - 10_000_000
    page = _t(client.get("/transactions?view=all"))
    assert page.count("repayment from Andi") == 2
    owed = _t(client.get("/owed"))
    assert "Rp 111,600 left" in owed and "all paid ✓" in owed


def test_two_parts_same_share_never_link_more_than_owed(client, fixed_today):
    _, netflix, dinner = _two_shares(client, fixed_today)
    t = _income016(client, "2026-12-05", "200.000", "TRF GROUP")
    r = _split(client, t, [("100.000", dinner["id"]), ("100.000", dinner["id"])])
    html = _t(r)
    assert "Linked Rp 62,800 to Dinner." in html and "had nothing left" in html
    assert _owed(client)["Dinner"] == 0 and sum(x["amount"] for x in _links(client)) == 6_280_000
    # Two parts that together fit both count.
    t2 = _income016(client, "2026-12-06", "100.000", "TRF BUDI")
    _split(client, t2, [("50.000", netflix["id"], "Budi"), ("50.000", netflix["id"], "Citra")])
    assert _owed(client)["Netflix"] == 4_880_000
    assert [x["from_name"] for x in _links(client)][-2:] == ["Budi", "Citra"]


def test_part_bigger_than_owed_rest_stays_income(client, fixed_today):
    _, netflix, dinner = _two_shares(client, fixed_today)
    t = _income016(client, "2026-12-05", "100.000", "TRF DEWI")
    html = _t(_split(client, t, [("80.000", dinner["id"]), ("20.000", None)]))
    assert "Linked Rp 62,800 to Dinner." in html and "The other Rp 17,200 stays as income." in html
    assert _owed(client)["Dinner"] == 0


def test_split_then_link_each_part_later(client, fixed_today):
    _, netflix, dinner = _two_shares(client, fixed_today)
    t = _income016(client, "2026-12-05", "100.000", "TRF ANDI")
    _split(client, t, [("37.200", None), ("62.800", None)])
    assert _links(client) == []
    p1, p2 = [x["id"] for x in tx_rows(client) if x["date"] == "2026-12-05"]
    post(client, f"/transactions/{p1}/repayment", {"share_id": netflix["id"]})
    post(client, f"/transactions/{p2}/repayment", {"share_id": dinner["id"]})
    assert _owed(client) == {"Netflix": 11_160_000, "Dinner": 0}


def test_split_an_already_linked_transfer(client, fixed_today):
    _, netflix, dinner = _two_shares(client, fixed_today)
    t = _income016(client, "2026-12-05", "100.000", "TRF ANDI")
    post(client, f"/transactions/{t}/repayment", {"share_id": dinner["id"]})       # 62,800 linked, 37,200 income
    assert _owed(client)["Dinner"] == 0
    lst = _t(client.get("/transactions?view=all"))
    assert f"/transactions/{t}/split" in lst                                       # Split now offered
    page = _t(client.get(f"/transactions/{t}/split"))
    assert "This transfer is linked to Dinner." in page and "Rp 62,800 left" in page
    # A bad pick changes nothing.
    r = _split(client, t, [("37.200", "999"), ("62.800", dinner["id"])])
    assert "nothing left to pay back" in _t(r)
    assert [x["tx_id"] for x in _links(client)] == [t] and _owed(client)["Dinner"] == 0
    # Relink per part.
    _split(client, t, [("37.200", netflix["id"]), ("62.800", dinner["id"])])
    assert sorted(x["amount"] for x in _links(client)) == [3_720_000, 6_280_000]
    assert _owed(client) == {"Netflix": 11_160_000, "Dinner": 0}


def test_unlink_or_delete_one_part_keeps_the_other(client, fixed_today):
    _, netflix, dinner = _two_shares(client, fixed_today)
    t = _income016(client, "2026-12-05", "100.000", "TRF ANDI")
    _split(client, t, [("37.200", netflix["id"]), ("62.800", dinner["id"])])
    p1, p2 = [x["id"] for x in tx_rows(client) if x["date"] == "2026-12-05"]
    post(client, f"/transactions/{p1}/unlink-repayment")
    assert _owed(client) == {"Netflix": 14_880_000, "Dinner": 0}
    post(client, f"/transactions/{p2}/delete")
    assert _owed(client) == {"Netflix": 14_880_000, "Dinner": 6_280_000}


def test_split_imported_transfer_reimports_as_saved(client, fixed_today):
    _, netflix, dinner = _two_shares(client, fixed_today)
    csv = "Tanggal,Keterangan,Debit,Kredit\n05/12/2026,TRF ANDI,,\"100,000.00\"\n"
    pid = upload(client, csv)
    rows = review_data(client, pid)["rows"]
    rows[0]["category_id"] = cat_id(client, "Other Income", "income")
    assert confirm(client, pid, rows).get_json()["ok"]
    [t] = [x for x in tx_rows(client) if x["date"] == "2026-12-05"]
    _split(client, t["id"], [("37.200", netflix["id"]), ("62.800", dinner["id"])])
    pid2 = upload(client, csv)
    rows2 = review_data(client, pid2)["rows"]
    # Same as any transaction split after import: "changed in app (split)", Keep by default, no duplicate.
    assert [(r["status"], r["diff"], r["action"]) for r in rows2] == [("out_of_sync", ["split"], "keep")]
    assert confirm(client, pid2, rows2).get_json()["ok"]
    assert len([x for x in tx_rows(client) if x["date"] == "2026-12-05"]) == 2
    assert _owed(client) == {"Netflix": 11_160_000, "Dinner": 0}


def test_share_transaction_still_cannot_be_split(client, fixed_today):
    _two_shares(client, fixed_today)
    with client.db() as conn:
        sid = conn.execute("SELECT tx_id FROM shares LIMIT 1").fetchone()[0]
    assert "can't be split" in _t(client.get(f"/transactions/{sid}/split", follow_redirects=True))


def test_category_bars_have_no_80_percent_line(client):
    post(client, "/periods", {"start_date": "2026-05-25"})
    with client.db() as conn:
        [pid] = [p["id"] for p in db.periods(conn)]
    tr = cat_id(client, "Transport")
    post(client, "/budgets", {"period_id": pid, f"budget_{tr}": "1,000,000", "expected_income": "5,000,000"})
    post(client, "/transactions", {"type": "expense", "date": "2026-06-10", "amount": "850000", "category_id": tr})
    dash = _t(client.get(f"/?period={pid}"))
    assert 'class="bar-fill bar-warning"' in dash and 'style="left: 80%"' not in dash
    assert 'style="left: 80%"' not in _t(client.get(f"/budgets?period={pid}"))
