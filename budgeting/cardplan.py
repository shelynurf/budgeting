"""Card bill items, planned parts and bill allocation (feature 010). Pure functions over integer cents.

A card purchase never counts on its own date. Its plan ("billed in" this period or next month,
1..36 installments) turns it into card bill items, one per installment and month. Card bill
payments pay those items, oldest first; each paid amount then counts in the item's original
category, in the period of the payment.
"""

from .periods import add_months

MAX_PARTS = 36


def split(amount, n):
    """Split cents into n parts of whole Rupiah; the first part takes the remainder (and any cents)."""
    if not isinstance(n, int) or not 1 <= n <= MAX_PARTS:
        raise ValueError(f"Choose between 1 and {MAX_PARTS}.")
    if n == 1 and amount > 0:
        return [amount]
    base = (amount // (n * 100)) * 100
    if base <= 0:
        raise ValueError("Each part must be at least Rp 1.")
    return [amount - base * (n - 1)] + [base] * (n - 1)


def planned_parts(item):
    """Parts of a playground item: {item_id, k, n, month, amount, category_id, draft, note}."""
    n = item["months"]
    return [{"item_id": item["id"], "k": k, "n": n, "month": add_months(item["first_month"], k - 1),
             "amount": a, "category_id": item["category_id"], "draft": bool(item["draft"]),
             "note": item.get("note") or ""}
            for k, a in enumerate(split(item["amount"], n), start=1)]


def is_card_purchase(tx):
    return (tx["type"] == "expense" and bool(tx["paid_by_card"]) and not tx["card_payment"]
            and not tx.get("deleted_by"))


def _plan(tx):
    billing = tx.get("card_billing") or "this"
    n = tx.get("card_installments") or 1
    return billing, n


def bill_items(tx, purchase_month):
    """Card bill items of a card purchase (empty for anything else)."""
    if not is_card_purchase(tx):
        return []
    billing, n = _plan(tx)
    shift = 1 if billing == "next" else 0
    label = (tx.get("note") or tx.get("description") or "Card purchase").strip()
    try:
        amounts = split(tx["amount"], n)
    except ValueError:  # a plan that no longer fits the amount: bill it in one go
        amounts, n = [tx["amount"]], 1
    return [{"key": (tx["id"], k), "tx_id": tx["id"], "k": k, "n": n,
             "month": add_months(purchase_month, k - 1 + shift), "amount": a,
             "category_id": tx["category_id"], "purchase_date": tx["date"],
             "kind": "installment" if n > 1 else "single", "billing": billing,
             "label": f"{label} {k}/{n}" if n > 1 else label}
            for k, a in enumerate(amounts, start=1)]


def item_order(item):
    return (item["month"], item["purchase_date"], item["tx_id"], item["k"])


def allocate(items, payments):
    """Pay card bill items with card bill payments, oldest first, carrying unpaid items forward.

    items: bill items (see bill_items).
    payments: mappings with id, date, month, amount (bill payments that fall in a period).
    Each payment, in (date, id) order, pays unpaid items due in a month <= its month and bought on
    or before its date. Future items are never prepaid. Returns
    {"by_payment": {id: [(item_key, cents)]}, "remainder": {id: cents},
     "paid": {item_key: cents}, "paid_on": {item_key: date}}.
    """
    ordered = sorted(items, key=item_order)
    paid, paid_on, by_payment, remainder = {}, {}, {}, {}
    for p in sorted(payments, key=lambda p: (p["date"], p["id"])):
        left, used = p["amount"], []
        for it in ordered:
            if left <= 0:
                break
            if it["month"] > p["month"] or it["purchase_date"] > p["date"]:
                continue
            owed = it["amount"] - paid.get(it["key"], 0)
            if owed <= 0:
                continue
            take = min(owed, left)
            paid[it["key"]] = paid.get(it["key"], 0) + take
            paid_on[it["key"]] = p["date"]
            used.append((it["key"], take))
            left -= take
        by_payment[p["id"]] = used
        remainder[p["id"]] = left
    return {"by_payment": by_payment, "remainder": remainder, "paid": paid, "paid_on": paid_on}


def status(item, allocation):
    """'paid', 'partly' or 'awaiting' for one bill item."""
    got = allocation["paid"].get(item["key"], 0)
    return "paid" if got >= item["amount"] else ("partly" if got else "awaiting")
