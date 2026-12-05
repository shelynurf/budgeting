"""Features 020 (return to the row after editing) and 021 (date tab while scrolling)."""

import re
from urllib.parse import unquote

from test_app import _t, cat_id, client, post, tx_rows  # noqa: F401


def _add(client, day, amount, note):
    post(client, "/transactions", {"type": "expense", "date": day, "amount": amount,
                                   "category_id": cat_id(client, "Food"), "note": note})


def _three(client):
    _add(client, "2026-12-01", "10000", "A")
    _add(client, "2026-12-02", "20000", "B")
    _add(client, "2026-12-03", "30000", "C")
    return {t["note"]: t["id"] for t in tx_rows(client)}


def test_list_links_carry_the_row_and_its_neighbours(client):
    ids = _three(client)
    html = unquote(_t(client.get("/transactions?view=all")))
    # Newest first: C, B, A. B's links come back to B, then A (below), then C (above).
    assert f"next=/transactions?view=all#row-{ids['B']}.{ids['A']}.{ids['C']}" in html
    assert f'id="row-{ids["B"]}"' in html
    assert html.count(f"#row-{ids['B']}.") >= 3          # edit link, row tap, kebab items / forms


def test_save_and_delete_return_to_the_row(client):
    ids = _three(client)
    back = f"/transactions?view=all#row-{ids['B']}.{ids['A']}.{ids['C']}"
    r = post(client, f"/transactions/{ids['B']}/edit", {"type": "expense", "date": "2026-12-02", "amount": "25000",
                                                        "category_id": cat_id(client, "Food"), "next": back})
    assert r.status_code == 302 and r.headers["Location"].endswith(back)
    r = post(client, f"/transactions/{ids['B']}/delete", {"next": back})
    assert r.headers["Location"].endswith(back)
    # Only same-app return addresses are followed.
    r = post(client, f"/transactions/{ids['A']}/edit", {"type": "expense", "date": "2026-12-01", "amount": "1",
                                                        "category_id": cat_id(client, "Food"), "next": "https://evil.example/"})
    assert r.headers["Location"].endswith("/transactions")


def test_split_and_share_point_back_at_the_new_part(client):
    ids = _three(client)
    food = cat_id(client, "Food")
    back = f"/transactions?view=all#row-{ids['B']}.{ids['A']}"
    r = post(client, f"/transactions/{ids['B']}/split", {"part_amount": ["5000", "15000"], "part_category": [food, food],
                                                         "part_note": ["", ""], "next": back})
    parts = [t["id"] for t in tx_rows(client) if t["split_group"]]
    assert r.headers["Location"].endswith(f"#row-{min(parts)}.{ids['B']}.{ids['A']}")
    back = f"/transactions?view=all#row-{ids['C']}"
    r = post(client, f"/transactions/{ids['C']}/share", {"my_amount": "10000", "my_category": food, "next": back})
    new = max(t["id"] for t in tx_rows(client) if t["note"] == "C")
    assert re.search(rf"#row-\d+\.{ids['C']}$", r.headers["Location"])
    assert int(re.search(r"#row-(\d+)", r.headers["Location"]).group(1)) == new


def test_dashboard_recent_returns_to_dashboard(client):
    post(client, "/periods", {"start_date": "2026-11-26"})
    ids = _three(client)
    html = unquote(_t(client.get("/")))
    assert f"next=/?#row-{ids['A']}" in html and f'id="row-{ids["A"]}"' in html


def test_date_tab_only_when_sorted_by_date(client):
    _three(client)
    html = _t(client.get("/transactions?view=all"))
    assert "data-date-tab" in html and 'data-date="Wed, 02 Dec"' in html
    html = _t(client.get("/transactions?view=all&sort=amount"))
    assert "data-date-tab" not in html
