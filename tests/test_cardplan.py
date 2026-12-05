"""Feature 010: installment split, planned parts, card bill items and bill allocation."""

import pytest

from budgeting.cardplan import allocate, bill_items, is_card_purchase, planned_parts, split, status

UNEXPECTED, SUBS = 7, 8


def test_split_examples():
    assert split(1_500_000_000, 3) == [500_000_000] * 3
    assert split(100_000_000, 3) == [33_333_400, 33_333_300, 33_333_300]
    assert split(10_000_050, 2) == [5_000_050, 5_000_000]
    assert split(600_000_000, 4) == [150_000_000] * 4
    assert split(12_345, 1) == [12_345]


@pytest.mark.parametrize("amount,n", [(200, 3), (100, 0), (100_000, 37), (0, 1)])
def test_split_rejects(amount, n):
    with pytest.raises(ValueError):
        split(amount, n)


def test_split_always_adds_up():
    for n in range(1, 37):
        for x in (n * 100, n * 100 + 1, 99_999, 1_000_000_007, 123_456_789_01):
            if x < n * 100:
                continue
            parts = split(x, n)
            assert sum(parts) == x and all(p > 0 for p in parts) and len(parts) == n


def test_planned_parts_spread():
    parts = planned_parts({"id": 1, "first_month": "2026-11", "months": 4, "amount": 600_000_000,
                           "category_id": 3, "draft": 1, "note": "Lebaran"})
    assert [p["month"] for p in parts] == ["2026-11", "2026-12", "2027-01", "2027-02"]
    assert [p["k"] for p in parts] == [1, 2, 3, 4] and all(p["amount"] == 150_000_000 and p["draft"] for p in parts)
    single = planned_parts({"id": 2, "first_month": "2027-03", "months": 1, "amount": 5, "category_id": 3, "draft": 0})
    assert single[0]["month"] == "2027-03" and single[0]["amount"] == 5


def card(id, amount, date, billing="this", n=1, cat=UNEXPECTED, note="", **kw):
    return {"id": id, "type": "expense", "amount": amount, "date": date, "category_id": cat, "note": note,
            "description": "", "paid_by_card": 1, "card_payment": 0, "card_billing": billing,
            "card_installments": n, **kw}


def test_bill_items_plans():
    phone = card(1, 1_500_000_000, "2026-11-10", "next", 3, note="Phone")
    items = bill_items(phone, "2026-11")
    assert [i["month"] for i in items] == ["2026-12", "2027-01", "2027-02"]
    assert [i["label"] for i in items] == ["Phone 1/3", "Phone 2/3", "Phone 3/3"]
    assert all(i["kind"] == "installment" for i in items)
    assert [i["month"] for i in bill_items(card(2, 300_000, "2026-11-10", "this", 3), "2026-11")] == \
        ["2026-11", "2026-12", "2027-01"]
    nxt = bill_items(card(3, 300_000, "2026-11-10", "next", 1), "2026-11")
    assert [(i["month"], i["kind"]) for i in nxt] == [("2026-12", "single")]
    this = bill_items(card(4, 300_000, "2026-11-10"), "2026-11")
    assert [i["month"] for i in this] == ["2026-11"]


def test_bill_items_only_for_card_purchases():
    assert bill_items(card(1, 100, "2026-11-01", type="income"), "2026-11") == []
    assert bill_items(card(1, 100, "2026-11-01", card_payment=1), "2026-11") == []
    assert bill_items(card(1, 100, "2026-11-01", deleted_by="rule:x"), "2026-11") == []
    assert bill_items(card(1, 100, "2026-11-01", paid_by_card=0), "2026-11") == []
    assert not is_card_purchase(card(1, 100, "2026-11-01", paid_by_card=0))


# Phone: 10 Nov, next/3, Rp 5,000,000 per installment. Netflix: 1 Dec, this/1, Rp 200,000 (month Dec).
PHONE = bill_items(card(1, 1_500_000_000, "2026-11-10", "next", 3, note="Phone"), "2026-11")
NETFLIX = bill_items(card(2, 20_000_000, "2026-12-01", cat=SUBS, note="Netflix"), "2026-12")
ITEMS = PHONE + NETFLIX


def pay(id, date, month, amount):
    return {"id": id, "date": date, "month": month, "amount": amount}


def test_allocate_none():
    a = allocate(ITEMS, [])
    assert a["paid"] == {} and all(status(i, a) == "awaiting" for i in ITEMS)


def test_allocate_exact_bill():
    a = allocate(ITEMS, [pay(9, "2026-12-15", "2026-12", 520_000_000)])
    assert a["by_payment"][9] == [((1, 1), 500_000_000), ((2, 1), 20_000_000)] and a["remainder"][9] == 0
    assert status(PHONE[0], a) == "paid" and status(NETFLIX[0], a) == "paid" and status(PHONE[1], a) == "awaiting"
    assert a["paid_on"][(1, 1)] == "2026-12-15"


def test_allocate_remainder_and_partial():
    a = allocate(ITEMS, [pay(9, "2026-12-15", "2026-12", 530_000_000)])
    assert a["remainder"][9] == 10_000_000
    a = allocate(ITEMS, [pay(9, "2026-12-15", "2026-12", 300_000_000)])
    assert a["by_payment"][9] == [((1, 1), 300_000_000)] and a["remainder"][9] == 0
    assert status(PHONE[0], a) == "partly" and status(NETFLIX[0], a) == "awaiting"


def test_allocate_carries_over_and_never_prepays():
    a = allocate(ITEMS, [pay(9, "2027-01-15", "2027-01", 1_020_000_000)])
    assert [k for k, _ in a["by_payment"][9]] == [(1, 1), (2, 1), (1, 2)] and a["remainder"][9] == 0
    a = allocate(ITEMS, [pay(9, "2026-12-15", "2026-12", 1_000_000_000)])
    assert sum(c for _, c in a["by_payment"][9]) == 520_000_000 and a["remainder"][9] == 480_000_000


def test_allocate_skips_purchases_after_the_payment_and_orders_payments():
    a = allocate(NETFLIX, [pay(9, "2026-11-30", "2026-12", 20_000_000)])
    assert a["by_payment"][9] == [] and a["remainder"][9] == 20_000_000
    a = allocate(ITEMS, [pay(11, "2026-12-20", "2026-12", 300_000_000), pay(10, "2026-12-10", "2026-12", 400_000_000)])
    assert a["by_payment"][10] == [((1, 1), 400_000_000)]
    assert a["by_payment"][11] == [((1, 1), 100_000_000), ((2, 1), 20_000_000)] and a["remainder"][11] == 180_000_000


def test_allocate_invariant_and_005_example():
    items = bill_items(card(1, 20_000_000, "2026-10-05", cat=SUBS), "2026-10") + \
        bill_items(card(2, 30_000_000, "2026-10-05", cat=SUBS), "2026-10")
    a = allocate(items, [pay(9, "2026-10-25", "2026-10", 50_000_000)])
    assert a["remainder"][9] == 0 and sum(a["paid"].values()) == 50_000_000
    for pid, used in allocate(ITEMS, [pay(9, "2026-12-15", "2026-12", 777_777_777)])["by_payment"].items():
        assert sum(c for _, c in used) + allocate(ITEMS, [pay(9, "2026-12-15", "2026-12", 777_777_777)])["remainder"][pid] \
            == 777_777_777
