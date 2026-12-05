from budgeting.money import parse_amount as rp
from budgeting.summary import alert_changes, alert_level, child_budget_overflows, status_for, summarize

FOOD, TRANSPORT, FUN = 1, 2, 3
CATS = [{"id": FOOD, "name": "Food", "parent_id": None}, {"id": TRANSPORT, "name": "Transport", "parent_id": None},
        {"id": FUN, "name": "Entertainment", "parent_id": None}]


def test_totals_match_spec_example():
    txs = [("income", rp("5000000"), 9), ("income", rp("250000.50"), 9),
           ("expense", rp("1200000"), FOOD), ("expense", rp("300000"), TRANSPORT)]
    s = summarize(txs, CATS, {})
    assert s["income"] == rp("5250000.50")
    assert s["expense"] == rp("1500000")
    assert s["net"] == rp("3750000.50")


def test_remaining_and_percent():
    s = summarize([("expense", rp("1500000"), FOOD)], CATS, {FOOD: rp("2000000")})
    food = next(r for r in s["rows"] if r["category_id"] == FOOD)
    assert food["remaining"] == rp("500000")
    assert food["percent"] == 75
    assert food["status"] == "ok"


def test_over_budget_negative_remaining():
    s = summarize([("expense", rp("2300000"), FOOD)], CATS, {FOOD: rp("2000000")})
    food = next(r for r in s["rows"] if r["category_id"] == FOOD)
    assert food["remaining"] == -rp("300000")
    assert food["status"] == "exceeded"


def test_no_budget_category_still_listed():
    s = summarize([("expense", rp("10000"), FUN)], CATS, {FOOD: rp("100000")})
    fun = next(r for r in s["rows"] if r["category_id"] == FUN)
    assert fun["spent"] == rp("10000") and fun["budget"] is None and fun["status"] == "no_budget"
    assert s["total_budget"] == rp("100000") and s["total_remaining"] == rp("100000")


def test_alert_level_exact_thresholds():
    budget = rp("1000000")
    assert alert_level(rp("799999.99"), budget) == 0  # 79.99...% is not 80%
    assert alert_level(rp("800000"), budget) == 80
    assert alert_level(rp("999999.99"), budget) == 80
    assert alert_level(rp("1000000"), budget) == 100
    assert alert_level(rp("1500000"), budget) == 101
    assert alert_level(rp("5000"), None) == 0
    assert status_for(rp("800000"), budget) == "warning"


def test_alert_changes_once_per_threshold():
    show, record, clear = alert_changes({TRANSPORT: 80}, set())
    assert show == [(TRANSPORT, 80)] and record == [(TRANSPORT, 80)] and clear == []
    # Still at 80: nothing new.
    assert alert_changes({TRANSPORT: 80}, {(TRANSPORT, 80)}) == ([], [], [])
    # Crossing 100 shows only the exceeded alert.
    show, record, _ = alert_changes({TRANSPORT: 100}, {(TRANSPORT, 80)})
    assert show == [(TRANSPORT, 100)] and record == [(TRANSPORT, 100)]


def test_alert_jump_straight_to_100_records_both():
    show, record, _ = alert_changes({FOOD: 100}, set())
    assert show == [(FOOD, 100)]
    assert sorted(record) == [(FOOD, 80), (FOOD, 100)]


def test_alert_cleared_when_spending_drops():
    show, record, clear = alert_changes({FOOD: 0}, {(FOOD, 80), (FOOD, 100)})
    assert show == [] and sorted(clear) == [(FOOD, 80), (FOOD, 100)]
    _, _, clear = alert_changes({FOOD: 80}, {(FOOD, 80), (FOOD, 100)})
    assert clear == [(FOOD, 100)]


# ---------------------------------------------------------------- subcategories

EAT, COOK, COFFEE = 10, 11, 12
TREE = CATS + [{"id": EAT, "name": "Eating Out", "parent_id": FOOD},
               {"id": COOK, "name": "Cooking", "parent_id": FOOD},
               {"id": COFFEE, "name": "Coffee", "parent_id": EAT}]


def row(s, cat):
    return next(r for r in s["rows"] if r["category_id"] == cat)


def test_spending_rolls_up_to_ancestors():
    txs = [("expense", rp("450000"), COFFEE), ("expense", rp("1200000"), COOK), ("expense", rp("10000.50"), FOOD)]
    s = summarize(txs, TREE, {FOOD: rp("2000000"), EAT: rp("500000")})
    assert row(s, COFFEE)["spent"] == rp("450000")
    assert row(s, EAT)["spent"] == rp("450000") and row(s, EAT)["own"] == 0
    assert row(s, FOOD)["spent"] == rp("1660000.50") and row(s, FOOD)["own"] == rp("10000.50")
    assert row(s, EAT)["status"] == "warning" and row(s, EAT)["percent"] == 90
    assert row(s, FOOD)["status"] == "warning"   # 83%
    assert s["expense"] == rp("1660000.50")      # totals are not double counted


def test_total_budget_counts_top_most_only():
    s = summarize([("expense", rp("450000"), COFFEE)], TREE,
                  {FOOD: rp("2000000"), EAT: rp("500000"), TRANSPORT: rp("300000")})
    assert s["total_budget"] == rp("2300000")
    assert s["total_remaining"] == rp("2300000") - rp("450000")


def test_rows_in_tree_order_with_depth():
    s = summarize([], TREE, {})
    assert [(r["name"], r["depth"]) for r in s["rows"]] == [
        ("Entertainment", 0), ("Food", 0), ("Cooking", 1), ("Eating Out", 1), ("Coffee", 2), ("Transport", 0)]
    assert row(s, COFFEE)["path"] == "Food › Eating Out › Coffee"


def test_child_budget_overflow_warning():
    assert child_budget_overflows(TREE, {FOOD: rp("1000000"), EAT: rp("600000"), COOK: rp("500000")}) == [
        (FOOD, rp("1000000"), rp("1100000"))]
    # Coffee sits under a budgeted Eating Out, so it only counts against Eating Out.
    assert child_budget_overflows(TREE, {FOOD: rp("1000000"), EAT: rp("600000"), COFFEE: rp("900000")}) == [
        (EAT, rp("600000"), rp("900000"))]
    assert child_budget_overflows(TREE, {FOOD: rp("1000000"), COOK: rp("400000")}) == []


# ---------------------------------------------------------------- pie chart (expense by top-level category)

from budgeting.summary import donut_paths, expense_by_root


def test_pie_groups_by_root_and_totals_match():
    txs = [("expense", rp("450000"), COFFEE), ("expense", rp("1200000.50"), COOK), ("expense", rp("10000"), FOOD),
           ("expense", rp("300000"), TRANSPORT), ("income", rp("9000000"), 99)]
    s = summarize(txs, TREE, {})
    slices = expense_by_root(s["rows"])
    assert [(x["name"], x["amount"]) for x in slices] == [("Food", rp("1660000.50")), ("Transport", rp("300000"))]
    assert sum(x["amount"] for x in slices) == s["expense"]
    assert sum(x["permille"] for x in slices) == 1000
    assert [x["slot"] for x in slices] == [1, 2]  # slots by name, not by size


def test_pie_folds_extra_categories_into_other():
    cats = [{"id": i, "name": f"C{i:02d}", "parent_id": None} for i in range(1, 11)]
    txs = [("expense", i * 1000, i) for i in range(1, 11)]
    slices = expense_by_root(summarize(txs, cats, {})["rows"])
    assert len(slices) == 7
    assert slices[-1]["name"] == "Other (4 categories)" and slices[-1]["slot"] is None
    assert slices[-1]["amount"] == (1 + 2 + 3 + 4) * 1000
    assert sum(x["amount"] for x in slices) == sum(i * 1000 for i in range(1, 11))
    assert sum(x["permille"] for x in slices) == 1000
    assert sorted(x["slot"] for x in slices[:-1]) == [1, 2, 3, 4, 5, 6]


def test_pie_color_follows_category_not_rank():
    a = expense_by_root(summarize([("expense", 900, FOOD), ("expense", 100, TRANSPORT)], TREE, {})["rows"])
    b = expense_by_root(summarize([("expense", 100, FOOD), ("expense", 900, TRANSPORT)], TREE, {})["rows"])
    slot = lambda sl, name: next(x["slot"] for x in sl if x["name"] == name)
    assert slot(a, "Food") == slot(b, "Food") and slot(a, "Transport") == slot(b, "Transport")


def test_pie_empty_and_geometry():
    assert expense_by_root(summarize([("income", 5, 9)], TREE, {})["rows"]) == []
    one = donut_paths([{"amount": 5, "name": "Food", "slot": 1}])
    assert len(one) == 1 and one[0]["d"].count("A") == 4      # full ring drawn as two half arcs
    two = donut_paths([{"amount": 3, "name": "A", "slot": 1}, {"amount": 1, "name": "B", "slot": 2}])
    assert " 0 1 1 " in two[0]["d"] and " 0 0 1 " in two[1]["d"]  # 75% uses the large-arc flag, 25% doesn't


def test_child_alert_bubbles_up_to_ancestors():
    s = summarize([("expense", rp("450000"), COFFEE)], TREE, {COFFEE: rp("400000"), EAT: rp("1000000")})
    assert row(s, COFFEE)["status"] == "exceeded"
    assert row(s, EAT)["child_alert"] == "exceeded" and row(s, FOOD)["child_alert"] == "exceeded"
    assert row(s, COFFEE)["child_alert"] is None and row(s, TRANSPORT)["child_alert"] is None
    s = summarize([("expense", rp("85000"), COOK)], TREE, {COOK: rp("100000")})
    assert row(s, FOOD)["child_alert"] == "warning"


# ---------------------------------------------------------------- credit card offsetting (005)

from budgeting.summary import legacy_card_offsets as card_offsets, legacy_effective_transactions as effective_transactions

NETFLIX, CLAUDE, BILL = 101, 102, 103
SUBS, CICILAN = 20, 21


def tx(id, amount, cat, date="2026-06-10", card=0, bill=0, ttype="expense"):
    return {"id": id, "date": date, "type": ttype, "amount": amount, "category_id": cat,
            "paid_by_card": card, "card_payment": bill}


def test_card_example_from_spec():
    txs = [tx(NETFLIX, rp("200000"), SUBS, card=1), tx(CLAUDE, rp("300000"), SUBS, card=1),
           tx(BILL, rp("500000"), CICILAN, date="2026-06-25", bill=1)]
    eff, info = effective_transactions(txs)
    assert info == {"covered": {BILL: rp("500000")}, "purchases": rp("500000"), "payments": rp("500000"), "uncovered": 0}
    cats = [{"id": SUBS, "name": "Subscriptions", "parent_id": None}, {"id": CICILAN, "name": "Cicilan", "parent_id": None}]
    s = summarize(eff, cats, {})
    assert s["expense"] == rp("500000")
    assert row(s, SUBS)["spent"] == rp("500000") and row(s, CICILAN)["spent"] == 0


def test_card_remainder_stays_on_bill():
    info = card_offsets([tx(1, rp("450000"), SUBS, card=1), tx(2, rp("500000.50"), CICILAN, bill=1)])
    assert info["covered"] == {2: rp("450000")} and info["uncovered"] == 0
    eff, _ = effective_transactions([tx(1, rp("450000"), SUBS, card=1), tx(2, rp("500000.50"), CICILAN, bill=1)])
    assert sorted(eff) == [("expense", rp("50000.50"), CICILAN), ("expense", rp("450000"), SUBS)]


def test_card_purchases_exceed_payments():
    info = card_offsets([tx(1, rp("700000"), SUBS, card=1), tx(2, rp("500000"), CICILAN, bill=1)])
    assert info["covered"] == {2: rp("500000")} and info["uncovered"] == rp("200000")


def test_card_allocation_in_date_order_across_payments():
    txs = [tx(1, rp("650000"), SUBS, card=1),
           tx(3, rp("400000"), CICILAN, date="2026-06-20", bill=1),
           tx(2, rp("500000"), CICILAN, date="2026-06-05", bill=1)]
    assert card_offsets(txs)["covered"] == {2: rp("500000"), 3: rp("150000")}


def test_card_ignores_income_and_no_payments():
    txs = [tx(1, rp("100000"), SUBS, card=1), tx(2, rp("50000"), 9, ttype="income", card=1)]
    info = card_offsets(txs)
    assert info == {"covered": {}, "purchases": rp("100000"), "payments": 0, "uncovered": rp("100000")}


def test_card_remainder_goes_to_credit_card_category():
    CARD = 30
    txs = [tx(NETFLIX, rp("200000"), SUBS, card=1), tx(CLAUDE, rp("300000"), SUBS, card=1),
           tx(BILL, rp("600000"), CICILAN, date="2026-06-25", bill=1)]
    eff, info = effective_transactions(txs, CARD)
    assert info["covered"] == {BILL: rp("500000")}
    assert sorted(eff) == [("expense", rp("100000"), CARD), ("expense", rp("200000"), SUBS),
                           ("expense", rp("300000"), SUBS)]
    eff, _ = effective_transactions([tx(BILL, rp("600000.50"), CICILAN, bill=1)], CARD)   # no purchases
    assert eff == [("expense", rp("600000.50"), CARD)]
    eff, info = effective_transactions([tx(1, rp("700000"), SUBS, card=1), tx(2, rp("600000"), CICILAN, bill=1)], CARD)
    assert eff == [("expense", rp("700000"), SUBS)] and info["uncovered"] == rp("100000")


# ---------------------------------------------------------------- 012: income rows and max budget

from budgeting.summary import income_rows, max_budget_summary

WORK, SALARY, BONUS, OTHER_IN = 50, 51, 52, 53
INCOME_CATS = [{"id": WORK, "name": "Work", "parent_id": None},
               {"id": SALARY, "name": "Salary", "parent_id": WORK},
               {"id": BONUS, "name": "Bonus", "parent_id": WORK},
               {"id": OTHER_IN, "name": "Other Income", "parent_id": None}]


def irow(res, cat):
    return next(r for r in res["rows"] if r["category_id"] == cat)


def test_income_expected_only():
    res = income_rows([], INCOME_CATS, {SALARY: 1_000_000_000})
    assert irow(res, SALARY)["counted"] == 1_000_000_000 and irow(res, SALARY)["short"] == 1_000_000_000
    assert res["max_budget"] == 1_000_000_000 and res["short_total"] == 1_000_000_000


def test_income_received_less_than_expected():
    res = income_rows([("income", 950_000_000, SALARY)], INCOME_CATS, {SALARY: 1_000_000_000})
    assert irow(res, SALARY)["counted"] == 1_000_000_000 and irow(res, SALARY)["short"] == 50_000_000
    assert res["max_budget"] == 1_000_000_000 and res["received_total"] == 950_000_000


def test_unexpected_bonus_adds_to_max_budget():
    res = income_rows([("income", 100_000_000, BONUS)], INCOME_CATS, {SALARY: 1_000_000_000})
    assert res["max_budget"] == 1_100_000_000 and res["short_total"] == 1_000_000_000


def test_parent_expected_counts_children_received():
    txs = [("income", 1_000_000_000, SALARY), ("income", 100_000_000, BONUS)]
    res = income_rows(txs, INCOME_CATS, {WORK: 1_050_000_000})
    assert irow(res, WORK)["received"] == 1_100_000_000 and irow(res, WORK)["counted"] == 1_100_000_000
    assert res["max_budget"] == 1_100_000_000 and res["short_total"] == 0


def test_child_expected_and_sibling_received():
    txs = [("income", 50_000_000, OTHER_IN)]
    res = income_rows(txs, INCOME_CATS, {SALARY: 1_000_000_000})
    assert res["max_budget"] == 1_050_000_000 and res["expected_total"] == 1_000_000_000


def test_income_rows_ignore_expense_rows_and_budgets():
    txs = [("expense", 30_000_000, FOOD), ("income", 10_000_000, OTHER_IN)]
    res = income_rows(txs, INCOME_CATS, {FOOD: 999})
    assert res["max_budget"] == 10_000_000 and res["expected_total"] == 0
    # and summarize ignores income budgets (regression)
    s = summarize(txs, CATS, {FOOD: rp("500000"), SALARY: 1_000_000_000})
    assert s["total_budget"] == rp("500000")


def test_max_budget_summary_sc001():
    m = max_budget_summary(1_050_000_000, 980_000_000, 620_000_000)
    assert m["unallocated"] == 70_000_000 and m["left"] == 430_000_000
    assert m["level"] == 0 and m["percent"] == 59 and not m["over_allocated"] and not m["overspent"]


def test_max_budget_over_allocated_and_levels():
    m = max_budget_summary(1_000_000_000, 1_100_000_000, 850_000_000)
    assert m["over_allocated"] and m["unallocated"] == -100_000_000 and m["level"] == 80
    m = max_budget_summary(1_000_000_000, 0, 1_000_000_001)
    assert m["overspent"] and m["level"] == 101 and m["left"] == -1


def test_max_budget_committed_card():
    m = max_budget_summary(1_000_000_000, 900_000_000, 600_000_000, committed=500_000_000)
    assert m["will_overspend"] and m["left_after_card"] == -100_000_000 and not m["overspent"]


def test_max_budget_none_without_income():
    assert max_budget_summary(0, 500, 100) is None


# ---------------------------------------------------------------- 010: card spending under "count when paid"

from budgeting.cardplan import allocate, bill_items
from budgeting.summary import card_panel, card_spending, effective_budgets

UNEXP, CARDCAT = 40, 41
EXP_CATS = [{"id": UNEXP, "name": "Unexpected", "parent_id": None}, {"id": SUBS, "name": "Subscriptions", "parent_id": None},
            {"id": CICILAN, "name": "Cicilan", "parent_id": None}, {"id": CARDCAT, "name": "Credit Card", "parent_id": None}]


def ctx(id, amount, cat, date, billing="this", n=1, card=1, bill=0):
    return {"id": id, "date": date, "type": "expense", "amount": amount, "category_id": cat, "note": "",
            "description": "", "paid_by_card": card, "card_payment": bill, "card_billing": billing, "card_installments": n}


PHONE_TX = ctx(1, 1_500_000_000, UNEXP, "2026-11-10", "next", 3)
NETFLIX_TX = ctx(2, 20_000_000, SUBS, "2026-12-01")
ITEMS10 = bill_items(PHONE_TX, "2026-11") + bill_items(NETFLIX_TX, "2026-12")
BYKEY = {i["key"]: i for i in ITEMS10}


def december(bill_amount=None):
    txs = [NETFLIX_TX]
    pays = []
    if bill_amount:
        txs.append(ctx(9, bill_amount, CICILAN, "2026-12-15", card=0, bill=1))
        pays = [{"id": 9, "date": "2026-12-15", "month": "2026-12", "amount": bill_amount}]
    alloc = allocate(ITEMS10, pays)
    return summarize(card_spending(txs, alloc, BYKEY, CARDCAT), EXP_CATS, {}), alloc


def test_december_bill_pays_original_categories():
    s, _ = december(520_000_000)
    assert s["expense"] == 520_000_000
    assert row(s, UNEXP)["spent"] == 500_000_000 and row(s, SUBS)["spent"] == 20_000_000
    assert row(s, CARDCAT)["spent"] == 0 and row(s, CICILAN)["spent"] == 0


def test_december_without_bill_counts_nothing_and_remainder_goes_to_credit_card():
    s, _ = december()
    assert s["expense"] == 0
    s, _ = december(530_000_000)
    assert row(s, CARDCAT)["spent"] == 10_000_000 and s["expense"] == 530_000_000


def test_purchase_period_counts_card_purchase_as_zero():
    s = summarize(card_spending([PHONE_TX], allocate(ITEMS10, []), BYKEY, CARDCAT), EXP_CATS, {})
    assert s["expense"] == 0


def test_005_example_same_under_new_rule_and_legacy():
    txs = [ctx(NETFLIX, rp("200000"), SUBS, "2026-06-10"), ctx(CLAUDE, rp("300000"), SUBS, "2026-06-10"),
           ctx(BILL, rp("500000"), CICILAN, "2026-06-25", card=0, bill=1)]
    items = [i for t in txs for i in bill_items(t, "2026-06")]
    alloc = allocate(items, [{"id": BILL, "date": "2026-06-25", "month": "2026-06", "amount": rp("500000")}])
    new = summarize(card_spending(txs, alloc, {i["key"]: i for i in items}, CARDCAT), EXP_CATS, {})
    old_rows, _ = effective_transactions(txs, CARDCAT)
    old = summarize(old_rows, EXP_CATS, {})
    assert new["expense"] == old["expense"] == rp("500000")
    assert row(new, SUBS)["spent"] == rp("500000") and row(new, CARDCAT)["spent"] == 0


def test_uncovered_005_purchase_is_now_awaiting():
    txs = [ctx(1, rp("700000"), SUBS, "2026-06-05"), ctx(2, rp("500000"), CICILAN, "2026-06-25", card=0, bill=1)]
    items = bill_items(txs[0], "2026-06")
    alloc = allocate(items, [{"id": 2, "date": "2026-06-25", "month": "2026-06", "amount": rp("500000")}])
    new = summarize(card_spending(txs, alloc, {i["key"]: i for i in items}, CARDCAT), EXP_CATS, {})
    old = summarize(effective_transactions(txs, CARDCAT)[0], EXP_CATS, {})
    assert new["expense"] == rp("500000") and old["expense"] == rp("700000")


def test_card_panel():
    _, alloc = december(300_000_000)
    p = card_panel(["2026-12"], ITEMS10, alloc)
    assert (p["due"], p["paid"], p["awaiting"], p["carried"]) == (520_000_000, 300_000_000, 220_000_000, 0)
    jan = card_panel(["2027-01"], ITEMS10, allocate(ITEMS10, []))
    assert jan["due"] == 500_000_000 and jan["carried"] == 520_000_000 and jan["awaiting"] == 1_020_000_000
    assert [(l["tx_id"], l["k"]) for l in jan["lines"] if l["carried"]] == [(1, 1), (2, 1)]
    assert card_panel([], ITEMS10, alloc)["due"] == 0


def test_effective_budgets():
    assert effective_budgets({UNEXP: 50_000_000}, [(UNEXP, 500_000_000), (SUBS, 10)]) == {UNEXP: 550_000_000, SUBS: 10}


# ---------------------------------------------------------------- feature 013: pending card amounts
import random

from budgeting import cardplan
from budgeting.summary import pending_by_category, pending_lines

P13_SHOP, P13_BEAUTY, P13_UNEXP = 21, 22, 23
P13_CATS = [{"id": P13_SHOP, "name": "Shopping", "parent_id": None},
             {"id": P13_BEAUTY, "name": "Beauty", "parent_id": P13_SHOP},
             {"id": P13_UNEXP, "name": "Unexpected", "parent_id": None}]


def _card13(tx_id, day, amount, cat, billing="next", n=1, note="x"):
    return {"id": tx_id, "date": day, "type": "expense", "amount": amount, "category_id": cat,
            "paid_by_card": 1, "card_payment": 0, "card_billing": billing, "card_installments": n,
            "note": note, "deleted_by": None}


def _items13(perfume_cat=P13_SHOP):
    return (cardplan.bill_items(_card13(1, "2026-11-20", 30_000_000, perfume_cat, note="Perfume"), "2026-11")
            + cardplan.bill_items(_card13(2, "2026-11-10", 150_000_000, P13_UNEXP, n=3, note="Phone"), "2026-11"))


def _alloc13(items, payments=()):
    return cardplan.allocate(items, list(payments))


def test_pending_in_billing_period_without_payment():
    items = _items13()
    lines = pending_lines(items, _alloc13(items), ["2026-12"], is_current=True, first_current_month="2026-12")
    assert pending_by_category(lines) == {P13_SHOP: 30_000_000, P13_UNEXP: 50_000_000}
    assert not any(ln["carried"] for ln in lines)


def test_pending_after_partial_and_full_payment():
    items = _items13()
    # Phone 1/3 was bought earlier, so it is paid first; pay it plus 10_000_000 of the perfume.
    alloc = _alloc13(items, [{"id": 9, "date": "2026-12-15", "month": "2026-12", "amount": 60_000_000}])
    lines = pending_lines(items, alloc, ["2026-12"], True, "2026-12")
    assert pending_by_category(lines) == {P13_SHOP: 20_000_000}
    alloc = _alloc13(items, [{"id": 9, "date": "2026-12-15", "month": "2026-12", "amount": 80_000_000}])
    assert pending_lines(items, alloc, ["2026-12"], True, "2026-12") == []


def test_pending_only_in_billing_period_and_future():
    items = _items13()
    alloc = _alloc13(items)
    nov = pending_lines(items, alloc, ["2026-11"], is_current=True, first_current_month="2026-11")
    assert nov == []
    dec = pending_lines(items, alloc, ["2026-12"], is_current=False, is_future=True)
    assert pending_by_category(dec) == {P13_SHOP: 30_000_000, P13_UNEXP: 50_000_000}


def test_unpaid_items_carry_to_current_period():
    items = _items13()
    jan = pending_lines(items, _alloc13(items), ["2027-01"], True, "2027-01")
    carried = {ln["label"]: ln["carried"] for ln in jan}
    assert carried == {"Perfume": True, "Phone 1/3": True, "Phone 2/3": False}
    assert pending_by_category(jan) == {P13_SHOP: 30_000_000, P13_UNEXP: 100_000_000}


def test_ended_period_has_no_pending():
    items = _items13()
    assert pending_lines(items, _alloc13(items), ["2026-12"], is_current=False, is_future=False) == []


def test_non_card_rows_never_pending():
    assert cardplan.bill_items(dict(_card13(5, "2026-11-01", 100, P13_SHOP), type="income"), "2026-11") == []


def test_summarize_with_pending_owner_example():
    s = summarize([], P13_CATS, {P13_SHOP: 70_000_000}, pending={P13_SHOP: 30_000_000})
    shop = next(r for r in s["rows"] if r["category_id"] == P13_SHOP)
    assert (shop["spent"], shop["pending"], shop["remaining"]) == (0, 30_000_000, 40_000_000)
    assert shop["percent"] == 43 and shop["status"] == "ok"
    assert s["total_pending"] == 30_000_000 and s["total_remaining"] == 40_000_000
    assert s["expense"] == 0


def test_summarize_pending_after_partial_payment_keeps_left():
    s = summarize([("expense", 10_000_000, P13_SHOP)], P13_CATS, {P13_SHOP: 70_000_000}, pending={P13_SHOP: 20_000_000})
    shop = next(r for r in s["rows"] if r["category_id"] == P13_SHOP)
    assert (shop["spent"], shop["pending"], shop["remaining"]) == (10_000_000, 20_000_000, 40_000_000)


def test_summarize_pending_levels():
    warn = summarize([], P13_CATS, {P13_SHOP: 70_000_000}, pending={P13_SHOP: 60_000_000})["rows"][0]
    assert warn["status"] == "warning" and warn["percent"] == 86
    over = summarize([], P13_CATS, {P13_SHOP: 70_000_000}, pending={P13_SHOP: 80_000_000})["rows"][0]
    assert over["status"] == "exceeded" and over["remaining"] == -10_000_000


def test_summarize_pending_rolls_up():
    s = summarize([], P13_CATS, {}, pending={P13_BEAUTY: 30_000_000, P13_UNEXP: 5})
    rows = {r["category_id"]: r for r in s["rows"]}
    assert rows[P13_SHOP]["pending"] == 30_000_000 and rows[P13_SHOP]["own_pending"] == 0
    assert rows[P13_BEAUTY]["own_pending"] == 30_000_000
    assert s["total_pending"] == 0  # no budgets: no budgeted branch
    assert s["pending_all"] == 30_000_000 + 5


def test_summarize_without_pending_is_unchanged():
    txs = [("expense", 1_500_000, P13_SHOP)]
    s = summarize(txs, P13_CATS, {P13_SHOP: 2_000_000})
    shop = s["rows"][0]
    assert (shop["remaining"], shop["percent"], shop["pending"]) == (500_000, 75, 0)
    assert s["total_pending"] == 0 and s["total_remaining"] == 500_000


def test_paid_plus_pending_equals_amount_property():
    rnd = random.Random(13)
    items = _items13()
    for _ in range(200):
        pays = [{"id": i, "date": f"2026-12-{rnd.randint(1, 25):02d}", "month": "2026-12",
                 "amount": rnd.randint(0, 120_000_000)} for i in range(rnd.randint(0, 3))]
        alloc = _alloc13(items, pays)
        lines = {ln["key"]: ln for ln in pending_lines(items, alloc, ["2026-12"], True, "2026-12")}
        for it in items:
            if it["month"] != "2026-12":
                continue
            paid = alloc["paid"].get(it["key"], 0)
            assert paid + (lines[it["key"]]["pending"] if it["key"] in lines else 0) == it["amount"]


# ---------------------------------------------------------------- 016: paid for friends

from budgeting.summary import friends_adjustments, reduce_pending

F_CAT = 99
F_SHARES = [{"id": 1, "tx_id": 11, "category_id": F_CAT, "amount": 3_720_000},
            {"id": 2, "tx_id": 12, "category_id": F_CAT, "amount": 3_720_000}]


def test_friends_repaid_in_same_period_cancels_spending():
    adj = friends_adjustments(F_SHARES, [{"share_id": 1, "tx_id": 50, "amount": 3_720_000}],
                              {11: [("dec", 3_720_000)], 12: [("dec", 3_720_000)]})
    assert adj["expense"] == {"dec": {F_CAT: 3_720_000}}
    assert adj["income_skip"] == {50: 3_720_000} and adj["pending"] == {}


def test_friends_later_repayment_goes_to_original_period_and_partial():
    adj = friends_adjustments(F_SHARES, [{"share_id": 1, "tx_id": 50, "amount": 2_000_000},
                                         {"share_id": 2, "tx_id": 51, "amount": 3_720_000}],
                              {11: [("dec", 3_720_000)], 12: [("dec", 1_000_000), ("jan", 2_720_000)]})
    assert adj["expense"] == {"dec": {F_CAT: 3_000_000}, "jan": {F_CAT: 2_720_000}}
    assert adj["income_skip"] == {50: 2_000_000, 51: 3_720_000}


def test_friends_repaid_before_bill_paid_lowers_pending_never_below_zero():
    adj = friends_adjustments(F_SHARES, [{"share_id": 1, "tx_id": 50, "amount": 3_720_000}], {11: [("dec", 1_000_000)]})
    assert adj["expense"] == {"dec": {F_CAT: 1_000_000}} and adj["pending"] == {11: 2_720_000}
    lines = [{"tx_id": 11, "pending": 2_000_000, "category_id": F_CAT}, {"tx_id": 11, "pending": 720_000, "category_id": F_CAT},
             {"tx_id": 12, "pending": 500, "category_id": F_CAT}]
    assert [ln["pending"] for ln in reduce_pending(lines, adj["pending"])] == [500]
    # Links to unknown (deleted) shares are ignored.
    assert friends_adjustments(F_SHARES, [{"share_id": 7, "tx_id": 50, "amount": 1}], {})["income_skip"] == {}
