"""Feature 018: unskip imports, fully used budgets, group shares, manual-vs-import check."""

from budgeting import db
from budgeting import reconcile as R
from budgeting.summary import FULL, OVER, alert_changes, alert_level, status_for, summarize

from test_app import (_income016, _periods_010, _row016, _sum016, _t, cat_id, client, confirm, fixed_today,  # noqa: F401
                      post, review_data, tx_rows, upload)

CSV2 = ("Tanggal,Keterangan,Debit,Kredit\n"
        "02/06/2026,Bensin,\"50,000.00\",\n"
        "03/06/2026,Parkir,\"5,000.00\",\n")


def rp(s):
    return int(round(float(s) * 100))


# ---------------------------------------------------------------- Story 2: fully used

def test_fully_used_is_its_own_status():
    b = rp("1000000")
    assert status_for(b, b) == FULL and alert_level(b, b) == 100
    assert status_for(b + 1, b) == "exceeded" and alert_level(b + 1, b) == OVER     # Rp 0.01 over
    assert status_for(b - 1, b) == "warning" and alert_level(b - 1, b) == 80        # 99.99%


def test_fully_used_with_pending_card_and_parent_badge():
    cats = [{"id": 1, "name": "Food", "parent_id": None}, {"id": 2, "name": "Snacks", "parent_id": 1}]
    s = summarize([("expense", 60_000, 1)], cats, {1: 100_000, 2: 50_000}, pending={2: 40_000})
    food, snacks = s["rows"]
    assert food["used"] == 100_000 and food["status"] == FULL and food["remaining"] == 0
    assert snacks["status"] == "warning"
    assert food["child_alert"] == "warning"           # fully used is not an alert for the parent badge


def test_alert_changes_full_then_over():
    show, record, _ = alert_changes({7: 100}, {(7, 80)})
    assert show == [(7, 100)] and record == [(7, 100)]
    show, record, _ = alert_changes({7: OVER}, {(7, 80), (7, 100)})
    assert show == [(7, OVER)]
    show, _, _ = alert_changes({7: OVER}, set())
    assert show == [(7, OVER)]                         # straight past the budget: only the over alert
    _, _, clear = alert_changes({7: 100}, {(7, 80), (7, 100), (7, OVER)})
    assert clear == [(7, OVER)]


def test_fully_used_on_dashboard_not_red(client):
    post(client, "/periods", {"start_date": "2026-05-25"})
    with client.db() as conn:
        [pid] = [p["id"] for p in db.periods(conn)]
    food = cat_id(client, "Transport")
    post(client, "/budgets", {"period_id": pid, f"budget_{food}": "1,000,000"})
    r = post(client, "/transactions", {"type": "expense", "date": "2026-06-10", "amount": "1000000",
                                       "category_id": food}, follow_redirects=True)
    html = _t(r)
    assert "has used all of its Rp 1,000,000 budget" in html and "Budget exceeded" not in html
    html = _t(client.get(f"/?period={pid}"))
    assert "Fully used ✓" in html and "bar-full" in html and "bar-exceeded" not in html
    assert "over budget" not in html and "Rp 0 left" in html


# ---------------------------------------------------------------- Story 1: toggle + keep skipped rows

def test_skipped_rows_are_kept_and_can_be_added_later(client):
    pid = upload(client)
    rows = review_data(client, pid)["rows"]
    transport = cat_id(client, "Transport")
    for r in rows:
        if r["type"] == "income":
            r["category_id"] = cat_id(client, "Salary", "income")
    rows[1].update(action="skip", category_id=transport, note="fuel A", payment="card")
    rows[2].update(action="skip")
    r = confirm(client, pid, rows)
    assert r.get_json()["ok"]
    assert len(tx_rows(client)) == 2
    with client.db() as conn:
        imp = conn.execute("SELECT * FROM imports").fetchone()
        kept = conn.execute("SELECT * FROM skipped_rows ORDER BY id").fetchall()
    assert (imp["added"], imp["skipped"]) == (2, 2) and len(kept) == 2
    assert kept[0]["category_id"] == transport and kept[0]["note"] == "fuel A" and kept[0]["payment"] == "card"
    page = _t(client.get("/import"))
    assert "2 skipped · add later" in page
    page = _t(client.get(f"/imports/{imp['id']}"))
    assert "Skipped rows" in page and page.count("＋ Add") == 2

    r = post(client, f"/imports/{imp['id']}/skipped/{kept[0]['id']}/add",
             {"category_id": transport, "note": "fuel A", "payment": "card"}, follow_redirects=True)
    assert "Added Bensin (Rp 50,000)." in _t(r)
    txs = tx_rows(client)
    added = [t for t in txs if t["note"] == "fuel A"]
    assert len(added) == 1 and added[0]["paid_by_card"] and added[0]["statement_row_id"]
    with client.db() as conn:
        imp = conn.execute("SELECT * FROM imports").fetchone()
    assert (imp["added"], imp["skipped"]) == (3, 1)
    assert "Added ✓" in _t(client.get(f"/imports/{imp['id']}"))
    # Adding twice does nothing.
    post(client, f"/imports/{imp['id']}/skipped/{kept[0]['id']}/add", {"category_id": transport})
    assert len(tx_rows(client)) == 3
    # Re-import: the added row is saved, the other skipped one is new again (not a duplicate).
    statuses = [r["status"] for r in review_data(client, upload(client))["rows"]]
    assert statuses == ["unchanged", "unchanged", "new", "unchanged"]


def test_rows_skipped_by_rules_or_already_saved_are_not_kept(client):
    pid = upload(client)
    rows = review_data(client, pid)["rows"]
    for r in rows:
        if r["type"] == "income":
            r["category_id"] = cat_id(client, "Salary", "income")
    confirm(client, pid, rows)
    pid2 = upload(client)
    confirm(client, pid2, review_data(client, pid2)["rows"])      # all unchanged -> skipped, not kept
    with client.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM skipped_rows").fetchone()[0] == 0


def test_review_has_skipped_chip(client):
    html = _t(client.get(f"/import/{upload(client)}"))
    assert 'data-filter="skipped"' in html and "Skipped <b>0</b>" in html


# ---------------------------------------------------------------- Story 4: possible match

def test_match_manual_rule():
    rows = [{"idx": 0, "date": "2026-06-02", "type": "expense", "amount": 100, "category_id": 5},
            {"idx": 1, "date": "2026-06-02", "type": "expense", "amount": 100, "category_id": 5},
            {"idx": 2, "date": "2026-06-02", "type": "expense", "amount": 101, "category_id": 5},
            {"idx": 3, "date": "2026-06-03", "type": "expense", "amount": 100, "category_id": 5},
            {"idx": 4, "date": "2026-06-02", "type": "income", "amount": 100, "category_id": 5},
            {"idx": 5, "date": "2026-06-02", "type": "expense", "amount": 100, "category_id": 6}]
    manual = [{"id": 9, "date": "2026-06-02", "type": "expense", "amount": 100, "category_id": 5},
              {"id": 4, "date": "2026-06-02", "type": "expense", "amount": 100, "category_id": 5}]
    assert R.match_manual(rows, manual) == {0: 4, 1: 9}          # oldest first, one-to-one
    assert R.match_manual(rows, manual[:1]) == {0: 9}            # two rows, one manual: only the first
    assert R.match_manual(rows, []) == {}


def _manual(client, amount, note, cat="Transport", day="2026-06-02"):
    post(client, "/transactions", {"type": "expense", "date": day, "amount": amount,
                                   "category_id": cat_id(client, cat), "note": note})


def _hint_transport(client):
    """Teach 'Bensin' -> Transport so the review suggests the same category as the manual entry."""
    with client.db() as conn:
        conn.execute("INSERT INTO category_hints (key, category_id) VALUES ('bensin', ?)", (cat_id(client, "Transport"),))
        conn.execute("INSERT INTO category_hints (key, category_id) VALUES ('parkir', ?)", (cat_id(client, "Transport"),))
        conn.commit()


def test_possible_match_same_and_different(client):
    _hint_transport(client)
    _manual(client, "50000", "Fuel by hand")
    _manual(client, "5000", "Parking", day="2026-06-03")
    pid = upload(client, CSV2)
    rows = review_data(client, pid)["rows"]
    assert [r["status"] for r in rows] == ["match", "match"]
    assert rows[0]["action"] is None and rows[0]["manual"]["note"] == "Fuel by hand"
    assert "Possible match <b>2</b>" in _t(client.get(f"/import/{pid}"))
    # Confirm without deciding is refused.
    r = confirm(client, pid, rows)
    assert r.status_code == 400 and "Choose Same or Different" in r.get_json()["errors"]["0"]
    rows[0]["action"] = "same"
    rows[1]["action"] = "different"
    r = confirm(client, pid, rows)
    assert r.get_json()["ok"]
    txs = tx_rows(client)
    assert len(txs) == 3                                              # fuel once, parking twice
    fuel = next(t for t in txs if t["note"] == "Fuel by hand")
    assert fuel["statement_row_id"] and fuel["amount"] == 5_000_000   # manual tx kept, now linked
    with client.db() as conn:
        assert conn.execute("SELECT matched, added FROM imports").fetchone()[:] == (1, 1)
    # Re-import: both rows saved, nothing asked again.
    assert [r["status"] for r in review_data(client, upload(client, CSV2))["rows"]] == ["unchanged", "unchanged"]


def test_no_match_for_other_category_split_shared_or_imported(client):
    _hint_transport(client)
    _manual(client, "50000", "Fuel food", cat="Food")                 # different category
    pid = upload(client, CSV2)
    assert [r["status"] for r in review_data(client, pid)["rows"]] == ["new", "new"]
    # A split manual transaction isn't flagged.
    _manual(client, "50000", "Fuel split")
    [t] = [t for t in tx_rows(client) if t["note"] == "Fuel split"]
    transport, food = cat_id(client, "Transport"), cat_id(client, "Food")
    post(client, f"/transactions/{t['id']}/split", {"part_amount": ["30000", "20000"], "part_category": [transport, transport],
                                                   "part_note": ["", ""]})
    assert len([t for t in tx_rows(client) if t["split_group"]]) == 2
    assert [r["status"] for r in review_data(client, pid)["rows"]] == ["new", "new"]


def test_two_manual_one_row_and_already_paired(client):
    _hint_transport(client)
    _manual(client, "5000", "P1", day="2026-06-03")
    _manual(client, "5000", "P2", day="2026-06-03")
    pid = upload(client, CSV2)
    rows = review_data(client, pid)["rows"]
    assert rows[1]["status"] == "match" and rows[1]["manual"]["note"] == "P1"
    rows[0]["action"] = "add"
    rows[1]["action"] = "same"
    assert confirm(client, pid, rows).get_json()["ok"]
    # Another source with the same row pairs with P2 now, never P1 again.
    rows = review_data(client, upload(client, CSV2, source="Other Bank"))["rows"]
    assert rows[1]["status"] == "match" and rows[1]["manual"]["note"] == "P2"
    assert rows[0]["status"] == "new"                                # the fuel row was imported, not manual


# ---------------------------------------------------------------- Story 3: group shares

def _netflix018(client, fixed_today, card=True):
    fixed_today("2026-12-20")
    pids = _periods_010(client)
    ent = cat_id(client, "Entertainment")
    post(client, "/transactions", dict({"type": "expense", "date": "2026-12-01", "amount": "186.000", "category_id": ent,
                                        "note": "Netflix"}, **({"payment": "card"} if card else {})))
    [tx] = [t for t in tx_rows(client) if t["note"] == "Netflix"]
    return pids["2026-11"], ent, tx


def test_group_share_page_and_save(client, fixed_today):
    dec, ent, tx = _netflix018(client, fixed_today)
    page = _t(client.get(f"/transactions/{tx['id']}/share"))
    assert "My share" in page and "Friends' share" in page and 'name="label" value="Netflix"' in page
    assert "friend_name" not in page
    r = post(client, f"/transactions/{tx['id']}/share", {"my_amount": "37.200", "my_category": ent, "label": "Netflix"},
             follow_redirects=True)
    assert "friends owe you Rp 148,800 for Netflix" in _t(r)
    rows = [t for t in tx_rows(client) if t["note"].startswith("Netflix")]
    assert sorted(t["amount"] for t in rows) == [3_720_000, 14_880_000] and all(t["paid_by_card"] for t in rows)
    with client.db() as conn:
        [s] = db.all_shares(conn)
    assert s["person"] == "" and s["label"] == "Netflix" and s["owed"] == 14_880_000 and s["name"] == "Netflix"
    assert _row016(_sum016(client, dec), "Paid for friends")["pending"] == 14_880_000


def test_group_share_validation(client, fixed_today):
    _, ent, tx = _netflix018(client, fixed_today, card=False)
    url = f"/transactions/{tx['id']}/share"
    assert "can't be more than the total (Rp 186,000)" in _t(post(client, url, {"my_amount": "200.000", "my_category": ent},
                                                                  follow_redirects=True))
    assert "Nothing left for friends" in _t(post(client, url, {"my_amount": "186.000", "my_category": ent},
                                                 follow_redirects=True))
    r = post(client, url, {"my_amount": "37.200", "my_category": ent, "friends_edited": "1", "friends_amount": "100.000"},
             follow_redirects=True)
    assert "Shares add up to Rp 137,200, the total is Rp 186,000." in _t(r)
    assert len(tx_rows(client)) == 1
    # My share empty: the whole amount is the friends' share; edited amount that adds up is fine too.
    post(client, url, {"my_amount": "", "my_category": ent, "label": ""})
    [t] = tx_rows(client)
    assert t["amount"] == 18_600_000
    with client.db() as conn:
        assert db.all_shares(conn)[0]["name"] == "Netflix"


def test_group_share_many_repayments(client, fixed_today):
    dec, ent, tx = _netflix018(client, fixed_today, card=False)
    post(client, f"/transactions/{tx['id']}/share", {"my_amount": "37.200", "my_category": ent, "label": "Netflix"})
    with client.db() as conn:
        [s] = db.all_shares(conn)
    nav = _t(client.get("/owed"))
    assert "Rp 148,800 left" in nav and "1 purchase open" in nav and 'title="1 shared purchase(s) still owed">1<' in nav
    # Andi's transfer is imported as income and linked to the purchase.
    t1 = _income016(client, "2026-12-02", "37.200", "TRF ANDI")
    page = _t(client.get(f"/transactions/{t1}/repayment"))
    assert "Netflix" in page and f'value="{s["id"]}"' in page
    r = post(client, f"/transactions/{t1}/repayment", {"share_id": s["id"], "from_name": "Andi"}, follow_redirects=True)
    assert "Linked Rp 37,200 as a repayment for Netflix." in _t(r)
    # Budi and Citra recorded by hand; Dewi sends more than is left.
    post(client, "/owed/repay", {"share_id": s["id"], "amount": "37.200", "from_name": "Budi", "date": "2026-12-03"})
    r = post(client, "/owed/repay", {"share_id": s["id"], "amount": "37.200", "date": "2026-12-04"}, follow_redirects=True)
    assert "Rp 37,200 still to come." in _t(r)
    t4 = _income016(client, "2026-12-05", "50.000", "TRF DEWI")
    r = post(client, f"/transactions/{t4}/repayment", {"share_id": s["id"], "from_name": "Dewi"}, follow_redirects=True)
    assert "The other Rp 12,800 stays as income." in _t(r)
    page = _t(client.get("/owed"))
    assert "all paid ✓" in page and "4 repayments" in page and "Andi" in page and "Budi" in page and "Dewi" in page
    assert _row016(_sum016(client, dec), "Paid for friends")["spent"] == 0
    # Too much is refused once paid back.
    r = post(client, "/owed/repay", {"share_id": s["id"], "amount": "1", "date": "2026-12-06"}, follow_redirects=True)
    assert "already paid back" in _t(r)
    # Transactions list shows who paid.
    assert "repayment from Andi" in _t(client.get("/transactions?view=all"))


def test_group_share_forgive_and_nav_count(client, fixed_today):
    _, ent, tx = _netflix018(client, fixed_today, card=False)
    post(client, f"/transactions/{tx['id']}/share", {"my_amount": "86.000", "my_category": ent, "label": "Dinner"})
    html = _t(client.get("/"))
    assert 'title="1 shared purchase(s) still owed">1<' in html
    with client.db() as conn:
        [s] = db.all_shares(conn)
    post(client, f"/shares/{s['id']}/forgive", {"on": "1"})
    page = _t(client.get("/owed"))
    assert "forgiven" in page and "0 purchases open" in page
