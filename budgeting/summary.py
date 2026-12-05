"""Period summary, budget status and alert levels. Pure functions over integer cents."""

from . import tree
from .money import percent_used

OK, WARNING, FULL, EXCEEDED, NO_BUDGET = "ok", "warning", "full", "exceeded", "no_budget"
OVER = 101  # alert level above the budget; 100 means exactly the budget ("fully used", 018)


def alert_level(spent, budget):
    """Highest threshold reached: 0, 80, 100 (exactly the budget) or OVER (more than the budget).

    Uses exact integer math (79.99% is not 80%, Rp 0.01 over is over)."""
    if not budget or budget <= 0:
        return 0
    if spent > budget:
        return OVER
    if spent == budget:
        return 100
    if spent * 100 >= budget * 80:
        return 80
    return 0


def status_for(spent, budget):
    if not budget:
        return NO_BUDGET
    return {0: OK, 80: WARNING, 100: FULL, OVER: EXCEEDED}[alert_level(spent, budget)]


def summarize(transactions, expense_categories, budgets, pending=None):
    """Build a period summary with spending rolled up the category tree.

    transactions: iterable of (type, amount_cents, category_id)
    expense_categories: iterable of mappings with id, name, parent_id
    budgets: {category_id: amount_cents}
    pending: {category_id: cents} card amounts awaiting a bill in this period (feature 013).
    Rows come in tree order; `own` is the category's own spending, `spent` includes descendants.
    `remaining`, `percent` and `status` count spent + pending.
    """
    pending = pending or {}
    income = expense = 0
    own = {}
    for ttype, amount, cat in transactions:
        if ttype == "income":
            income += amount
        else:
            expense += amount
            own[cat] = own.get(cat, 0) + amount

    cats = tree.ordered(expense_categories)
    spent = {c["id"]: own.get(c["id"], 0) for c in cats}
    pend = {c["id"]: pending.get(c["id"], 0) for c in cats}
    for c in reversed(cats):  # children come after parents, so walk backwards to roll up
        if c["parent_id"] in spent:
            spent[c["parent_id"]] += spent[c["id"]]
            pend[c["parent_id"]] += pend[c["id"]]

    rows = []
    for c in cats:
        s, b, pn = spent[c["id"]], budgets.get(c["id"]), pend[c["id"]]
        used = s + pn
        rows.append({
            "category_id": c["id"], "name": c["name"], "path": c["path"], "parent_id": c["parent_id"],
            "depth": c["depth"], "has_children": c["has_children"], "ancestors": c["ancestors"],
            "own": own.get(c["id"], 0), "spent": s, "budget": b,
            "own_pending": pending.get(c["id"], 0), "pending": pn, "used": used,
            "remaining": (b - used) if b else None,
            "percent": percent_used(used, b) if b else None,
            "spent_percent": percent_used(s, b) if b else None,
            "status": status_for(used, b),
        })
    # Worst alert among each category's descendants, so a collapsed parent can still show it.
    rank = {OK: 0, NO_BUDGET: 0, FULL: 0, WARNING: 1, EXCEEDED: 2}
    for r in rows:
        r["child_alert"] = None
    by_id = {r["category_id"]: r for r in rows}
    for r in rows:
        if rank[r["status"]]:
            for a in r["ancestors"]:
                cur = by_id[a]["child_alert"]
                if cur is None or rank[r["status"]] > rank[cur]:
                    by_id[a]["child_alert"] = r["status"]
    # Count each branch once: only budgeted categories without a budgeted ancestor.
    top = [r for r in rows if r["budget"] and not any(budgets.get(a) for a in r["ancestors"])]
    total_budget = sum(r["budget"] for r in top)
    total_pending = sum(r["pending"] for r in top)
    return {
        "income": income,
        "expense": expense,
        "net": income - expense,
        "rows": rows,
        "total_budget": total_budget,
        "total_pending": total_pending,
        "pending_all": sum(r["pending"] for r in rows if r["depth"] == 0),
        "total_remaining": total_budget - sum(r["spent"] for r in top) - total_pending,
    }


def child_budget_overflows(expense_categories, budgets):
    """Budgeted parents whose nearest budgeted descendants add up to more than the parent's budget.

    Returns [(parent_id, parent_budget, children_total)].
    """
    cats = tree.ordered(expense_categories)
    out = []
    for c in cats:
        if not budgets.get(c["id"]):
            continue
        nearest = [d for d in cats if c["id"] in d["ancestors"] and budgets.get(d["id"])
                   and not any(budgets.get(a) for a in d["ancestors"][d["ancestors"].index(c["id"]) + 1:])]
        total = sum(budgets[d["id"]] for d in nearest)
        if total > budgets[c["id"]]:
            out.append((c["id"], budgets[c["id"]], total))
    return out


def alert_changes(levels, shown):
    """Decide which alerts to pop up and which records to clear.

    levels: {category_id: 0|80|100|OVER} current levels
    shown: set of (category_id, threshold) already popped up this period
    Returns (to_show, to_record, to_clear):
      to_show   - (category_id, threshold) to pop up now, highest new one per category
      to_record - (category_id, threshold) records to add
      to_clear  - records whose threshold is no longer reached, so a later crossing
                  alerts again
    """
    to_show, to_record, to_clear = [], [], []
    for cat, level in levels.items():
        new = [t for t in (80, 100, OVER) if t <= level and (cat, t) not in shown]
        if new:
            to_show.append((cat, max(new)))
            to_record.extend((cat, t) for t in new)
    for cat, t in shown:
        if levels.get(cat, 0) < t:
            to_clear.append((cat, t))
    return to_show, to_record, to_clear


SLICE_SLOTS = 7  # validated categorical slots; anything beyond folds into "Other"


def expense_by_root(rows, max_slices=SLICE_SLOTS):
    """Expense per top-level category (descendants included), largest first, for a pie chart.

    rows: summarize()["rows"]. Categories beyond `max_slices` are merged into one "Other" slice.
    Each slice: {category_id, name, amount, permille, slot}; amounts sum to the period's expenses.
    `slot` (1..7, None for Other) follows the category's name order, not its rank, so a category
    keeps its color when amounts change.
    """
    roots = [r for r in rows if r["depth"] == 0 and r["spent"] > 0]
    roots.sort(key=lambda r: (-r["spent"], r["name"].lower()))
    shown = roots if len(roots) <= max_slices else roots[:max_slices - 1]
    rest = roots[len(shown):]
    slots = {r["category_id"]: i + 1 for i, r in enumerate(sorted(shown, key=lambda r: r["name"].lower()))}
    slices = [{"category_id": r["category_id"], "name": r["name"], "amount": r["spent"],
               "slot": slots[r["category_id"]]} for r in shown]
    if rest:
        slices.append({"category_id": None, "name": f"Other ({len(rest)} categories)",
                       "amount": sum(r["spent"] for r in rest), "slot": None})
    total = sum(s["amount"] for s in slices)
    for s, pm in zip(slices, _largest_remainder([s["amount"] for s in slices], 1000)):
        s["permille"] = pm  # shares in tenths of a percent that add up to exactly 100.0%
    return slices


def _largest_remainder(values, scale):
    total = sum(values)
    if not total:
        return [0] * len(values)
    raw = [v * scale for v in values]
    base = [r // total for r in raw]
    order = sorted(range(len(values)), key=lambda i: -(raw[i] % total))
    for i in order[:scale - sum(base)]:
        base[i] += 1
    return base


def donut_paths(slices, cx=100, cy=100, outer=92, inner=58):
    """SVG path data for each slice of a donut chart (pure geometry, angles clockwise from 12 o'clock)."""
    import math
    total = sum(s["amount"] for s in slices)
    out, start = [], 0.0
    for s in slices:
        if not total:
            break
        sweep = 2 * math.pi * s["amount"] / total
        end = start + sweep
        if sweep >= 2 * math.pi - 1e-9:  # a single full slice: two half arcs
            d = (f"M{cx} {cy - outer} A{outer} {outer} 0 1 1 {cx} {cy + outer} A{outer} {outer} 0 1 1 {cx} {cy - outer} "
                 f"M{cx} {cy - inner} A{inner} {inner} 0 1 0 {cx} {cy + inner} A{inner} {inner} 0 1 0 {cx} {cy - inner} Z")
        else:
            large = 1 if sweep > math.pi else 0
            p = lambda r, a: (round(cx + r * math.sin(a), 3), round(cy - r * math.cos(a), 3))
            (x1, y1), (x2, y2) = p(outer, start), p(outer, end)
            (x3, y3), (x4, y4) = p(inner, end), p(inner, start)
            d = (f"M{x1} {y1} A{outer} {outer} 0 {large} 1 {x2} {y2} "
                 f"L{x3} {y3} A{inner} {inner} 0 {large} 0 {x4} {y4} Z")
        out.append({**s, "d": d})
        start = end
    return out


def legacy_card_offsets(transactions):
    """Frozen 005 rule, used only for the 010 upgrade notice. Credit card offsetting within one period.

    transactions: mappings with id, date, type, amount, paid_by_card, card_payment.
    Card purchases (expenses flagged paid_by_card) are allocated to card bill payments
    (expenses flagged card_payment) in date order; a payment is never reduced below zero.
    Returns {"covered": {payment_id: cents}, "purchases": cents, "payments": cents, "uncovered": cents}.
    """
    purchases = sum(t["amount"] for t in transactions
                    if t["type"] == "expense" and t["paid_by_card"] and not t["card_payment"])
    payments = sorted((t for t in transactions if t["type"] == "expense" and t["card_payment"]),
                      key=lambda t: (t["date"], t["id"]))
    remaining, covered = purchases, {}
    for p in payments:
        take = min(p["amount"], remaining)
        if take:
            covered[p["id"]] = take
        remaining -= take
    return {"covered": covered, "purchases": purchases,
            "payments": sum(p["amount"] for p in payments), "uncovered": remaining}


def legacy_effective_transactions(transactions, card_category_id=None):
    """Frozen 005 rule, used only for the 010 upgrade notice. (type, effective_amount, category_id) plus offset info.

    A card bill payment counts only its remainder (amount minus the card purchases it covers), and
    that remainder goes to `card_category_id` (the "Credit Card" category) when given.
    """
    info = legacy_card_offsets(transactions)
    out = []
    for t in transactions:
        amount = t["amount"] - info["covered"].get(t["id"], 0)
        if amount > 0:
            cat = card_category_id if (t["card_payment"] and t["type"] == "expense" and card_category_id) \
                else t["category_id"]
            out.append((t["type"], amount, cat))
    return out, info


def income_rows(transactions, income_categories, expected):
    """Income per category for the Budgets tab and the max budget (feature 012).

    transactions: iterable of (type, amount_cents, category_id); only income rows are used.
    income_categories: mappings with id, name, parent_id.
    expected: {category_id: cents}; ids that aren't income categories are ignored.
    Each row's `received` includes its descendants. A category counts toward the max budget with
    max(expected, received) at the top-most level that has an expected amount; income in
    categories outside any expected branch counts as received.
    """
    own = {}
    for ttype, amount, cat in transactions:
        if ttype == "income":
            own[cat] = own.get(cat, 0) + amount
    cats = tree.ordered(income_categories)
    ids = {c["id"] for c in cats}
    exp = {k: v for k, v in expected.items() if k in ids and v}
    received = {c["id"]: own.get(c["id"], 0) for c in cats}
    for c in reversed(cats):
        if c["parent_id"] in received:
            received[c["parent_id"]] += received[c["id"]]

    rows = []
    for c in cats:
        e, r = exp.get(c["id"]), received[c["id"]]
        rows.append({
            "category_id": c["id"], "name": c["name"], "path": c["path"], "parent_id": c["parent_id"],
            "depth": c["depth"], "ancestors": c["ancestors"], "has_children": c["has_children"],
            "received": r, "expected": e, "counted": max(e or 0, r),
            "short": max(0, e - r) if e else 0,
        })
    top = [r for r in rows if r["expected"] and not any(exp.get(a) for a in r["ancestors"])]
    covered = {r["category_id"] for r in top}
    covered |= {r["category_id"] for r in rows if any(a in covered for a in r["ancestors"])}
    loose = sum(own.get(r["category_id"], 0) for r in rows if r["category_id"] not in covered)
    return {
        "rows": rows,
        "max_budget": sum(r["counted"] for r in top) + loose,
        "expected_total": sum(r["expected"] for r in top),
        "received_total": sum(own.get(c["id"], 0) for c in cats),
        "short_total": sum(r["short"] for r in top),
    }


def max_budget_summary(max_budget, total_budget, spent, committed=0):
    """Compare expense budgets and spending with the period's income (feature 012).

    Returns None when there is no income to compare with.
    """
    if not max_budget or max_budget <= 0:
        return None
    return {
        "max_budget": max_budget, "budgeted": total_budget, "unallocated": max_budget - total_budget,
        "spent": spent, "left": max_budget - spent,
        "committed": committed, "left_after_card": max_budget - spent - committed,
        "over_allocated": total_budget > max_budget, "overspent": spent > max_budget,
        "will_overspend": committed > 0 and spent + committed > max_budget,
        "level": alert_level(spent, max_budget), "percent": percent_used(spent, max_budget),
        "budgeted_percent": percent_used(total_budget, max_budget),
    }


# ---------------------------------------------------------------- credit card, feature 010

def card_spending(transactions, allocation, items_by_key, card_category_id=None):
    """(type, amount, category_id) rows for summarize() for one period, under the 010 card rule.

    transactions: the period's rows (id, type, amount, category_id, paid_by_card, card_payment).
    Card purchases count nothing. Each card bill payment counts what it paid, in each item's
    original category, plus its unpaid remainder under `card_category_id` (else its own category).
    """
    out = []
    for t in transactions:
        if t["type"] == "expense" and t["paid_by_card"] and not t["card_payment"]:
            continue
        if t["type"] == "expense" and t["card_payment"]:
            for key, cents in allocation["by_payment"].get(t["id"], []):
                out.append(("expense", cents, items_by_key[key]["category_id"]))
            rest = allocation["remainder"].get(t["id"], t["amount"])
            if rest > 0:
                out.append(("expense", rest, card_category_id or t["category_id"]))
            continue
        out.append((t["type"], t["amount"], t["category_id"]))
    return out


def card_panel(months, items, allocation, start=None, pay_dates=None):
    """Credit card bill figures for a period that belongs to `months` (may be empty).

    due: items due in those months. carried: what older items still owed when the period started
    (`start`, with `pay_dates` {payment_id: date}); without `start`, what they still owe now.
    paid: what was paid of the due items, plus what was paid of the carried amount.
    awaiting: due + carried - paid. lines: those items, oldest first, with paid and status.
    """
    months = set(months)
    first = min(months) if months else None
    before = {}
    if start and pay_dates:
        for pid, used in allocation["by_payment"].items():
            if pay_dates.get(pid, "9999") < start:
                for key, cents in used:
                    before[key] = before.get(key, 0) + cents
    lines = []
    due = carried = paid = 0
    for it in sorted(items, key=lambda i: (i["month"], i["purchase_date"], i["tx_id"], i["k"])):
        got = allocation["paid"].get(it["key"], 0)
        if it["month"] in months:
            due += it["amount"]
            paid += got
        elif first and it["month"] < first:
            prior = before.get(it["key"], 0) if start else got
            owed = it["amount"] - prior
            if owed <= 0:
                continue
            carried += owed
            paid += got - prior
        else:
            continue
        lines.append({**it, "paid": got, "paid_on": allocation["paid_on"].get(it["key"]),
                      "status": "paid" if got >= it["amount"] else ("partly" if got else "awaiting"),
                      "carried": it["month"] not in months})
    return {"due": due, "paid": paid, "carried": carried, "awaiting": due + carried - paid, "lines": lines}


def effective_budgets(own, additions):
    """own budgets {category_id: cents} plus additions [(category_id, cents)]."""
    out = dict(own)
    for cat, cents in additions:
        out[cat] = out.get(cat, 0) + cents
    return out


# ---------------------------------------------------------------- pending card amounts, feature 013

def pending_lines(items, allocation, months, is_current, first_current_month=None, is_future=False):
    """Card bill items still (partly) unpaid that count as pending in one period.

    items: card bill items (cardplan.bill_items); allocation: cardplan.allocate() result.
    months: the period's months. An ended period (neither current nor future) has none.
    The current period also takes unpaid items billed before `first_current_month` (carried).
    Each line is the item plus `paid`, `pending` (> 0) and `carried`.
    """
    if not (is_current or is_future):
        return []
    months = set(months)
    out = []
    for it in sorted(items, key=lambda i: (i["month"], i["purchase_date"], i["tx_id"], i["k"])):
        carried = bool(is_current and first_current_month and it["month"] < first_current_month)
        if it["month"] not in months and not carried:
            continue
        paid = allocation["paid"].get(it["key"], 0)
        if it["amount"] - paid > 0:
            out.append({**it, "paid": paid, "pending": it["amount"] - paid, "carried": carried})
    return out


def pending_by_category(lines):
    """{category_id: pending cents} from pending_lines()."""
    out = {}
    for ln in lines:
        out[ln["category_id"]] = out.get(ln["category_id"], 0) + ln["pending"]
    return out


# ---------------------------------------------------------------- paid for friends, feature 016

def friends_adjustments(shares, repayments, counted):
    """How friends' repayments change the period numbers (pure; integer cents).

    shares: mappings with id, tx_id, category_id, amount (a friend's part of a purchase).
    repayments: links with share_id, tx_id (the incoming transfer), amount.
    counted: {share tx_id: [(period_id, cents), ...]} where that share counted as expense, oldest
        first (a plain purchase: its own period; a card purchase: the bill-payment periods, 010).
    A repayment is not income. It lowers the share's spending in the period(s) where the share
    counted, oldest first and never below 0 (owner's choice: the original purchase period); what
    is left lowers the share's still-pending card amount (013).
    Returns {"expense": {period_id: {category_id: cents}}, "pending": {share tx_id: cents},
             "income_skip": {repayment tx_id: cents}} (all positive amounts to subtract).
    """
    by_share = {s["id"]: s for s in shares}
    repaid, skip = {}, {}
    for r in repayments:
        if r["share_id"] not in by_share:
            continue
        repaid[r["share_id"]] = repaid.get(r["share_id"], 0) + r["amount"]
        skip[r["tx_id"]] = skip.get(r["tx_id"], 0) + r["amount"]
    expense, pending = {}, {}
    for sid, total in repaid.items():
        s = by_share[sid]
        left = min(total, s["amount"])
        for pid, cents in counted.get(s["tx_id"], []):
            if left <= 0:
                break
            take = min(cents, left)
            cats = expense.setdefault(pid, {})
            cats[s["category_id"]] = cats.get(s["category_id"], 0) + take
            left -= take
        if left > 0:
            pending[s["tx_id"]] = pending.get(s["tx_id"], 0) + left
    return {"expense": expense, "pending": pending, "income_skip": skip}


def reduce_pending(lines, by_tx):
    """Lower pending card lines (013) by repaid amounts per purchase tx_id; drops lines that reach 0."""
    left = dict(by_tx)
    out = []
    for ln in lines:
        cut = min(left.get(ln["tx_id"], 0), ln["pending"])
        if cut:
            left[ln["tx_id"]] -= cut
            ln = {**ln, "pending": ln["pending"] - cut, "repaid": cut}
        if ln["pending"] > 0:
            out.append(ln)
    return out
