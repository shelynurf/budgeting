"""Flask web app: all screens of the Phase 1 budgeting app."""

import json
import re
import mimetypes
import secrets
import sqlite3
import uuid
from datetime import date, datetime

from flask import (Flask, abort, current_app, flash, g, has_request_context, jsonify, redirect, render_template,
                   request, session, url_for)

from . import auth as AUTH, cardplan, charts, db, google_auth as GA, periods as P, reconcile as R, rules as RULES, statements, tree
from .money import AmountError, format_idr, format_short, parse_amount, to_input
from .summary import (OVER, alert_changes, alert_level, card_panel, card_spending, child_budget_overflows, donut_paths,
                      effective_budgets, expense_by_root, friends_adjustments, income_rows, legacy_effective_transactions,
                      reduce_pending,
                      pending_by_category, pending_lines,
                      max_budget_summary, summarize)

TYPES = ("expense", "income")
PLAYGROUND_TYPES = ("expense", "income")  # 012: income can be planned too
PLAYGROUND_CATEGORY_ERROR = "Choose a category."
mimetypes.add_type("application/manifest+json", ".webmanifest")  # not known on every OS


def create_app(db_file=None, lan=False):
    app = Flask(__name__)
    app.config["SECRET_KEY"] = secrets.token_hex(32)
    app.config["MAX_CONTENT_LENGTH"] = 20 * 1024 * 1024
    app.config["DB_FILE"] = db_file
    app.config["RULES_FILE"] = db.rules_path(db_file)

    with db.connect(db_file) as conn:
        upgrades = db.init(conn)
        ensure_rules_file(conn, app.config["RULES_FILE"])
        if "card_plan" in (upgrades or ()):
            write_upgrade_notice(conn)

    app.jinja_env.filters["idr"] = format_idr
    app.jinja_env.filters["idr_short"] = format_short
    app.jinja_env.filters["amount_input"] = to_input
    app.jinja_env.filters["month_label"] = month_label
    # 029: [[start, end, "Dec 2026"], ...] so the card preview can name a purchase's period month.
    app.jinja_env.filters["period_months"] = lambda plist: [
        [str(p["start"]), str(p["end"]) if p["end"] else None, p["suggest"]] for p in plist]
    app.jinja_env.filters["day_label"] = lambda d: _d(d).strftime("%a, %d %b") if d else ""
    app.jinja_env.filters["nice_date"] = lambda d: _d(d).strftime("%d %b %Y") if d else ""
    app.jinja_env.globals["csrf_token"] = _csrf_token
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["LOGIN_REQUIRED"] = False

    @app.before_request
    def _open_db():
        g.conn = db.connect(app.config["DB_FILE"])

    if lan:
        from . import auth
        auth.install(app)

    @app.before_request
    def _before():
        sync_rule_deletions(g.conn)
        if request.method == "POST":
            sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")
            if not sent or sent != session.get("csrf"):
                abort(400, "Invalid form token. Please reload the page and try again.")

    @app.teardown_request
    def _teardown(exc):
        conn = g.pop("conn", None)
        if conn is not None:
            conn.close()

    @app.context_processor
    def _ctx():
        ui = ui_prefs()
        if "conn" not in g:
            return {"ui": ui, "nav_items": []}
        plist, selected = period_context()
        role = AUTH.current_role()
        name = profile_name(g.conn)
        return {"periods_nav": plist, "selected_period": selected, "ui": ui, "role": role,
                "nav_items": nav_items(g.conn, selected), "display_name": name}

    register_routes(app)
    return app


# ---------------------------------------------------------------- navigation & per-device UI (feature 014)

THEMES = ("system", "light", "dark")
UI_COOKIE_AGE = 400 * 24 * 3600
NAV = [  # (endpoint, label, icon, group heading shown before it, endpoints that mark it active)
    ("dashboard", "Dashboard", "dashboard", None, ("dashboard",)),
    ("transactions", "Transactions", "transactions", None, ("transactions", "edit_transaction", "split_transaction")),
    ("budgets_page", "Budgets", "budgets", None, ("budgets_page",)),
    ("playground", "Playground", "playground", None, ("playground", "edit_planned")),
    ("import_page", "Import", "import", None, ("import_page", "review_import")),
    ("periods_page", "Periods", "periods", "Manage", ("periods_page",)),
    ("categories_page", "Categories", "categories", None, ("categories_page",)),
    ("owed_page", "Owed to me", "owed", None, ("owed_page", "share_transaction", "link_repayment")),
]


def ui_prefs():
    """Theme and sidebar state for this device, from cookies (no account needed)."""
    theme = request.cookies.get("ui_theme") if has_request_context() else None
    theme = theme if theme in THEMES else "system"
    collapsed = has_request_context() and request.cookies.get("ui_nav") == "collapsed"
    return {"theme": theme, "collapsed": collapsed, "dark_now": theme == "dark"}


def nav_items(conn, selected):
    over = 0
    if selected:
        try:
            over = sum(1 for r in period_summary(conn, selected)["rows"]
                       if r["status"] == "exceeded" and r["depth"] == 0)
        except Exception:  # the menu must never break a page
            over = 0
    try:
        owing = sum(1 for s in db.all_shares(conn) if s["owed"] > 0)
    except Exception:
        owing = 0
    counts = {"budgets_page": over, "owed_page": owing}
    return [{"endpoint": e, "label": label, "icon": ic, "group": grp, "active": act,
             "count": counts.get(e, 0), "count_kind": "owed" if e == "owed_page" else "over"}
            for e, label, ic, grp, act in NAV]


def profile_name(conn, fallback=True):
    """Each account has its own name (017): members keep theirs in `members`, the owner in settings."""
    if AUTH.current_role() == "member":
        m = db.member(conn, session.get("email")) or {}
        own = m.get("display_name") or ""
        return own or ((session.get("name") or session.get("email") or "") if fallback else "")
    own = get_setting(conn, "display_name", "")
    if not own and fallback and session.get("via") == "google":
        return session.get("name") or session.get("email") or ""
    return own


def get_setting(conn, key, default=None):
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row[0] if row else default


def set_setting(conn, key, value):
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))
    conn.commit()


def safe_next(value, fallback="/"):
    value = value or ""
    return value if value.startswith("/") and not value.startswith("//") else fallback


def ensure_rules_file(conn, path):
    """Create the rules file with the default rules the first time the app runs."""
    if path.exists():
        return
    expense = db.categories(conn, "expense")

    def find_or_create(refs, name, parent_ref=None):
        for ref in refs:
            cat = RULES.resolve(expense, ref)
            if cat:
                return cat["path"]
        parent = RULES.resolve(expense, parent_ref) if parent_ref else None
        conn.execute("INSERT INTO categories (name, type, parent_id) VALUES (?, 'expense', ?)",
                     (name, parent["id"] if parent else None))
        conn.commit()
        return (parent["path"] + tree.SEP if parent else "") + name

    eating = find_or_create(["Food > Eating Out", "Eating Out"], "Eating Out", "Food")
    expense = db.categories(conn, "expense")
    transport = find_or_create(["Transport", "Transportation"], "Transportation")
    RULES.save(path, [{"origin": None, "rules": RULES.default_rules(" > ".join(RULES.split_path(eating)),
                                                               " > ".join(RULES.split_path(transport)))}])


def reapply_candidates(conn):
    return [dict(r) for r in conn.execute(
        "SELECT t.id, t.description, t.type, t.category_id, t.split_group, t.deleted_by, t.keep_override, "
        "t.card_payment, s.source "
        "FROM transactions t JOIN statement_rows s ON s.id = t.statement_row_id")]


def reapply_plan(conn):
    checked, _ = current_rules(conn)
    fallback = {db.fallback_category_id(conn, t) for t in TYPES}
    return RULES.plan_reapply(checked, reapply_candidates(conn), fallback)


def restore(conn, ids):
    if ids:
        conn.executemany("UPDATE transactions SET deleted_by = NULL, deleted_at = NULL WHERE id = ?", [(i,) for i in ids])


def sync_rule_deletions(conn):
    """When the rules file changed since the last check, bring back rule-hidden rows that no rule ignores now."""
    path = current_app.config["RULES_FILE"]
    try:
        mtime = path.stat().st_mtime
    except FileNotFoundError:
        mtime = None
    if current_app.config.get("RULES_SYNCED") == mtime:
        return 0
    current_app.config["RULES_SYNCED"] = mtime
    ids = reapply_plan(conn)["restore"]
    restore(conn, ids)
    conn.commit()
    if ids:
        flash(f"{len(ids)} transaction(s) hidden by an ignore rule are visible again, because no rule ignores them now.",
              "success")
    return len(ids)


def current_rules(conn):
    """(checked rules, error) from the JSON file, re-read when it changes."""
    groups, error = RULES.load(current_app.config["RULES_FILE"])
    return RULES.check_groups(groups, db.categories(conn)), error


def _csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


def today():
    """Today's date. Tests replace it to pin the current period (feature 013)."""
    return date.today()


def _d(value):
    return value if isinstance(value, date) else date.fromisoformat(value)


# ---------------------------------------------------------------- periods helpers

def period_list(conn):
    rows = db.periods(conn)
    explicit = {r["start_date"]: r["end_date"] for r in rows}
    ids = {r["start_date"]: r["id"] for r in rows}
    names = {r["start_date"]: (r["name"] if "name" in r.keys() else "") or "" for r in rows}
    out = []
    for start, end in P.ranges([(_d(r["start_date"]), _d(r["end_date"]) if r["end_date"] else None) for r in rows]):
        key = start.isoformat()
        dates = f"{start:%d %b %Y} – " + (f"{end:%d %b %Y}" if end else "now")
        short = f"{start:%d %b} – " + (f"{end:%d %b %Y}" if end else "now")
        name = names[key]
        out.append({
            "id": ids[key], "start": key, "end": end.isoformat() if end else None,
            "explicit_end": explicit[key],
            # 027: a named period shows its name; its dates stay available as `dates`.
            "label": name or dates, "name": name, "dates": dates,
            "picker": f"{name} · {short}" if name else dates,
            "suggest": (end or P.nominal_end(start)).strftime("%b %Y"),
            **P.day_info(start, end),
        })
    return out


def _ranges(plist):
    return [(_d(p["start"]), _d(p["end"]) if p["end"] else None) for p in plist]


def period_name(form):
    """027: a period's optional name, trimmed and at most 40 characters."""
    return " ".join((form.get("name") or "").split())[:40]


def period_context():
    """All periods plus the selected one (from ?period=, then session, then current)."""
    plist = period_list(g.conn)
    if not plist:
        return plist, None
    wanted = request.args.get("period", type=int) or session.get("period_id")
    selected = next((p for p in plist if p["id"] == wanted), None)
    if selected is None:
        selected = plist[P.current_index(_ranges(plist))]
    if request.args.get("period", type=int):
        session["period_id"] = selected["id"]
    return plist, selected


def no_period_info(conn, plist):
    """(count, earliest date, latest date) of transactions that fall in no period."""
    rows = db.transactions_between(conn, outside=[(p["start"], p["end"]) for p in plist])
    if not rows:
        return 0, None, None
    dates = sorted(r["date"] for r in rows)
    return len(rows), dates[0], dates[-1]


def category_paths(conn):
    return {c["id"]: c["path"] for c in db.categories(conn)}


# ---------------------------------------------------------------- summary & alerts

def friends_state(conn, plist=None):
    """Shares, repayments and their effect on period numbers (feature 016). Cached like card_state."""
    key = (id(conn), conn.total_changes)
    if has_request_context() and g.get("friends_state_key") == key:
        return g.friends_state
    plist = period_list(conn) if plist is None else plist
    rng = _ranges(plist)
    pid_of = lambda d: (lambda i: plist[i]["id"] if i is not None else None)(P.index_for_date(rng, _d(d)))
    shares, links = db.all_shares(conn), db.all_repayments(conn)
    counted = {}
    if shares:
        card = card_state(conn, plist)
        share_tx = {s["tx_id"] for s in shares}
        for s in shares:
            if not s["paid_by_card"]:
                pid = pid_of(s["date"])
                counted[s["tx_id"]] = [(pid, s["amount"])] if pid else []
        paid = []
        for pay_id, used in card["allocation"]["by_payment"].items():
            for k, cents in used:
                tx = card["by_key"][k]["tx_id"]
                if tx in share_tx:
                    paid.append((card["pay_dates"][pay_id], pay_id, tx, cents))
        for d, _, tx, cents in sorted(paid):
            pid = pid_of(d)
            if pid:
                counted.setdefault(tx, []).append((pid, cents))
    state = {"shares": shares, "links": links, "adj": friends_adjustments(shares, links, counted)}
    if has_request_context():
        g.friends_state, g.friends_state_key = state, key
    return state


def period_summary(conn, period):
    state = card_state(conn)
    friends = friends_state(conn)["adj"]
    txs = period_transactions(conn, period)
    if friends["income_skip"]:  # linked repayments are not income (016)
        txs = [dict(t, amount=t["amount"] - friends["income_skip"].get(t["id"], 0)) if t["type"] == "income" else t
               for t in txs]
        txs = [t for t in txs if t["amount"] > 0]
    card_cat = db.card_category_id(conn) if any(t["card_payment"] for t in txs) else None
    effective = card_spending(txs, state["allocation"], state["by_key"], card_cat)
    effective += [("expense", -cents, cat) for cat, cents in friends["expense"].get(period["id"], {}).items()]
    budgets = effective_budgets(period_budgets(conn, period["id"]),
                                budget_additions(conn, period) + budget_additions(conn, period, "income"))
    months = state["months"].get(period["id"], [])
    when, first_current = period_timing(conn, period)
    lines = pending_lines(state["items"], state["allocation"], months, when == "current", first_current,
                          when == "future")
    if friends["pending"]:
        lines = reduce_pending(lines, friends["pending"])
    s = summarize(effective, db.categories(conn, "expense"), budgets, pending_by_category(lines))
    paths = category_paths(conn)
    s["pending_lines"] = [dict(ln, category_path=paths.get(ln["category_id"], "?")) for ln in lines]
    s["timing"] = when
    s["unpaid_notes"] = [] if when != "ended" else [
        {**i, "paid": state["allocation"]["paid"].get(i["key"], 0), "category_path": paths.get(i["category_id"], "?")}
        for i in sorted(state["items"], key=cardplan.item_order)
        if i["month"] in months and state["allocation"]["paid"].get(i["key"], 0) < i["amount"]]
    s["card"] = card_panel(months, state["items"], state["allocation"], period["start"], state["pay_dates"])
    s["card"]["bought"] = sum(t["amount"] for t in txs if cardplan.is_card_purchase(t))
    s["months"] = months
    s["income_rows"] = income_rows(effective, db.categories(conn, "income"), budgets)
    s["max"] = max_budget_summary(s["income_rows"]["max_budget"], s["total_budget"], s["expense"],
                                  s["pending_all"])
    return s


def period_timing(conn, period):
    """('ended' | 'current' | 'future', first month of the current period) for pending card amounts."""
    plist = period_list(conn)
    if not plist:
        return "current", None
    cur = plist[P.current_index(_ranges(plist), today())]
    first = min(card_state(conn, plist)["months"].get(cur["id"], []) or [None], key=lambda m: m or "")
    if period["id"] == cur["id"]:
        return "current", first
    return ("future" if period["start"] > cur["start"] else "ended"), first


def period_card_lines(conn, plist, period=None):
    """025: card bill items billed in `period` (all unpaid items when None), with payment status.

    The current period also lists earlier items that are still unpaid (carried). Each line is the
    bill item plus paid, pending, status ('paid' | 'partly' | 'awaiting'), paid_on and carried.
    """
    state = card_state(conn, plist)
    alloc = state["allocation"]
    months, first, current = set(), None, False
    if period is not None:
        months = set(state["months"].get(period["id"], []))
        timing, first = period_timing(conn, period)
        current = timing == "current"
    out = []
    for it in sorted(state["items"], key=cardplan.item_order):
        paid = alloc["paid"].get(it["key"], 0)
        pending = it["amount"] - paid
        carried = bool(current and first and it["month"] < first and pending > 0)
        if period is None:
            if pending <= 0:
                continue
        elif it["month"] not in months and not carried:
            continue
        out.append({**it, "paid": paid, "pending": max(pending, 0), "carried": carried,
                    "status": cardplan.status(it, alloc), "paid_on": alloc["paid_on"].get(it["key"])})
    return out


BILL_HINT = re.compile(r"kartu\s*kredit|credit\s*card|bca\s*card|pembayaran\s*kartu|cc\s*payment", re.I)


def bill_check(conn, plist, period):
    """030: the selected period's card bill: its own items, leftover carried in from earlier months,
    the bill payments made in it (with what each paid) and hints for finding a gap."""
    state = card_state(conn, plist)
    alloc, by_key = state["allocation"], state["by_key"]
    months = sorted(state["months"].get(period["id"], []))
    if not months:
        return None
    first, last = months[0], months[-1]
    pay_month = {}
    rng, today_ = _ranges(plist), today()
    pm = P.period_months(rng, today_)
    for t in conn.execute("SELECT id, date, amount, note, description FROM transactions WHERE card_payment = 1 "
                          "AND type = 'expense' AND deleted_by IS NULL ORDER BY date, id"):
        if P.index_for_date(rng, _d(t["date"])) is not None:
            pay_month[t["id"]] = (P.date_month(rng, _d(t["date"]), today_, pm), dict(t))
    before, during = {}, {}
    for pid, used in alloc["by_payment"].items():
        m = pay_month.get(pid, (None,))[0]
        if m is None:
            continue
        target = before if m < first else during if m <= last else None
        if target is None:
            continue
        for key, cents in used:
            target[key] = target.get(key, 0) + cents
    own, leftover = [], {}
    for it in sorted(state["items"], key=cardplan.item_order):
        if it["month"] > last:
            continue
        start = it["amount"] - before.get(it["key"], 0)
        if it["month"] < first and start <= 0:
            continue
        here = during.get(it["key"], 0)
        line = {**it, "due": start, "paid_here": here, "unpaid": start - here,
                "paid_total": alloc["paid"].get(it["key"], 0), "paid_on": alloc["paid_on"].get(it["key"])}
        line["paid_later"] = line["unpaid"] > 0 and line["paid_total"] >= it["amount"]
        if it["month"] >= first:
            own.append(line)
        else:
            leftover.setdefault(it["month"], []).append(line)
    sums = lambda ls: {"due": sum(l["due"] for l in ls), "paid": sum(l["paid_here"] for l in ls),
                       "unpaid": sum(l["unpaid"] for l in ls)}
    groups = [{"month": m, "lines": ls, **sums(ls)} for m, ls in sorted(leftover.items())]
    payments = []
    for pid, (m, t) in pay_month.items():
        if not (first <= m <= last):
            continue
        parts = {}
        for key, cents in alloc["by_payment"].get(pid, []):
            parts[by_key[key]["month"]] = parts.get(by_key[key]["month"], 0) + cents
        payments.append({**t, "parts": sorted(parts.items()), "rest": alloc["remainder"].get(pid, 0)})
    payments.sort(key=lambda p: (p["date"], p["id"]))
    all_lines = own + [l for g_ in groups for l in g_["lines"]]
    total = sum(l["due"] for l in all_lines)
    paid_toward = sum(l["paid_here"] for l in all_lines)
    # Hints: unmarked transfers that look like bill payments; purchases after the last payment.
    unmarked = [dict(t) for t in conn.execute(
        "SELECT id, date, amount, note, description FROM transactions WHERE type = 'expense' AND card_payment = 0 "
        "AND paid_by_card = 0 AND deleted_by IS NULL AND date >= ? AND (? IS NULL OR date <= ?) ORDER BY date",
        (period["start"], period["end"], period["end"]))
        if BILL_HINT.search(f"{t['note'] or ''} {t['description'] or ''}")]
    last_pay = payments[-1]["date"] if payments else None
    late = [l for l in own if l["unpaid"] > 0 and last_pay and l["purchase_date"] > last_pay]
    outside = conn.execute("SELECT COUNT(*) FROM transactions WHERE card_payment = 1 AND deleted_by IS NULL").fetchone()[0] \
        - len(pay_month)
    return {"months": months, "own": own, "own_sum": sums(own), "groups": groups,
            "leftover": sum(g_["due"] for g_ in groups), "total": total, "paid_toward": paid_toward,
            "unpaid": total - paid_toward, "payments": payments, "paid": sum(p["amount"] for p in payments),
            "overpaid": sum(p["rest"] for p in payments), "unmarked": unmarked, "late": late,
            "outside": max(outside, 0), "last_pay": last_pay}


TX_PLAN_COLS = ("id, date, type, amount, category_id, note, description, paid_by_card, card_payment, "
                "card_billing, card_installments, deleted_by")


def period_transactions(conn, period):
    return [dict(r) for r in conn.execute(
        f"SELECT {TX_PLAN_COLS} FROM transactions "
        "WHERE deleted_by IS NULL AND date >= ? AND (? IS NULL OR date <= ?)",
        (period["start"], period["end"], period["end"]))]


def card_state(conn, plist=None):
    """Credit card bill items and their allocation over the whole history (feature 010).

    Cached per request until the connection writes again.
    """
    key = (id(conn), conn.total_changes)
    if has_request_context() and g.get("card_state_key") == key:
        return g.card_state
    plist = period_list(conn) if plist is None else plist
    rng, today_ = _ranges(plist), today()
    pm = P.period_months(rng, today_)
    month_of_date = lambda d: P.date_month(rng, _d(d), today_, pm)
    items = []
    for t in conn.execute(f"SELECT {TX_PLAN_COLS} FROM transactions WHERE paid_by_card = 1 AND card_payment = 0 "
                          "AND type = 'expense' AND deleted_by IS NULL"):
        t = dict(t)
        items += cardplan.bill_items(t, month_of_date(t["date"]))
    payments = []
    for t in conn.execute("SELECT id, date, amount FROM transactions WHERE card_payment = 1 AND type = 'expense' "
                          "AND deleted_by IS NULL"):
        if P.index_for_date(rng, _d(t["date"])) is not None:
            payments.append({"id": t["id"], "date": t["date"], "amount": t["amount"], "month": month_of_date(t["date"])})
    allocation = cardplan.allocate(items, payments)
    state = {"items": items, "by_key": {i["key"]: i for i in items}, "allocation": allocation,
             "pay_dates": {p["id"]: p["date"] for p in payments},
             "months": {p["id"]: pm[i] for i, p in enumerate(plist)},
             "month_period": {m: plist[i] for i, ms in enumerate(pm) for m in ms}}
    if has_request_context():
        g.card_state, g.card_state_key = state, key
    return state


def planned_parts_all(conn):
    out = []
    for item in db.planned_items(conn):
        try:
            out += cardplan.planned_parts(item)
        except ValueError:
            continue
    return out


def budget_additions(conn, period, ttype="expense"):
    """[(category_id, cents)] added to a period's own budgets by non-draft playground items (010)."""
    months = set(card_state(conn)["months"].get(period["id"], []))
    if not months:
        return []
    types = {c["id"]: c["type"] for c in db.categories(conn)}
    out = [(p["category_id"], p["amount"]) for p in planned_parts_all(conn)
           if p["month"] in months and not p["draft"] and types.get(p["category_id"]) == ttype]
    return out  # card bill items no longer raise budgets; they show as pending (feature 013)


def month_label(ym):
    """'2026-12' -> 'Dec 2026'."""
    return date(int(ym[:4]), int(ym[5:7]), 1).strftime("%b %Y") if ym else ""


def write_upgrade_notice(conn):
    """After the 010 upgrade, remember periods whose totals differ from the old 005 card rule."""
    changed = []
    for p in period_list(conn):
        txs = period_transactions(conn, p)
        card_cat = db.card_category_id(conn) if any(t["card_payment"] for t in txs) else None
        old_rows, _ = legacy_effective_transactions(txs, card_cat)
        old = summarize(old_rows, [], {})
        new = period_summary(conn, p)
        if (old["income"], old["expense"]) != (new["income"], new["expense"]):
            changed.append({"period_id": p["id"], "label": p["label"],
                            "before": {"income": old["income"], "expense": old["expense"]},
                            "after": {"income": new["income"], "expense": new["expense"]}})
    if changed:
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('upgrade_010_notice', ?)",
                     (json.dumps(changed),))
        conn.commit()
    return changed


def friends_view(conn):
    """Per-transaction info for lists (016): {"share": {tx_id: share}, "repay": {tx_id: {...}}, "anyone_owes"}."""
    shares = db.all_shares(conn)
    by_id = {s["id"]: s for s in shares}
    repay = {}
    for r in db.all_repayments(conn):
        e = repay.setdefault(r["tx_id"], {"people": [], "linked": 0})
        e["linked"] += r["amount"]
        who = r["from_name"] or r["person"] or (by_id[r["share_id"]]["name"] if r["share_id"] in by_id else "a friend")
        if who not in e["people"]:
            e["people"].append(who)
    return {"share": {s["tx_id"]: s for s in shares}, "repay": repay, "anyone_owes": any(s["owed"] for s in shares),
            "owed_total": sum(s["owed"] for s in shares), "by_id": by_id}


def card_view(conn, plist=None):
    """Per-transaction credit card info for lists: purchase plans/status and bill breakdowns (010)."""
    state = card_state(conn, plist)
    alloc, by_key = state["allocation"], state["by_key"]
    purchases = {}
    for it in state["items"]:
        p = purchases.setdefault(it["tx_id"], {"n": it["n"], "billing": it["billing"], "first": it["month"],
                                                "paid": 0, "full": 0, "amount": 0, "paid_on": None})
        got = alloc["paid"].get(it["key"], 0)
        p["amount"] += it["amount"]
        p["paid"] += got
        p["full"] += got >= it["amount"]
        p["paid_on"] = alloc["paid_on"].get(it["key"]) or p["paid_on"]
        p["first"] = min(p["first"], it["month"])
    for p in purchases.values():
        plan = f"{p['n']}× from {month_label(p['first'])}" if p["n"] > 1 else \
            f"{'next month' if p['billing'] == 'next' else 'same month'} ({month_label(p['first'])})"  # 029
        if p["paid"] >= p["amount"]:
            state_text = f"paid on {_d(p['paid_on']):%d %b}" if p["paid_on"] else "paid"
        elif p["n"] > 1 and p["full"]:
            state_text = f"{p['full']} of {p['n']} paid"
        elif p["paid"]:
            state_text = f"partly paid ({format_idr(p['paid'])})"
        else:
            state_text = "awaiting bill"
        p["text"] = " · ".join(x for x in ("Card", plan, state_text) if x)
    paths = category_paths(conn)
    bills = {}
    for pid, used in alloc["by_payment"].items():
        bills[pid] = {"lines": [{"label": by_key[k]["label"], "amount": c, "category": paths.get(by_key[k]["category_id"], "?")}
                                for k, c in used],
                      "paid": sum(c for _, c in used), "remainder": alloc["remainder"][pid]}
    return {"purchases": purchases, "bills": bills}


CLEAR_UNDO_KEY = "budget_clear_undo"


def clear_undo(conn):
    """The one-level undo snapshot of the last Clear budgets (feature 015), or None."""
    raw = get_setting(conn, CLEAR_UNDO_KEY)
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def drop_clear_undo(conn, period_id=None):
    """Forget the undo snapshot (for one period only when period_id is given). Caller commits."""
    snap = clear_undo(conn)
    if snap and (period_id is None or snap.get("period_id") == period_id):
        conn.execute("DELETE FROM settings WHERE key = ?", (CLEAR_UNDO_KEY,))


def period_budgets(conn, period_id):
    return {r["category_id"]: r["amount"] for r in conn.execute(
        "SELECT category_id, amount FROM budgets WHERE period_id = ?", (period_id,))}


def run_alerts(conn):
    """Pop up newly crossed 80%/100% thresholds (once per category per threshold per period)."""
    plist = period_list(conn)
    for period in plist:
        s = period_summary(conn, period)
        levels = {r["category_id"]: alert_level(r["used"], r["budget"]) for r in s["rows"] if r["budget"]}
        shown = {(r["category_id"], r["threshold"]) for r in conn.execute(
            "SELECT category_id, threshold FROM alerts_shown WHERE period_id = ?", (period["id"],))}
        to_show, to_record, to_clear = alert_changes(levels, shown)
        rows = {r["category_id"]: r for r in s["rows"]}
        suffix = "" if len(plist) == 1 else f" (period {period['label']})"
        for cat, threshold in to_show:
            r = rows[cat]
            card = f", including {format_idr(r['pending'])} pending on card" if r["pending"] else ""
            if threshold == OVER:
                flash(f"Budget exceeded: {r['path']} has used {format_idr(r['used'])} of its "
                      f"{format_idr(r['budget'])} budget{card}{suffix}.", "danger")
            elif threshold == 100:
                flash(f"Fully used: {r['path']} has used all of its {format_idr(r['budget'])} budget"
                      f"{card}{suffix}.", "info")
            else:
                flash(f"Heads up: {r['path']} has reached {r['percent']}% of its budget "
                      f"({format_idr(r['used'])} of {format_idr(r['budget'])}{card}){suffix}.", "warning")
        conn.executemany("INSERT OR IGNORE INTO alerts_shown VALUES (?, ?, ?)",
                         [(period["id"], c, t) for c, t in to_record])
        conn.executemany("DELETE FROM alerts_shown WHERE period_id = ? AND category_id = ? AND threshold = ?",
                         [(period["id"], c, t) for c, t in to_clear])
    conn.commit()


# ---------------------------------------------------------------- validation helpers

def parse_tx_form(conn, form, prefix=""):
    """Validate type/date/amount/category/note from a form. Returns (values, errors)."""
    errors, v = [], {}
    v["type"] = form.get(prefix + "type", "expense")
    if v["type"] not in TYPES:
        errors.append("Choose income or expense.")
    try:
        v["date"] = date.fromisoformat(form.get(prefix + "date", "")).isoformat()
    except ValueError:
        errors.append("Enter a valid date.")
    try:
        v["amount"] = parse_amount(form.get(prefix + "amount"))
    except AmountError as exc:
        errors.append(str(exc))
    cat = db.category(conn, form.get(prefix + "category_id", type=int) if hasattr(form, "getlist")
                      else _int(form.get(prefix + "category_id")))
    if not cat:
        errors.append("Choose a category.")
    elif cat["type"] != v.get("type"):
        errors.append(f"'{cat['name']}' is an {cat['type']} category; choose an {v.get('type')} category.")
    else:
        v["category_id"] = cat["id"]
    v["note"] = (form.get(prefix + "note") or "").strip()
    payment = form.get(prefix + "payment") or "none"
    v["paid_by_card"] = int(payment == "card")
    v["card_payment"] = int(payment == "bill" and v.get("type") == "expense")
    if payment == "bill" and v.get("type") != "expense":
        errors.append("Only an expense can be a credit card bill payment.")
    v["card_billing"], v["card_installments"] = "this", 1
    if v["paid_by_card"] and v.get("type") == "expense":
        v["card_billing"] = "next" if form.get(prefix + "card_billing") == "next" else "this"
        n = _int(form.get(prefix + "card_installments") or 1)
        if n is None or not 1 <= n <= cardplan.MAX_PARTS:
            errors.append(f"Installments must be between 1 and {cardplan.MAX_PARTS}.")
        else:
            v["card_installments"] = n
            if "amount" in v:
                try:
                    cardplan.split(v["amount"], n)
                except ValueError as exc:
                    errors.append(str(exc))
    return v, errors


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def save_hint(conn, description, category_id):
    key = R.hint_key(description)
    if key:
        conn.execute("INSERT OR REPLACE INTO category_hints (key, category_id) VALUES (?, ?)", (key, category_id))


def suggest_category(conn, description, ttype):
    key = R.hint_key(description)
    row = conn.execute(
        "SELECT h.category_id FROM category_hints h JOIN categories c ON c.id = h.category_id "
        "WHERE h.key = ? AND c.type = ?", (key, ttype)).fetchone() if key else None
    if row:
        return row["category_id"], False
    return db.fallback_category_id(conn, ttype), True


# ---------------------------------------------------------------- routes

def register_routes(app):

    # ------------------------------------------------------------ dashboard
    @app.get("/")
    def dashboard():
        plist, selected = period_context()
        s = period_summary(g.conn, selected) if selected else None
        missing = no_period_info(g.conn, plist)[0] if plist else 0
        pie = donut_paths(expense_by_root(s["rows"])) if s else []

        trend = charts.bar_chart(charts.category_points(s)) if s else None
        row = g.conn.execute("SELECT value FROM settings WHERE key = 'upgrade_010_notice'").fetchone()
        notice = json.loads(row[0]) if row else None
        recent, attention, card = [], [], None
        if s:
            recent = db.transactions_between(g.conn, selected["start"], selected["end"], sort="date", direction="desc")[:5]
            card = card_view(g.conn, plist)
            attention = [r for r in s["rows"] if r["status"] in ("warning", "exceeded")]
        owed_total = sum(x["owed"] for x in db.all_shares(g.conn))
        return render_template("dashboard.html", summary=s, no_period=missing, today=today().isoformat(), owed_total=owed_total,
                               pie=pie, trend=trend, upgrade_notice=notice, recent=recent, attention=attention,
                               card=card, paths=category_paths(g.conn))

    @app.post("/notices/upgrade-010/dismiss")
    def dismiss_upgrade_notice():
        g.conn.execute("DELETE FROM settings WHERE key = 'upgrade_010_notice'")
        g.conn.commit()
        return redirect(url_for("dashboard"))

    # ------------------------------------------------------------ transactions
    @app.get("/transactions")
    def transactions():
        plist, selected = period_context()
        view = request.args.get("view")
        # 023: "All periods" in the top-bar picker; remembered on Transactions until a single period is picked.
        picked = request.args.get("period")
        if picked == "all":
            view = "all"
        elif picked:
            view = None  # a single period picked in the top bar wins over the Show dropdown
        if view == "all":
            session["tx_all"] = True
        elif picked or "view" in request.args:
            session.pop("tx_all", None)
        elif session.get("tx_all"):
            view = "all"
        outside = None
        if view == "deleted":
            start, end, title = None, None, "Hidden by rules"
        elif view == "all" or not selected:
            start, end, title = None, None, "All transactions"
        elif view == "none":
            start, end, title = None, None, "Not in any period"
            outside = [(p["start"], p["end"]) for p in plist]
        else:
            start, end, title = selected["start"], selected["end"], selected["picker"]
        filters = {
            "category_id": request.args.get("category_id", type=int),
            "ttype": request.args.get("type") if request.args.get("type") in TYPES else None,
            "origin": request.args.get("origin") or None,
            "card": request.args.get("card") if request.args.get("card") in ("card", "bill", "pending") else None,
        }
        all_cats = db.categories(g.conn)
        cat_ids = None
        if filters["category_id"]:
            cat_ids = [filters["category_id"]] + tree.descendants(all_cats, filters["category_id"])
        sort = request.args.get("sort") if request.args.get("sort") in db.SORTS else "date"
        direction = "asc" if request.args.get("dir") == "asc" else "desc"
        rows = db.transactions_between(g.conn, start, end, cat_ids, filters["ttype"], filters["origin"], outside,
                                       deleted=view == "deleted", sort=sort, direction=direction,
                                       card=filters["card"] if filters["card"] != "pending" else None)
        q = " ".join(request.args.get("q", "").split())[:100]
        if q:
            needle = q.lower()
            rows = [r for r in rows if needle in f"{r['note'] or ''} {r['description'] or ''}".lower()]
        # 025: card items billed in this period ("Pending on card"), filtered like the list.
        pend = None
        if view in (None, "all") and plist:
            lines = period_card_lines(g.conn, plist, None if view == "all" or not selected else selected)
            txs = {t["id"]: t for t in (db.transaction(g.conn, i) for i in {ln["tx_id"] for ln in lines}) if t}
            keep = []
            for ln in lines:
                t = txs.get(ln["tx_id"])
                if not t or (cat_ids and t["category_id"] not in cat_ids) \
                        or (filters["origin"] == "manual" and t["source"]) \
                        or (filters["origin"] not in (None, "manual") and t["source"] != filters["origin"]) \
                        or (q and q.lower() not in f"{t['note'] or ''} {t['description'] or ''}".lower()):
                    continue
                keep.append(dict(ln, tx=t))
            if keep:
                pend = {"lines": keep, "total": sum(ln["pending"] for ln in keep),
                        "open": sum(1 for ln in keep if ln["pending"] > 0)}
        check = None
        if filters["card"] == "pending":
            rows = []
            if selected and view != "all":
                check = bill_check(g.conn, plist, selected)  # 030
        missing = no_period_info(g.conn, plist) if plist else (0, None, None)
        income = sum(r["amount"] for r in rows if r["type"] == "income")
        expense = sum(r["amount"] for r in rows if r["type"] == "expense")
        return render_template(
            "transactions.html", rows=rows, title=title, view=view, filters=filters, q=q,
            income=income, expense=expense, categories=all_cats, paths={c["id"]: c["path"] for c in all_cats},
            sources=db.sources(g.conn), today=today().isoformat(), no_period=missing,
            sort=sort, direction=direction, card=card_view(g.conn, plist), friends=friends_view(g.conn),
            pend=pend, check=check, card_category=db.category(g.conn, db.card_category_id(g.conn))
            if any(r["card_payment"] for r in rows) else None)

    @app.post("/transactions")
    def add_transaction():
        v, errors = parse_tx_form(g.conn, request.form)
        if errors:
            for e in errors:
                flash(e, "error")
            return redirect(request.referrer or url_for("transactions"))
        db.insert_transaction(g.conn, v["date"], v["type"], v["amount"], v["category_id"], note=v["note"],
                              paid_by_card=v["paid_by_card"], card_payment=v["card_payment"],
                              card_billing=v["card_billing"], card_installments=v["card_installments"])
        g.conn.commit()
        flash(f"Added {v['type']} of {format_idr(v['amount'])}.", "success")
        run_alerts(g.conn)
        return redirect(request.form.get("next") or url_for("transactions"))

    @app.get("/transactions/<int:tx_id>")
    def transaction_detail(tx_id):
        """024: one transaction with every detail and its actions; phones open it by tapping the row."""
        t = db.transaction(g.conn, tx_id) or abort(404)
        plist = period_list(g.conn)
        cats = db.categories(g.conn)
        back = safe_next(request.args.get("next"), url_for("transactions") + f"#row-{tx_id}")
        return render_template("transaction_detail.html", t=t, back=back, card=card_view(g.conn, plist),
                               friends=friends_view(g.conn), paths={c["id"]: c["path"] for c in cats},
                               card_category=db.category(g.conn, db.card_category_id(g.conn)) if t["card_payment"] else None)

    @app.get("/transactions/filters")
    def transaction_filters():
        """024: the Transactions filters on a page of their own (phones)."""
        plist, selected = period_context()
        args = request.args
        return render_template("transaction_filters.html", q=args.get("q", ""), view=args.get("view"),
                               category_id=args.get("category_id", type=int), origin=args.get("origin") or None,
                               sort=args.get("sort") if args.get("sort") in db.SORTS else "date",
                               direction="asc" if args.get("dir") == "asc" else "desc",
                               ttype=args.get("type") if args.get("type") in TYPES else None,
                               card_filter=args.get("card") if args.get("card") in ("card", "bill") else None,
                               categories=db.categories(g.conn), sources=db.sources(g.conn))

    @app.route("/transactions/<int:tx_id>/edit", methods=["GET", "POST"])
    def edit_transaction(tx_id):
        tx = db.transaction(g.conn, tx_id) or abort(404)
        if request.method == "POST":
            v, errors = parse_tx_form(g.conn, request.form)
            description = " ".join(request.form.get("description", tx["description"]).split())
            if not errors:
                g.conn.execute(
                    "UPDATE transactions SET date=?, type=?, amount=?, category_id=?, note=?, description=?, "
                    "paid_by_card=?, card_payment=?, card_billing=?, card_installments=?, "
                    "updated_at=datetime('now','localtime') WHERE id=?",
                    (v["date"], v["type"], v["amount"], v["category_id"], v["note"], description,
                     v["paid_by_card"], v["card_payment"], v["card_billing"], v["card_installments"], tx_id))
                if tx["statement_row_id"] and description:
                    save_hint(g.conn, description, v["category_id"])
                g.conn.commit()
                flash("Transaction updated.", "success")
                run_alerts(g.conn)
                return redirect(safe_next(request.form.get("next"), url_for("transactions")))
            for e in errors:
                flash(e, "error")
        return render_template("transaction_edit.html", tx=tx, categories=db.categories(g.conn),
                               next=safe_next(request.args.get("next") or request.form.get("next"), url_for("transactions")))

    @app.post("/transactions/<int:tx_id>/restore")
    def restore_transaction(tx_id):
        tx = db.transaction(g.conn, tx_id) or abort(404)
        g.conn.execute("UPDATE transactions SET deleted_by = NULL, deleted_at = NULL, keep_override = 1 WHERE id = ?",
                       (tx_id,))
        g.conn.commit()
        flash(f"Restored {tx['type']} of {format_idr(tx['amount'])} ({tx['date']}). Ignore rules won't hide it again.",
              "success")
        run_alerts(g.conn)
        return redirect(safe_next(request.form.get("next"), url_for("transactions", view="deleted")))

    @app.post("/transactions/<int:tx_id>/delete")
    def delete_transaction(tx_id):
        tx = db.transaction(g.conn, tx_id) or abort(404)
        g.conn.execute("DELETE FROM transactions WHERE id = ?", (tx_id,))
        g.conn.commit()
        flash(f"Deleted {tx['type']} of {format_idr(tx['amount'])} ({tx['date']}).", "success")
        run_alerts(g.conn)
        return redirect(safe_next(request.form.get("next"), url_for("transactions")))

    def _split_share_choices(tx):
        """Shares a part of incoming `tx` can repay (019): open ones, plus the ones `tx` is linked to now,
        each with `available` = what's owed once this transfer's own link is taken away."""
        if tx["type"] != "income":
            return [], {}
        current = {r["share_id"]: r["amount"] for r in g.conn.execute(
            "SELECT share_id, SUM(amount) AS amount FROM repayments WHERE tx_id = ? GROUP BY share_id", (tx["id"],))}
        out = []
        for s_ in db.all_shares(g.conn):
            avail = 0 if s_["forgiven"] else s_["owed"] + current.get(s_["id"], 0)
            if avail > 0 and (s_["owed"] > 0 or s_["id"] in current):
                out.append(dict(s_, available=avail))
        return out, current

    @app.route("/transactions/<int:tx_id>/split", methods=["GET", "POST"])
    def split_transaction(tx_id):
        tx = db.transaction(g.conn, tx_id) or abort(404)
        nxt = safe_next(request.args.get("next") or request.form.get("next"), url_for("transactions"))
        if g.conn.execute("SELECT 1 FROM shares WHERE tx_id = ?", (tx_id,)).fetchone():
            flash("A friend's share can't be split.", "error")
            return redirect(nxt)
        choices, current = _split_share_choices(tx)
        by_id = {c["id"]: c for c in choices}
        if request.method == "POST":
            raw = list(zip(request.form.getlist("part_amount"), request.form.getlist("part_category"),
                           request.form.getlist("part_note")))
            parts, errors = parse_parts(g.conn, tx["type"], tx["amount"], raw)
            picks = request.form.getlist("part_share") if tx["type"] == "income" else []
            froms = request.form.getlist("part_from") if tx["type"] == "income" else []
            links = []                                   # (part index, share id, from name)
            for n, sid_raw in enumerate(picks[:len(raw)]):
                if not (sid_raw or "").strip():
                    continue
                sid = _int(sid_raw)
                if sid not in by_id:
                    errors.append(f"Part {n + 1}: that purchase has nothing left to pay back.")
                    continue
                name = " ".join((froms[n] if n < len(froms) else "").split())[:40]
                links.append((n, sid, name))
            if not errors and tx["paid_by_card"] and tx["card_installments"] > 1:
                for p in parts:
                    try:
                        cardplan.split(p["amount"], tx["card_installments"])
                    except ValueError:
                        errors.append(f"{format_idr(p['amount'])} can't be split into {tx['card_installments']} "
                                      "installments of at least Rp 1.")
            if not errors:
                group = tx["split_group"] or uuid.uuid4().hex
                db.unlink_repayment(g.conn, tx_id)
                g.conn.execute("DELETE FROM transactions WHERE id = ?", (tx_id,))
                ids = [db.insert_transaction(g.conn, tx["date"], tx["type"], p["amount"], p["category_id"],
                                             tx["description"], p["note"], tx["statement_row_id"], group,
                                             tx["paid_by_card"], tx["card_payment"], tx["card_billing"],
                                             tx["card_installments"]) for p in parts]
                done, rest, closed = [], 0, []
                repaid_cat = db.friends_repaid_category_id(g.conn) if links else None
                for n, sid, name in links:
                    linked = db.link_to_share(g.conn, ids[n], sid, parts[n]["amount"], name or by_id[sid]["person"])
                    if linked:
                        g.conn.execute("UPDATE transactions SET category_id = ? WHERE id = ?", (repaid_cat, ids[n]))
                        done.append(f"{format_idr(linked)} to {by_id[sid]['name']}")
                        rest += parts[n]["amount"] - linked
                    else:
                        closed.append(by_id[sid]["name"])
                g.conn.commit()
                msg = f"Split into {len(parts)} transactions."
                if done:
                    msg += " Linked " + ", ".join(done) + "."
                if rest:
                    msg += f" The other {format_idr(rest)} stays as income."
                if closed:
                    msg += " " + ", ".join(closed) + " had nothing left, so that part stays income."
                flash(msg, "success")
                run_alerts(g.conn)
                return redirect(retarget_row(nxt, ids[0]))
            for e in errors:
                flash(e, "error")
        linked_to = [by_id[sid] for sid in current if sid in by_id]
        return render_template("split.html", tx=tx, categories=db.categories(g.conn, tx["type"]), next=nxt,
                               shares=choices, linked_to=linked_to)

    # ------------------------------------------------------------ paid for friends (feature 016)
    def _share_refusal(tx):
        if tx["type"] != "expense":
            return "Only expenses can be shared with friends."
        if tx["card_payment"]:
            return "A card bill payment can't be shared; share the card purchase instead."
        if tx["deleted_by"]:
            return "This transaction is hidden by a rule."
        if g.conn.execute("SELECT 1 FROM shares WHERE tx_id = ?", (tx["id"],)).fetchone():
            return "This is already a friend's share."
        return None

    @app.route("/transactions/<int:tx_id>/share", methods=["GET", "POST"])
    def share_transaction(tx_id):
        tx = db.transaction(g.conn, tx_id) or abort(404)
        nxt = safe_next(request.args.get("next") or request.form.get("next"), url_for("transactions"))
        refusal = _share_refusal(tx)
        if refusal:
            flash(refusal, "error")
            return redirect(nxt)
        base = tx["note"] or tx["description"] or "Shared"
        form = {"my_amount": "", "my_category": tx["category_id"], "friends_amount": "", "friends_edited": False,
                "label": base[:60]}
        if request.method == "POST":
            if request.form.getlist("friend_name"):     # 016 per-person form, still accepted
                return _share_per_person(tx, nxt)
            form = {"my_amount": request.form.get("my_amount", ""), "my_category": _int(request.form.get("my_category")),
                    "friends_amount": request.form.get("friends_amount", ""),
                    "friends_edited": request.form.get("friends_edited") == "1",
                    "label": " ".join((request.form.get("label") or "").split())[:60]}
            errors = []
            try:
                mine = parse_amount(form["my_amount"]) if form["my_amount"].strip() else 0
                if mine < 0:
                    raise AmountError("can't be negative")
            except AmountError as exc:
                errors.append(f"My share: {exc}")
                mine = 0
            if mine > tx["amount"]:
                errors.append(f"Your share can't be more than the total ({format_idr(tx['amount'])}).")
            my_cat = db.category(g.conn, form["my_category"])
            if mine and (not my_cat or my_cat["type"] != "expense"):
                errors.append("Choose an expense category for my share.")
            friends = tx["amount"] - mine
            if form["friends_edited"] and form["friends_amount"].strip():
                try:
                    friends = parse_amount(form["friends_amount"])
                except AmountError as exc:
                    errors.append(f"Friends' share: {exc}")
            if not errors and friends <= 0:
                errors.append("Nothing left for friends: your share is the whole amount.")
            if not errors and mine + friends != tx["amount"]:
                errors.append(f"Shares add up to {format_idr(mine + friends)}, the total is {format_idr(tx['amount'])}.")
            if not errors and tx["paid_by_card"] and tx["card_installments"] > 1:
                for c in [mine] * bool(mine) + [friends]:
                    try:
                        cardplan.split(c, tx["card_installments"])
                    except ValueError:
                        errors.append(f"{format_idr(c)} can't be split into {tx['card_installments']} installments.")
                        break
            if not errors:
                label = form["label"] or base
                insert = _share_inserter(tx)
                mine_id = insert(mine, my_cat["id"], tx["note"]) if mine else None
                friends_id = insert(friends, db.friends_paid_category_id(g.conn), f"{base} · friends")
                db.add_share(g.conn, friends_id, label=label)
                nxt = retarget_row(nxt, mine_id or friends_id)
                g.conn.commit()
                flash(f"Shared: friends owe you {format_idr(friends)} for {label}. Record their repayments on "
                      "Owed to me, as many as they send.", "success")
                run_alerts(g.conn)
                return redirect(nxt)
            for e in errors:
                flash(e, "error")
        return render_template("share.html", tx=tx, form=form, next=nxt, categories=db.categories(g.conn, "expense"))

    def _share_inserter(tx):
        """Replace `tx` by its parts: returns insert(cents, category_id, note) -> new transaction id."""
        group = tx["split_group"] or uuid.uuid4().hex
        g.conn.execute("DELETE FROM transactions WHERE id = ?", (tx["id"],))
        return lambda cents, cat, note: db.insert_transaction(
            g.conn, tx["date"], "expense", cents, cat, tx["description"], note, tx["statement_row_id"], group,
            tx["paid_by_card"], 0, tx["card_billing"], tx["card_installments"])

    def _share_per_person(tx, nxt):
        """016 form: my share plus one row per named friend."""
        names = [" ".join(n.split()) for n in request.form.getlist("friend_name")]
        amounts = request.form.getlist("friend_amount")
        rows = [(n, a) for n, a in zip(names, amounts) if n or (a or "").strip()]
        errors, parts = [], []
        try:
            mine = parse_amount(request.form.get("my_amount") or "0") if (request.form.get("my_amount") or "").strip() else 0
            if mine < 0:
                raise AmountError("can't be negative")
        except AmountError as exc:
            errors.append(f"My share: {exc}")
            mine = 0
        my_cat = db.category(g.conn, _int(request.form.get("my_category")))
        if mine and (not my_cat or my_cat["type"] != "expense"):
            errors.append("Choose an expense category for my share.")
        if not rows:
            errors.append("Add at least one friend.")
        seen = set()
        for n, (name, amount) in enumerate(rows, 1):
            if not name:
                errors.append(f"Friend {n}: enter a name.")
                continue
            if len(name) > 40:
                errors.append(f"Friend {n}: the name can be at most 40 characters.")
            if name.lower() in seen:
                errors.append(f"{name} is listed twice; put their total in one row.")
            seen.add(name.lower())
            try:
                cents = parse_amount(amount)
                if cents <= 0:
                    raise AmountError("must be more than 0")
                parts.append((name, cents))
            except AmountError as exc:
                errors.append(f"{name}: {exc}")
        if not errors and mine + sum(c for _, c in parts) != tx["amount"]:
            errors.append(f"Shares add up to {format_idr(mine + sum(c for _, c in parts))}, "
                          f"the total is {format_idr(tx['amount'])}.")
        if not errors and tx["paid_by_card"] and tx["card_installments"] > 1:
            for c in [mine] * bool(mine) + [c for _, c in parts]:
                try:
                    cardplan.split(c, tx["card_installments"])
                except ValueError:
                    errors.append(f"{format_idr(c)} can't be split into {tx['card_installments']} installments.")
                    break
        if errors:
            for e in errors:
                flash(e, "error")
            return redirect(url_for("share_transaction", tx_id=tx["id"], next=nxt))
        base = tx["note"] or tx["description"] or "Shared"
        insert = _share_inserter(tx)
        if mine:
            insert(mine, my_cat["id"], tx["note"])
        for name, cents in parts:
            db.add_share(g.conn, insert(cents, db.friends_paid_category_id(g.conn), f"{base} · {name}"), name)
        g.conn.commit()
        flash(f"Shared with {', '.join(n for n, _ in parts)}. They owe you "
              f"{format_idr(sum(c for _, c in parts))} in total.", "success")
        run_alerts(g.conn)
        return redirect(nxt)

    def _open_share_from_form():
        """The share a repayment form targets: share_id (018), or the oldest open share of `person` (016)."""
        sid = _int(request.form.get("share_id"))
        if sid:
            s_ = db.share(g.conn, sid)
            return s_ if s_ and s_["owed"] > 0 else None
        return None

    def _owed_by_person():
        out = {}
        for s_ in db.all_shares(g.conn):
            if not s_["person"]:
                continue
            p = out.setdefault(s_["person"].lower(), {"person": s_["person"], "owed": 0, "open": [], "settled": []})
            p["owed"] += s_["owed"]
            (p["open"] if s_["owed"] > 0 else p["settled"]).append(s_)
        return out

    @app.route("/transactions/<int:tx_id>/repayment", methods=["GET", "POST"])
    def link_repayment(tx_id):
        tx = db.transaction(g.conn, tx_id) or abort(404)
        nxt = safe_next(request.args.get("next") or request.form.get("next"), url_for("transactions"))
        if tx["type"] != "income" or tx["deleted_by"]:
            flash("Only an incoming transaction can be a repayment.", "error")
            return redirect(nxt)
        if g.conn.execute("SELECT 1 FROM repayments WHERE tx_id = ?", (tx_id,)).fetchone():
            flash("This transaction is already linked as a repayment. Unlink it first.", "error")
            return redirect(nxt)
        open_shares = [s_ for s_ in db.all_shares(g.conn) if s_["owed"] > 0]
        if request.method == "POST":
            target = _open_share_from_form()
            who = None if target else _owed_by_person().get((request.form.get("person") or "").strip().lower())
            if not target and not (who and who["owed"] > 0):
                flash("Choose the purchase this pays back.", "error")
            else:
                if target:
                    from_name = " ".join((request.form.get("from_name") or "").split())[:40]
                    linked = db.link_to_share(g.conn, tx_id, target["id"], tx["amount"], from_name or target["person"])
                    what = f"a repayment for {target['name']}"
                else:
                    linked = db.link_repayment(g.conn, tx_id, who["person"], tx["amount"])
                    what = f"{who['person']}'s repayment"
                g.conn.execute("UPDATE transactions SET category_id = ? WHERE id = ?",
                               (db.friends_repaid_category_id(g.conn), tx_id))
                g.conn.commit()
                rest = tx["amount"] - linked
                flash(f"Linked {format_idr(linked)} as {what}."
                      + (f" The other {format_idr(rest)} stays as income." if rest else ""), "success")
                run_alerts(g.conn)
                return redirect(nxt)
        return render_template("repayment.html", tx=tx, shares=open_shares, next=nxt)

    @app.post("/transactions/<int:tx_id>/unlink-repayment")
    def unlink_repayment(tx_id):
        n = db.unlink_repayment(g.conn, tx_id)
        g.conn.commit()
        flash("Unlinked: it counts as income again." if n else "Nothing was linked.", "success" if n else "info")
        run_alerts(g.conn)
        return redirect(safe_next(request.form.get("next"), url_for("transactions")))

    @app.get("/owed")
    def owed_page():
        shares = db.all_shares(g.conn)
        pays = {}
        for r in db.all_repayments(g.conn):
            pays.setdefault(r["share_id"], []).append(r)
        totals = {}
        for s_ in shares:
            if s_["split_group"]:
                totals[s_["split_group"]] = None
        for grp in totals:
            totals[grp] = g.conn.execute("SELECT COALESCE(SUM(amount), 0) FROM transactions WHERE split_group = ? "
                                         "AND deleted_by IS NULL", (grp,)).fetchone()[0]
        for s_ in shares:
            s_["pays"] = sorted(pays.get(s_["id"], []), key=lambda r: (r["date"], r["id"]), reverse=True)  # 026
            s_["purchase_total"] = totals.get(s_["split_group"]) or s_["amount"]
        open_ = sorted([s_ for s_ in shares if s_["owed"] > 0], key=lambda x: (x["date"], x["id"]), reverse=True)
        settled = sorted([s_ for s_ in shares if s_["owed"] <= 0], key=lambda x: (x["date"], x["id"]), reverse=True)
        return render_template("owed.html", open_shares=open_, settled=settled, reopen=request.args.get("repay", type=int),
                               total=sum(s_["owed"] for s_ in shares), today=today().isoformat())

    @app.get("/owed/<int:share_id>/repay")
    def owed_repay_page(share_id):
        s_ = db.share(g.conn, share_id)
        if not s_ or s_["owed"] <= 0:
            return redirect(url_for("owed_page"))
        return render_template("owed_repay.html", s=s_, today=today().isoformat())

    @app.post("/owed/repay")
    def record_repayment():
        back = url_for("owed_page")
        target = _open_share_from_form()
        if target:  # 028: show the form again on an error
            err = (url_for("owed_repay_page", share_id=target["id"]) if request.form.get("page")
                   else url_for("owed_page", repay=target["id"]) + f"#share-{target['id']}")
        else:
            err = back
        who = None if target else _owed_by_person().get((request.form.get("person") or "").strip().lower())
        if not target and (not who or who["owed"] <= 0):
            flash("That purchase is already paid back." if request.form.get("share_id")
                  else "That friend doesn't owe you anything.", "error")
            return redirect(back)
        owed = target["owed"] if target else who["owed"]
        name = target["name"] if target else who["person"]
        try:
            cents = parse_amount(request.form.get("amount", ""))
            if cents <= 0:
                raise AmountError("must be more than 0")
            when = date.fromisoformat(request.form.get("date") or today().isoformat())
        except AmountError as exc:
            flash(f"Amount: {exc}", "error")
            return redirect(err)
        except ValueError:
            flash("Enter a valid date.", "error")
            return redirect(err)
        if cents > owed:
            flash(f"{name} {'has' if target else 'owes'} {format_idr(owed)}{' left' if target else ''}; "
                  f"this is {format_idr(cents)}.", "error")
            return redirect(err)
        from_name = " ".join((request.form.get("from_name") or "").split())[:40]
        default_note = (f"Repaid by {from_name}" if from_name else f"Repayment · {name}") if target \
            else f"Repaid by {who['person']}"
        note = (request.form.get("note") or "").strip() or default_note
        tx_id = db.insert_transaction(g.conn, when.isoformat(), "income", cents, db.friends_repaid_category_id(g.conn),
                                      note=note)
        if target:
            db.link_to_share(g.conn, tx_id, target["id"], cents, from_name or target["person"])
        else:
            db.link_repayment(g.conn, tx_id, who["person"], cents)
        g.conn.commit()
        left = owed - cents
        if target:
            flash(f"Recorded {format_idr(cents)}{' from ' + from_name if from_name else ''} for {name}."
                  + (f" {format_idr(left)} still to come." if left else f" {name} is all paid back ✓"), "success")
        else:
            flash(f"Recorded {format_idr(cents)} from {who['person']}." +
                  (f" They still owe {format_idr(left)}." if left else f" {who['person']} is all paid up."), "success")
        run_alerts(g.conn)
        return redirect(back + (f"#share-{target['id']}" if target else ""))  # 026: keep the purchase in view

    @app.post("/shares/<int:share_id>/forgive")
    def forgive_share(share_id):
        on = request.form.get("on", "1") == "1"
        if not db.set_forgiven(g.conn, share_id, on):
            abort(404)
        g.conn.commit()
        flash("Forgiven: it stays as your expense and is no longer owed." if on else "It's owed again.", "success")
        return redirect(safe_next(request.form.get("next"), url_for("owed_page") + f"#share-{share_id}"))

    # ------------------------------------------------------------ periods
    @app.get("/periods")
    def periods_page():
        plist = period_list(g.conn)
        counts = {}
        for p in plist:
            counts[p["id"]] = g.conn.execute(
                "SELECT COUNT(*) FROM transactions WHERE deleted_by IS NULL AND date >= ? AND (? IS NULL OR date <= ?)",
                (p["start"], p["end"], p["end"])).fetchone()[0]
        missing = no_period_info(g.conn, plist)
        return render_template("periods.html", plist=plist, counts=counts, no_period=missing,
                               today=today().isoformat(),
                               suggested_start=request.args.get("start") or today().isoformat(),
                               suggested_name=P.nominal_end(_d(request.args.get("start") or today().isoformat())).strftime("%b %Y"),
                               suggested_end=request.args.get("end") or "")

    def _period_dates(form):
        """(start, end_or_None, error) from a period form."""
        try:
            start = date.fromisoformat(form.get("start_date", ""))
        except ValueError:
            return None, None, "Enter a valid start date."
        raw_end = (form.get("end_date") or "").strip()
        try:
            end = date.fromisoformat(raw_end) if raw_end else None
        except ValueError:
            return None, None, "Enter a valid end date, or leave it empty."
        return start, end, None

    def _other_periods(exclude_id=None):
        return [(_d(r["start_date"]), _d(r["end_date"]) if r["end_date"] else None)
                for r in db.periods(g.conn) if r["id"] != exclude_id]

    @app.post("/periods")
    def create_period():
        start, end, err = _period_dates(request.form)
        err = err or P.validate(_other_periods(), start, end)
        if err:
            flash(err, "error")
            return redirect(url_for("periods_page"))
        pid = g.conn.execute("INSERT INTO periods (start_date, end_date, name) VALUES (?, ?, ?)",
                             (start.isoformat(), end.isoformat() if end else None, period_name(request.form))).lastrowid
        n_defaults = g.conn.execute("INSERT INTO budgets (period_id, category_id, amount) "
                                    "SELECT ?, category_id, amount FROM default_budgets", (pid,)).rowcount
        drop_clear_undo(g.conn, pid)
        g.conn.commit()
        session["period_id"] = pid
        period = next(p for p in period_list(g.conn) if p["id"] == pid)
        flash(f"Period created: {period['label']}. "
              + (f"{n_defaults} default budget(s) filled in; adjust them below if needed."
                 if n_defaults else "Set its budgets below, or copy another period's."), "success")
        run_alerts(g.conn)
        return redirect(url_for("budgets_page", period=pid))

    @app.post("/periods/<int:pid>/edit")
    def edit_period(pid):
        g.conn.execute("SELECT 1 FROM periods WHERE id = ?", (pid,)).fetchone() or abort(404)
        start, end, err = _period_dates(request.form)
        err = err or P.validate(_other_periods(pid), start, end)
        if err:
            flash(err, "error")
        else:
            g.conn.execute("UPDATE periods SET start_date = ?, end_date = ? WHERE id = ?",
                           (start.isoformat(), end.isoformat() if end else None, pid))
            if "name" in request.form:
                g.conn.execute("UPDATE periods SET name = ? WHERE id = ?", (period_name(request.form), pid))
            g.conn.commit()
            period = next(p for p in period_list(g.conn) if p["id"] == pid)
            flash(f"Period updated: {period['label']}.", "success")
            run_alerts(g.conn)
        return redirect(url_for("periods_page"))

    @app.post("/periods/<int:pid>/delete")
    def delete_period(pid):
        g.conn.execute("DELETE FROM periods WHERE id = ?", (pid,))
        g.conn.commit()
        if session.get("period_id") == pid:
            session.pop("period_id")
        flash("Period deleted and its budgets removed. Its transactions are kept: they now belong to the "
              "previous period if that one has no end date, otherwise they show under \u201cNo period\u201d.", "success")
        run_alerts(g.conn)
        return redirect(url_for("periods_page"))

    # ------------------------------------------------------------ budgets
    @app.get("/budgets")
    def budgets_page():
        plist, selected = period_context()
        if not selected:
            return render_template("budgets.html", rows=[], previous=None)
        s = period_summary(g.conn, selected)
        idx = next(i for i, p in enumerate(plist) if p["id"] == selected["id"])
        previous = plist[idx - 1] if idx > 0 else None
        cats = db.categories(g.conn, "expense")
        paths = {c["id"]: c["path"] for c in cats}
        overflows = [(paths[c], b, t) for c, b, t in child_budget_overflows(cats, period_budgets(g.conn, selected["id"]))]
        defaults = {r["category_id"]: r["amount"] for r in g.conn.execute("SELECT * FROM default_budgets")}
        own = period_budgets(g.conn, selected["id"])
        planned = {}
        for cat, cents in budget_additions(g.conn, selected) + budget_additions(g.conn, selected, "income"):
            planned[cat] = planned.get(cat, 0) + cents
        return render_template("budgets.html", rows=s["rows"], summary=s, previous=previous, overflows=overflows,
                               defaults=defaults, income=s["income_rows"], maxb=s["max"], own=own, planned=planned,
                               planned_total=sum(planned.values()),
                               planned_months=s["months"], clear_counts=db.budget_counts(g.conn, selected["id"]),
                               undo=clear_undo(g.conn))

    @app.post("/budgets")
    def save_budgets():
        plist, selected = period_context()
        pid = request.form.get("period_id", type=int)
        if not pid:
            abort(400)
        values, defaults, errors = {}, {}, []
        for cat in db.categories(g.conn):
            for prefix, target in (("budget_", values), ("default_", defaults)):
                if (prefix == "default_" or cat["type"] == "income") and f"{prefix}{cat['id']}" not in request.form:
                    continue  # income rows are optional on the form; a missing field keeps what's saved
                raw = (request.form.get(f"{prefix}{cat['id']}") or "").strip()
                if not raw:
                    target[cat["id"]] = None
                    continue
                try:
                    target[cat["id"]] = parse_amount(raw)
                except AmountError as exc:
                    label = "default" if prefix == "default_" else ("expected" if cat["type"] == "income" else "budget")
                    errors.append(f"{cat['path']} ({label}): {exc}")
        if errors:
            for e in errors:
                flash(e, "error")
            return redirect(url_for("budgets_page", period=pid))
        for cat_id, amount in values.items():
            if amount is None:
                g.conn.execute("DELETE FROM budgets WHERE period_id = ? AND category_id = ?", (pid, cat_id))
            else:
                g.conn.execute("INSERT OR REPLACE INTO budgets VALUES (?, ?, ?)", (pid, cat_id, amount))
        for cat_id, amount in defaults.items():
            if amount is None:
                g.conn.execute("DELETE FROM default_budgets WHERE category_id = ?", (cat_id,))
            else:
                g.conn.execute("INSERT OR REPLACE INTO default_budgets VALUES (?, ?)", (cat_id, amount))
        drop_clear_undo(g.conn, pid)
        g.conn.commit()
        flash("Budgets saved.", "success")
        cats = db.categories(g.conn, "expense")
        paths = {c["id"]: c["path"] for c in cats}
        for cat_id, parent_budget, children in child_budget_overflows(cats, period_budgets(g.conn, pid)):
            flash(f"Note: the budgets inside {paths[cat_id]} add up to {format_idr(children)}, more than its own "
                  f"budget of {format_idr(parent_budget)}. That's allowed; {paths[cat_id]} is still capped at "
                  f"{format_idr(parent_budget)}.", "warning")
        run_alerts(g.conn)
        return redirect(url_for("budgets_page", period=pid))

    @app.get("/budgets/<int:cat_id>")
    def budget_detail(cat_id):
        """024: one category's budget (or expected income) on its own page; phones open it by tapping the row."""
        plist, selected = period_context()
        cat = db.category(g.conn, cat_id) or abort(404)
        if not selected:
            return redirect(url_for("budgets_page"))
        s = period_summary(g.conn, selected)
        kind = "income" if cat["type"] == "income" else "expense"
        rows = s["income_rows"]["rows"] if kind == "income" else s["rows"]
        r = next((x for x in rows if x["category_id"] == cat_id), None) or abort(404)
        planned = {}
        for c, cents in budget_additions(g.conn, selected) + budget_additions(g.conn, selected, "income"):
            planned[c] = planned.get(c, 0) + cents
        defaults = {x["category_id"]: x["amount"] for x in g.conn.execute("SELECT * FROM default_budgets")}
        return render_template("budget_detail.html", r=r, kind=kind, own=period_budgets(g.conn, selected["id"]),
                               defaults=defaults, planned=planned,
                               back=url_for("budgets_page", period=selected["id"]) + f"#row-{cat_id}")

    @app.post("/budgets/<int:cat_id>")
    def save_one_budget(cat_id):
        """024: set, change or remove one category's budget (or expected income) and its default."""
        pid = request.form.get("period_id", type=int)
        cat = db.category(g.conn, cat_id) or abort(404)
        if not pid:
            abort(400)
        back = url_for("budgets_page", period=pid) + f"#row-{cat_id}"
        noun = "expected income" if cat["type"] == "income" else "budget"
        path = next((c["path"] for c in db.categories(g.conn) if c["id"] == cat_id), cat["name"])
        if request.form.get("remove"):
            g.conn.execute("DELETE FROM budgets WHERE period_id = ? AND category_id = ?", (pid, cat_id))
            msg = f"Removed the {noun} for {path}."
        else:
            vals = {}
            for field in ("budget", "default"):
                if field not in request.form:
                    continue
                raw = (request.form.get(field) or "").strip()
                try:
                    vals[field] = parse_amount(raw) if raw else None
                except AmountError as exc:
                    flash(f"{path} ({'default' if field == 'default' else noun}): {exc}", "error")
                    return redirect(back)
            for field, table, keys in (("budget", "budgets", (pid, cat_id)), ("default", "default_budgets", (cat_id,))):
                if field not in vals:
                    continue
                where = "period_id = ? AND category_id = ?" if table == "budgets" else "category_id = ?"
                if vals[field] is None:
                    g.conn.execute(f"DELETE FROM {table} WHERE {where}", keys)
                else:
                    g.conn.execute(f"INSERT OR REPLACE INTO {table} VALUES ({', '.join('?' * (len(keys) + 1))})",
                                   keys + (vals[field],))
            msg = f"Saved the {noun} for {path}."
        drop_clear_undo(g.conn, pid)
        g.conn.commit()
        flash(msg, "success")
        cats = db.categories(g.conn, "expense")
        paths = {c["id"]: c["path"] for c in cats}
        for cid, parent_budget, children in child_budget_overflows(cats, period_budgets(g.conn, pid)):
            flash(f"Note: the budgets inside {paths[cid]} add up to {format_idr(children)}, more than its own "
                  f"budget of {format_idr(parent_budget)}. That's allowed; {paths[cid]} is still capped at "
                  f"{format_idr(parent_budget)}.", "warning")
        run_alerts(g.conn)
        return redirect(back)

    @app.post("/budgets/defaults/from-period")
    def defaults_from_period():
        pid = request.form.get("period_id", type=int)
        g.conn.execute("DELETE FROM default_budgets")
        n = g.conn.execute("INSERT INTO default_budgets (category_id, amount) "
                           "SELECT category_id, amount FROM budgets WHERE period_id = ?", (pid,)).rowcount
        g.conn.commit()
        flash(f"Saved {n} budget(s) as the defaults for new periods.", "success")
        return redirect(url_for("budgets_page", period=pid))

    @app.post("/budgets/defaults/fill")
    def fill_from_defaults():
        pid = request.form.get("period_id", type=int)
        n = g.conn.execute("INSERT OR IGNORE INTO budgets (period_id, category_id, amount) "
                           "SELECT ?, category_id, amount FROM default_budgets", (pid,)).rowcount
        drop_clear_undo(g.conn, pid)
        g.conn.commit()
        flash(f"Filled {n} empty budget(s) from the defaults." if n else "Nothing to fill: every category with a "
              "default already has a budget in this period.", "success" if n else "warning")
        run_alerts(g.conn)
        return redirect(url_for("budgets_page", period=pid))

    @app.post("/budgets/clear")
    def clear_budgets_route():
        pid = request.form.get("period_id", type=int)
        period = next((p for p in period_list(g.conn) if p["id"] == pid), None) or abort(400)
        want = {k: request.form.get(k) == "1" for k in ("expense", "income", "defaults")}
        snap = db.clear_budgets(g.conn, pid, **want)
        n = len(snap["budgets"]) + len(snap["defaults"])
        if not n:
            g.conn.rollback()
            flash("Nothing to clear." if any(want.values()) else "Tick what you want to clear.", "info")
            return redirect(url_for("budgets_page", period=pid))
        snap.update(count=n, label=period["label"], at=datetime.now().strftime("%H:%M"))
        g.conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (CLEAR_UNDO_KEY, json.dumps(snap)))
        g.conn.commit()
        return redirect(url_for("budgets_page", period=pid))

    @app.post("/budgets/clear/undo")
    def undo_clear_budgets():
        snap = clear_undo(g.conn)
        if not snap:
            flash("There's nothing to undo.", "info")
            return redirect(url_for("budgets_page"))
        n = db.restore_budgets(g.conn, snap)
        drop_clear_undo(g.conn)
        g.conn.commit()
        flash(f"Restored {n} budget{'' if n == 1 else 's'}.", "success")
        run_alerts(g.conn)
        return redirect(url_for("budgets_page", period=snap["period_id"]))

    # ------------------------------------------------------------ settings (feature 014)
    @app.post("/ui")
    def save_ui():
        if request.headers.get("X-Requested-With") == "fetch":
            resp = current_app.response_class(status=204)
        else:
            resp = redirect(safe_next(request.form.get("next"), url_for("dashboard")))
        theme = request.form.get("theme")
        if theme in THEMES:
            resp.set_cookie("ui_theme", theme, max_age=UI_COOKIE_AGE, samesite="Lax")
        if request.form.get("collapsed") in ("0", "1"):
            resp.set_cookie("ui_nav", "collapsed" if request.form["collapsed"] == "1" else "open",
                            max_age=UI_COOKIE_AGE, samesite="Lax")
        return resp

    @app.get("/settings")
    def settings_account():
        from . import auth
        path = auth.access_file(current_app.config["DB_FILE"] or "data/budget.db")
        return render_template("settings_account.html", tab="account",
                               profile_name=profile_name(g.conn, fallback=False),
                               lan=current_app.config["LOGIN_REQUIRED"], has_password=bool(auth.load_hash(path)),
                               password_changed=get_setting(g.conn, "password_changed"),
                               google_on=GA.is_ready(GA.load(AUTH.data_dir())))

    @app.get("/settings/appearance")
    def settings_appearance():
        return render_template("settings_appearance.html", tab="appearance")

    @app.post("/settings/profile")
    def save_profile():
        name = " ".join((request.form.get("display_name") or "").split())
        if len(name) > 40:
            flash("Use at most 40 characters for the name.", "error")
        else:
            if AUTH.current_role() == "member":
                db.set_member_display_name(g.conn, session.get("email"), name)
            else:
                set_setting(g.conn, "display_name", name)
            flash("Profile saved.", "success")
        return redirect(url_for("settings_account"))

    @app.post("/settings/password")
    @AUTH.owner_only
    def change_password():
        from . import auth
        path = auth.access_file(current_app.config["DB_FILE"] or "data/budget.db")
        stored = auth.load_hash(path)
        current, new, again = (request.form.get(k) or "" for k in ("current", "password", "confirm"))
        if not stored:
            flash("No network password is set yet. Start the app in network mode on this computer to create one.", "error")
        elif not auth.check_password(stored, current):
            flash("The current password is wrong.", "error")
        elif len(new) < 8:
            flash("Use at least 8 characters.", "error")
        elif new != again:
            flash("The two new passwords don't match.", "error")
        else:
            auth.save_hash(path, new)
            set_setting(g.conn, "password_changed", today().isoformat())
            flash("Password changed. Other devices need the new password next time they sign in.", "success")
        return redirect(url_for("settings_account"))

    @app.post("/settings/sign-out-all")
    @AUTH.owner_only
    def sign_out_all():
        epoch = str(int(get_setting(g.conn, "session_epoch", "0") or 0) + 1)
        set_setting(g.conn, "session_epoch", epoch)
        session["epoch"] = epoch
        flash("All other devices are signed out. They need the password to sign in again.", "success")
        return redirect(url_for("settings_account"))

    # ------------------------------------------------------------ sign-in (Settings › Sign-in, feature 017)
    def _signin_page(form=None, status=200):
        cfg = GA.load(AUTH.data_dir())
        uris = ["http://localhost:8000/auth/google/callback", "http://127.0.0.1:8000/auth/google/callback"]
        if cfg["public_url"]:
            uris.append(cfg["public_url"] + "/auth/google/callback")
        return render_template("settings_signin.html", tab="signin", cfg=cfg, missing=GA.missing(cfg),
                               ready=GA.is_ready(cfg), secret_mask=GA.masked(cfg["client_secret"]),
                               uris=uris, members=db.members(g.conn), form=form or {},
                               can_edit=AUTH.request_is_local(cfg),
                               lan=current_app.config["LOGIN_REQUIRED"]), status

    @app.get("/settings/sign-in")
    @AUTH.owner_only
    def settings_signin():
        return _signin_page()

    @app.post("/settings/sign-in/google")
    @AUTH.owner_only
    def save_google_settings():
        cfg = GA.load(AUTH.data_dir())
        if not AUTH.request_is_local(cfg):
            abort(403, "Change Google settings on the computer that runs the app.")
        f = {k: (request.form.get(k) or "").strip() for k in ("owner_email", "client_id", "client_secret", "public_url")}
        error = None
        if not f["owner_email"]:
            error = "Enter the owner's Google email."
        elif not GA.valid_email(f["owner_email"]):
            error = "The owner email doesn't look like an email address."
        elif f["public_url"] and not f["public_url"].lower().startswith("https://"):
            error = "The public address must start with https://."
        elif db.is_member(g.conn, GA.normalize_email(f["owner_email"])):
            error = "That email is a member. Remove it from Members first."
        if error:
            flash(error, "error")
            return _signin_page(form=f, status=400)
        GA.save(AUTH.data_dir(), f["owner_email"], f["client_id"], f["client_secret"] or cfg["client_secret"],
                f["public_url"])
        flash("Google settings saved.", "success")
        return redirect(url_for("settings_signin"))

    @app.post("/settings/members")
    @AUTH.owner_only
    def add_member():
        email = GA.normalize_email(request.form.get("email"))
        cfg = GA.load(AUTH.data_dir())
        if not email:
            flash("Enter an email address.", "error")
        elif not GA.valid_email(email):
            flash("That doesn't look like an email address.", "error")
        elif email == cfg["owner_email"]:
            flash("That is you — you are the owner.", "error")
        elif db.is_member(g.conn, email):
            flash("Already a member.", "error")
        else:
            db.add_member(g.conn, email)
            flash(f"Added {email}. They can sign in with Google now." if GA.is_ready(cfg)
                  else f"Added {email}. They can sign in once Google sign-in is set up.", "success")
        return redirect(url_for("settings_signin") + "#members")

    @app.post("/settings/members/remove")
    @AUTH.owner_only
    def remove_member():
        email = GA.normalize_email(request.form.get("email"))
        if db.remove_member(g.conn, email):
            flash(f"Removed {email}. They lose access on their next page load.", "success")
        else:
            flash("That person isn't a member.", "info")
        return redirect(url_for("settings_signin") + "#members")

    # ------------------------------------------------------------ rules (Settings › Rules)
    @app.get("/rules")
    def rules_page():
        checked, error = current_rules(g.conn)
        test = (request.args.get("test") or "").strip()
        test_type = request.args.get("test_type") if request.args.get("test_type") in TYPES else "expense"
        test_origin = (request.args.get("test_origin") or "").strip()
        test_result = RULES.match(checked, test, test_type, test_origin or None) if test else None
        plan = reapply_plan(g.conn)
        hidden = g.conn.execute("SELECT COUNT(*) FROM transactions WHERE deleted_by LIKE 'rule:%'").fetchone()[0]
        known = {RULES.fold(g_["origin"]) for g_ in checked if g_["origin"]}
        suggestions = sorted({s.split(" ")[0] for s in db.sources(g.conn)} - {""}, key=str.lower)
        return render_template("rules.html", groups=checked, error=error, categories=db.categories(g.conn), plan=plan,
                               hidden=hidden, path=current_app.config["RULES_FILE"], test=test, test_type=test_type,
                               test_origin=test_origin, test_result=test_result,
                               origin_suggestions=[x for x in suggestions if RULES.fold(x) not in known],
                               sources=db.sources(g.conn))

    @app.post("/rules")
    def save_rules():
        rows = list(zip(request.form.getlist("group"), request.form.getlist("keyword"), request.form.getlist("action"),
                        request.form.getlist("category"), request.form.getlist("type")))
        groups, problems = [], []
        for origin, keyword, action, category, ttype in rows:
            if not keyword.strip() and not category.strip():
                continue
            origin = " ".join(origin.split()) or None
            grp = next((x for x in groups if RULES.fold(x["origin"]) == RULES.fold(origin)), None)
            if grp is None:
                grp = {"origin": origin, "raw": []}
                groups.append(grp)
            grp["raw"].append({"keyword": keyword, "action": action, "category": category, "type": ttype})
        out = []
        for grp in groups:
            rules, probs = RULES.validate(grp["raw"])
            problems += [f"{grp['origin'] or 'General'}: {p}" for p in probs]
            out.append({"origin": grp["origin"], "rules": rules})
        if problems:
            for p in problems:
                flash(p, "error")
            return redirect(url_for("rules_page"))
        if not any(x["origin"] is None for x in out):
            out.insert(0, {"origin": None, "rules": []})
        RULES.save(current_app.config["RULES_FILE"], out)
        checked = RULES.check_groups(out, db.categories(g.conn))
        total = sum(len(x["rules"]) for x in out)
        flash(f"Saved {total} rule(s) in {len([x for x in out if x['rules']])} group(s).", "success")
        for grp in checked:
            for r in grp["rules"]:
                if r.get("broken"):
                    flash(f"Rule '{r['keyword']}' ({grp['origin'] or 'General'}) won't be used until it's fixed: "
                          f"{r['broken']}", "warning")
        return redirect(url_for("rules_page"))

    @app.post("/rules/reapply")
    def reapply_rules():
        plan = reapply_plan(g.conn)
        for tx_id, cat_id in plan["recategorize"]:
            g.conn.execute("UPDATE transactions SET category_id = ?, updated_at = datetime('now','localtime') "
                           "WHERE id = ?", (cat_id, tx_id))
        g.conn.executemany("UPDATE transactions SET deleted_by = ?, deleted_at = datetime('now','localtime') WHERE id = ?",
                           [(f"rule:{kw}", tx_id) for tx_id, kw in plan["hide"]])
        restore(g.conn, plan["restore"])
        g.conn.executemany("UPDATE transactions SET card_payment = 1, paid_by_card = 0 WHERE id = ?",
                           [(i,) for i in plan["mark_bill"]])
        # Keep statement rows in sync so a re-import still shows recategorized rows as unchanged.
        rows = {r[0] for r in g.conn.execute(
            f"SELECT statement_row_id FROM transactions WHERE id IN ({','.join('?' * len(plan['recategorize']))})",
            [t for t, _ in plan["recategorize"]])} if plan["recategorize"] else set()
        for row_id in rows:
            g.conn.execute("UPDATE statement_rows SET snapshot = ? WHERE id = ?",
                           (R.snapshot(db.linked_parts(g.conn, row_id)), row_id))
        g.conn.commit()
        n = {k: len(v) for k, v in plan.items()}
        if any(n.values()):
            flash(f"Re-applied rules: {n['recategorize']} moved to a category, {n['hide']} hidden (marked deleted, "
                  f"not removed), {n['restore']} restored, {n['mark_bill']} marked as card bill payments.", "success")
        else:
            flash("Nothing to change: existing imported transactions already follow the rules.", "warning")
        run_alerts(g.conn)
        return redirect(url_for("rules_page"))

    @app.post("/budgets/copy")
    def copy_budgets():
        pid = request.form.get("period_id", type=int)
        from_pid = request.form.get("from_period_id", type=int)
        n = g.conn.execute(
            "INSERT OR REPLACE INTO budgets (period_id, category_id, amount) "
            "SELECT ?, category_id, amount FROM budgets WHERE period_id = ?", (pid, from_pid)).rowcount
        drop_clear_undo(g.conn, pid)
        g.conn.commit()
        flash(f"Copied {n} budget(s) from the previous period." if n else "The previous period has no budgets to copy.",
              "success" if n else "warning")
        run_alerts(g.conn)
        return redirect(url_for("budgets_page", period=pid))

    # ------------------------------------------------------------ playground (feature 010)
    def _playground_form(form):
        """Validate a planned item form. Returns (values, errors)."""
        errors, v = [], {}
        ym = (form.get("first_month") or "").strip()
        if not (len(ym) == 7 and ym[4] == "-" and ym[:4].isdigit() and ym[5:].isdigit()
                and 2000 <= int(ym[:4]) <= 2100 and 1 <= int(ym[5:]) <= 12):
            errors.append("Choose a month.")
        v["first_month"] = ym
        cat = db.category(g.conn, form.get("category_id", type=int))
        if not cat or cat["type"] not in PLAYGROUND_TYPES:
            errors.append(PLAYGROUND_CATEGORY_ERROR)
        else:
            v["category_id"] = cat["id"]
        try:
            v["amount"] = parse_amount(form.get("amount"))
        except AmountError as exc:
            errors.append(str(exc))
        n = _int(form.get("months") or 1)
        if n is None or not 1 <= n <= cardplan.MAX_PARTS:
            errors.append(f"Choose between 1 and {cardplan.MAX_PARTS} months.")
        elif "amount" in v:
            try:
                cardplan.split(v["amount"], n)
            except ValueError as exc:
                errors.append(str(exc))
        v["months"] = n or 1
        v["note"] = (form.get("note") or "").strip()
        v["draft"] = 1 if form.get("draft") else 0
        return v, errors

    def _playground_redirect(ym=None):
        args = {"from": request.form.get("from")} if request.form.get("from") else {}
        return redirect(url_for("playground", **args) + (f"#m-{ym}" if ym else ""))

    @app.get("/playground")
    def playground():
        plist = period_list(g.conn)
        state = card_state(g.conn, plist)
        now = today()
        current = P.date_month(_ranges(plist), now, now)
        start = request.args.get("from") or current
        if not (len(start) == 7 and start[:4].isdigit() and start[5:].isdigit() and 1 <= int(start[5:]) <= 12):
            start = current
        count = min(max(request.args.get("months", 12, type=int) or 12, 1), 24)
        cats = db.categories(g.conn)
        paths = {c["id"]: c["path"] for c in cats}
        types = {c["id"]: c["type"] for c in cats}
        items = {i["id"]: i for i in db.planned_items(g.conn)}
        parts = planned_parts_all(g.conn)
        alloc = state["allocation"]
        months = []
        for k in range(count):
            ym = P.add_months(start, k)
            period = state["month_period"].get(ym)
            others = [m for m in state["months"].get(period["id"], []) if m != ym] if period else []
            mparts = [dict(p, path=paths.get(p["category_id"], "?"), type=types.get(p["category_id"]),
                           item=items[p["item_id"]]) for p in parts if p["month"] == ym]
            mcards = [dict(i, path=paths.get(i["category_id"], "?"), status=cardplan.status(i, alloc),
                           paid=alloc["paid"].get(i["key"], 0), paid_on=alloc["paid_on"].get(i["key"]),
                           pending=i["amount"] - alloc["paid"].get(i["key"], 0))
                      for i in state["items"] if i["month"] == ym]
            by_cat = {}
            for p in mparts:
                if not p["draft"] and p["type"] == "expense":
                    by_cat[p["category_id"]] = by_cat.get(p["category_id"], 0) + p["amount"]
            planned_exp = sum(by_cat.values())
            planned_inc = sum(p["amount"] for p in mparts if not p["draft"] and p["type"] == "income")
            drafts = sum(p["amount"] for p in mparts if p["draft"] and p["type"] == "expense")
            months.append({
                "ym": ym, "period": period, "others": others,
                "status": None if period else ("No period yet" if ym >= current else "No period covers this month"),
                "parts": mparts, "cards": mcards,
                "by_cat": sorted(((paths.get(c, "?"), a) for c, a in by_cat.items()), key=lambda x: x[0].lower()),
                "planned": planned_exp, "with_drafts": planned_exp + drafts, "income": planned_inc,
                "card_total": sum(i["amount"] for i in mcards), "card_paid": sum(i["paid"] for i in mcards),
            })
        return render_template("playground.html", months=months, start=start, count=count, current=current,
                               prev_from=P.add_months(start, -12), next_from=P.add_months(start, 12),
                               categories=[c for c in cats if c["type"] in PLAYGROUND_TYPES],
                               edit=items.get(request.args.get("edit", type=int)))

    @app.get("/playground/add")
    def planned_add_page():
        """024: add a planned item on its own page (phones)."""
        ym = request.args.get("month") or P.date_month(_ranges(period_list(g.conn)), today(), today())
        cats = db.categories(g.conn)
        return render_template("playground_item.html", item=None, ym=ym, start=request.args.get("from") or ym,
                               categories=[c for c in cats if c["type"] in PLAYGROUND_TYPES])

    @app.get("/playground/items/<int:item_id>")
    def planned_item_page(item_id):
        """024: one planned item with its details and actions on its own page (phones)."""
        item = db.planned_item(g.conn, item_id) or abort(404)
        cats = db.categories(g.conn)
        return render_template("playground_item.html", item=item, ym=item["first_month"],
                               start=request.args.get("from") or item["first_month"],
                               path={c["id"]: c["path"] for c in cats}.get(item["category_id"], "?"),
                               categories=[c for c in cats if c["type"] in PLAYGROUND_TYPES])

    @app.post("/playground/items")
    def add_planned():
        v, errors = _playground_form(request.form)
        if errors:
            for e in errors:
                flash(e, "error")
            return _playground_redirect(v.get("first_month"))
        db.save_planned(g.conn, None, v["first_month"], v["months"], v["category_id"], v["amount"], v["note"],
                        v["draft"])
        g.conn.commit()
        path = category_paths(g.conn)[v["category_id"]]
        if v["months"] > 1:
            parts = cardplan.split(v["amount"], v["months"])
            shown = " + ".join(format_idr(p) for p in parts[:3]) + (" + …" if len(parts) > 3 else "")
            flash(f"Planned {format_idr(v['amount'])} for {path}, spread over {v['months']} months from "
                  f"{month_label(v['first_month'])} ({shown}).", "success")
        else:
            flash(f"Planned {format_idr(v['amount'])} for {path} in {month_label(v['first_month'])}.", "success")
        run_alerts(g.conn)
        return _playground_redirect(v["first_month"])

    @app.route("/playground/items/<int:item_id>/edit", methods=["GET", "POST"])
    def edit_planned(item_id):
        item = db.planned_item(g.conn, item_id) or abort(404)
        if request.method == "GET":
            return redirect(url_for("playground", **{"from": item["first_month"], "edit": item_id}) + f"#edit-{item_id}")
        v, errors = _playground_form(request.form)
        if errors:
            for e in errors:
                flash(e, "error")
            return redirect(url_for("playground", **{"from": item["first_month"], "edit": item_id}))
        db.save_planned(g.conn, item_id, v["first_month"], v["months"], v["category_id"], v["amount"], v["note"],
                        v["draft"])
        g.conn.commit()
        flash("Planned item updated." if v["months"] == 1 else f"Updated all {v['months']} parts.", "success")
        run_alerts(g.conn)
        return _playground_redirect(v["first_month"])

    @app.post("/playground/items/<int:item_id>/draft")
    def toggle_planned_draft(item_id):
        item = db.planned_item(g.conn, item_id) or abort(404)
        g.conn.execute("UPDATE planned_items SET draft = ? WHERE id = ?", (0 if item["draft"] else 1, item_id))
        g.conn.commit()
        flash("Now counts in budgets." if item["draft"] else "Marked as draft; it no longer counts in budgets.",
              "success")
        run_alerts(g.conn)
        return _playground_redirect(item["first_month"])

    @app.post("/playground/items/<int:item_id>/delete")
    def delete_planned(item_id):
        item = db.planned_item(g.conn, item_id) or abort(404)
        g.conn.execute("DELETE FROM planned_items WHERE id = ?", (item_id,))
        g.conn.commit()
        flash("Deleted the planned item." if item["months"] == 1 else f"Deleted all {item['months']} parts.",
              "success")
        run_alerts(g.conn)
        return _playground_redirect(item["first_month"])

    # ------------------------------------------------------------ categories
    @app.get("/categories")
    def categories_page():
        counts = {r["category_id"]: r["n"] for r in g.conn.execute(
            "SELECT category_id, COUNT(*) AS n FROM transactions WHERE deleted_by IS NULL GROUP BY category_id")}
        income, expense = db.categories(g.conn, "income"), db.categories(g.conn, "expense")
        for cats in (income, expense):
            for c in cats:
                c["blocked_parents"] = [c["id"]] + tree.descendants(cats, c["id"])
        return render_template("categories.html", income=income, expense=expense, counts=counts)

    def _parent_for(ttype, raw):
        """(parent_id_or_None, error) for a submitted parent id."""
        if not raw:
            return None, None
        parent = db.category(g.conn, _int(raw))
        if not parent or parent["type"] != ttype:
            return None, f"Choose an {ttype} category as the parent."
        return parent["id"], None

    def _sibling_clash(name, ttype, parent_id, exclude_id=None):
        return g.conn.execute(
            "SELECT 1 FROM categories WHERE name = ? AND type = ? AND parent_id IS ? AND id IS NOT ?",
            (name, ttype, parent_id, exclude_id)).fetchone() is not None

    @app.post("/categories")
    def add_category():
        name = " ".join((request.form.get("name") or "").split())
        parent_raw = request.form.get("parent_id") or ""
        parent = db.category(g.conn, _int(parent_raw)) if parent_raw else None
        ttype = parent["type"] if parent else request.form.get("type")
        if not name or ttype not in TYPES:
            flash("Enter a name and choose income or expense.", "error")
        elif parent_raw and not parent:
            flash("That parent category no longer exists.", "error")
        elif _sibling_clash(name, ttype, parent["id"] if parent else None):
            flash(f"'{name}' already exists at that level. Pick another name or parent.", "error")
        else:
            g.conn.execute("INSERT INTO categories (name, type, parent_id) VALUES (?, ?, ?)",
                           (name, ttype, parent["id"] if parent else None))
            g.conn.commit()
            where = f" under {category_paths(g.conn)[parent['id']]}" if parent else ""
            flash(f"Added {ttype} category '{name}'{where}.", "success")
        return redirect(request.form.get("next") or url_for("categories_page"))

    @app.post("/categories/<int:cat_id>/edit")
    def edit_category(cat_id):
        cat = db.category(g.conn, cat_id) or abort(404)
        name = " ".join((request.form.get("name") or cat["name"]).split())
        parent_id, err = _parent_for(cat["type"], request.form.get("parent_id") or "")
        cats = db.categories(g.conn, cat["type"])
        if err:
            flash(err, "error")
        elif not tree.can_move(cats, cat_id, parent_id):
            flash(f"'{cat['name']}' can't be placed inside itself or one of its own subcategories.", "error")
        elif _sibling_clash(name, cat["type"], parent_id, cat_id):
            flash(f"'{name}' already exists at that level. Pick another name or parent.", "error")
        else:
            old_path = category_paths(g.conn)[cat_id]
            g.conn.execute("UPDATE categories SET name = ?, parent_id = ? WHERE id = ?", (name, parent_id, cat_id))
            g.conn.commit()
            new_path = category_paths(g.conn)[cat_id]
            raw, error = RULES.load(current_app.config["RULES_FILE"])
            if old_path != new_path and raw and not error:
                updated = RULES.rename_paths(raw, old_path, new_path)
                if updated != raw:
                    RULES.save(current_app.config["RULES_FILE"], updated)
            flash(f"Saved '{category_paths(g.conn)[cat_id]}'.", "success")
            run_alerts(g.conn)
        return redirect(url_for("categories_page"))

    @app.post("/categories/<int:cat_id>/delete")
    def delete_category(cat_id):
        cat = db.category(g.conn, cat_id) or abort(404)
        kids = g.conn.execute("SELECT COUNT(*) FROM categories WHERE parent_id = ?", (cat_id,)).fetchone()[0]
        if kids:
            flash(f"'{cat['name']}' has {kids} subcategor{'y' if kids == 1 else 'ies'}. "
                  "Move or delete them first.", "error")
            return redirect(url_for("categories_page"))
        if db.planned_count_for_category(g.conn, cat_id):
            flash(f"'{cat['name']}' has planned items in the playground; move or delete them first.", "error")
            return redirect(url_for("categories_page"))
        used = g.conn.execute("SELECT COUNT(*) FROM transactions WHERE category_id = ?", (cat_id,)).fetchone()[0]
        paths = category_paths(g.conn)
        target = None
        if used:
            target = db.category(g.conn, request.form.get("move_to", type=int))
            if not target or target["type"] != cat["type"] or target["id"] == cat_id:
                flash(f"'{cat['name']}' has {used} transaction(s). Choose another {cat['type']} category to move them to.", "error")
                return redirect(url_for("categories_page"))
            g.conn.execute("UPDATE transactions SET category_id = ? WHERE category_id = ?", (target["id"], cat_id))
        g.conn.execute("DELETE FROM categories WHERE id = ?", (cat_id,))
        g.conn.commit()
        flash(f"Deleted '{paths[cat_id]}'." + (f" {used} transaction(s) moved to '{paths[target['id']]}'." if used else ""), "success")
        run_alerts(g.conn)
        return redirect(url_for("categories_page"))

    # ------------------------------------------------------------ import
    @app.get("/import")
    def import_page():
        history = g.conn.execute(
            "SELECT i.*, (SELECT COUNT(*) FROM skipped_rows k WHERE k.import_id = i.id AND k.added_tx_id IS NULL) "
            "AS kept_skipped FROM imports i ORDER BY id DESC LIMIT 50").fetchall()
        waiting = g.conn.execute("SELECT id, source, filename, created_at FROM pending_imports ORDER BY id").fetchall()
        return render_template("import.html", history=history, sources=db.sources(g.conn), waiting=waiting)

    @app.post("/import")
    def upload_statement():
        files = [f for f in request.files.getlist("file") if f and f.filename]
        if not files:
            flash("Choose one or more statement files to upload.", "error")
            return redirect(url_for("import_page"))
        typed_source = " ".join((request.form.get("source") or "").split()) if len(files) == 1 else ""
        queue = []
        for f in files:
            try:
                result = statements.extract(f.filename, f.read())
            except statements.StatementError as exc:
                flash(f"{f.filename}: {exc}", "error")
                continue
            source = typed_source or result["source"] or f.filename.rsplit(".", 1)[0]
            rows = R.assign_occurrences(result["rows"])
            queue.append(g.conn.execute(
                "INSERT INTO pending_imports (source, filename, parser, rows, warnings) VALUES (?, ?, ?, ?, ?)",
                (source, f.filename, result["parser"], json.dumps(rows), json.dumps(result["warnings"]))).lastrowid)
        g.conn.commit()
        if not queue:
            return redirect(url_for("import_page"))
        if len(files) > 1:
            flash(f"{len(queue)} of {len(files)} file(s) extracted. Review them one by one; the next file opens "
                  "after you confirm or cancel.", "success")
        session["import_queue"] = queue
        return redirect(url_for("review_import", pid=queue[0]))

    def next_in_queue(after_pid):
        """Next pending import in this browser's upload batch, if any."""
        queue = session.get("import_queue") or []
        later = queue[queue.index(after_pid) + 1:] if after_pid in queue else []
        for pid in later:
            if g.conn.execute("SELECT 1 FROM pending_imports WHERE id = ?", (pid,)).fetchone():
                return pid
        return None

    @app.get("/import/<int:pid>")
    def review_import(pid):
        pending = g.conn.execute("SELECT * FROM pending_imports WHERE id = ?", (pid,)).fetchone() or abort(404)
        rows = review_rows(g.conn, pending)
        cats = [{"id": c["id"], "name": c["name"], "path": c["path"], "type": c["type"], "depth": c["depth"]}
                for c in db.categories(g.conn)]
        counts = {s: sum(1 for r in rows if r["status"] == s and not r["ignored_by"]) for s in R.ALLOWED_ACTIONS}
        counts["ignored"] = sum(1 for r in rows if r["ignored_by"])
        counts["skipped"] = sum(1 for r in rows if r["action"] == "skip" and r["status"] in (R.NEW, R.DELETED)
                                and not r["ignored_by"])
        counts["shown"] = len(rows) - counts["ignored"]
        queue = session.get("import_queue") or []
        position = (queue.index(pid) + 1, len(queue)) if pid in queue and len(queue) > 1 else None
        return render_template("review.html", pending=pending, rows=rows, cats=cats, counts=counts, position=position,
                               warnings=json.loads(pending["warnings"]))

    @app.get("/imports/<int:import_id>")
    def import_detail(import_id):
        imp = g.conn.execute("SELECT * FROM imports WHERE id = ?", (import_id,)).fetchone() or abort(404)
        kept = [dict(r) for r in g.conn.execute(
            "SELECT * FROM skipped_rows WHERE import_id = ? ORDER BY date, id", (import_id,))]
        for k in kept:
            k["saved_elsewhere"] = not k["added_tx_id"] and stored_row(g.conn, k["source"], k) is not None
        cats = db.categories(g.conn)
        return render_template("import_detail.html", imp=imp, kept=kept, cats=cats)

    @app.post("/imports/<int:import_id>/skipped/<int:row_id>/add")
    def add_skipped_row(import_id, row_id):
        back = url_for("import_detail", import_id=import_id)
        k = g.conn.execute("SELECT * FROM skipped_rows WHERE id = ? AND import_id = ?", (row_id, import_id)).fetchone()
        if not k:
            abort(404)
        if k["added_tx_id"]:
            flash("That row was already added.", "info")
            return redirect(back)
        if stored_row(g.conn, k["source"], k):
            flash("That row is already saved (a later import added it).", "info")
            return redirect(back)
        form = {"type": k["type"], "date": k["date"], "amount": to_input(k["amount"]),
                "category_id": request.form.get("category_id"), "note": request.form.get("note", ""),
                "payment": request.form.get("payment") or "none"}
        v, errs = parse_tx_form(g.conn, form)
        if errs:
            for e in errs:
                flash(e, "error")
            return redirect(back)
        stmt_id = insert_statement_row(g.conn, k["source"], k, import_id)
        tx_id = db.insert_transaction(g.conn, v["date"], v["type"], v["amount"], v["category_id"], k["description"],
                                      v["note"], stmt_id, None, v["paid_by_card"], v["card_payment"])
        g.conn.execute("UPDATE statement_rows SET snapshot = ? WHERE id = ?",
                       (R.snapshot(db.linked_parts(g.conn, stmt_id)), stmt_id))
        g.conn.execute("UPDATE skipped_rows SET added_tx_id = ?, added_at = datetime('now', 'localtime'), "
                       "category_id = ?, note = ?, payment = ? WHERE id = ?",
                       (tx_id, v["category_id"], v["note"], form["payment"], row_id))
        g.conn.execute("UPDATE imports SET added = added + 1, skipped = MAX(skipped - 1, 0) WHERE id = ?",
                       (import_id,))
        save_hint(g.conn, k["description"], v["category_id"])
        g.conn.commit()
        run_alerts(g.conn)
        flash(f"Added {k['description']} ({format_idr(k['amount'])}).", "success")
        return redirect(back)

    @app.post("/import/<int:pid>/cancel")
    def cancel_import(pid):
        g.conn.execute("DELETE FROM pending_imports WHERE id = ?", (pid,))
        g.conn.commit()
        flash("Import cancelled. Nothing was saved from that file.", "success")
        nxt = next_in_queue(pid)
        return redirect(url_for("review_import", pid=nxt) if nxt else url_for("import_page"))

    @app.post("/import/<int:pid>/confirm")
    def confirm_import(pid):
        pending = g.conn.execute("SELECT * FROM pending_imports WHERE id = ?", (pid,)).fetchone()
        if not pending:
            return jsonify(ok=False, error="This import was already confirmed or cancelled."), 404
        payload = request.get_json(silent=True) or {}
        result = apply_import(g.conn, pending, payload.get("rows") or [])
        if not result["ok"]:
            return jsonify(result), 400
        run_alerts(g.conn)
        c = result["counts"]
        flash(f"Import saved: {c['added']} added, {c['overwritten']} overwritten, "
              f"{c['kept']} kept as saved, {c['skipped']} skipped"
              + (f", {c['matched']} matched to transactions you typed in" if c["matched"] else "") + "."
              + (f" Skipped rows are kept under Import › Recent imports if you need one later."
                 if c["kept_for_later"] else ""), "success")
        nxt = next_in_queue(pid)
        return jsonify(ok=True, redirect=url_for("review_import", pid=nxt) if nxt
                       else url_for("transactions", view="all", origin=pending["source"]))


# ---------------------------------------------------------------- import logic

def insert_statement_row(conn, source, row, import_id):
    row = dict(row)
    return conn.execute(
        "INSERT INTO statement_rows (source, fingerprint, occurrence, date, type, amount, description, "
        "ref, import_id, snapshot) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '[]')",
        (source, row["fingerprint"], row["occurrence"], row["date"], row["type"],
         row["amount"], row["description"], row.get("ref"), import_id)).lastrowid


def keep_skipped_row(conn, source, row, import_id, edit):
    """Keep a row the owner skipped, with their category/note/payment, so it can be added later (018)."""
    cat = db.category(conn, _int(edit.get("category_id")))
    payment = edit.get("payment") if edit.get("payment") in ("none", "card", "bill") else "none"
    conn.execute(
        "INSERT INTO skipped_rows (import_id, source, fingerprint, occurrence, date, type, amount, description, ref, "
        "category_id, note, payment) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (import_id, source, row["fingerprint"], row["occurrence"], row["date"], row["type"], row["amount"],
         row["description"], row.get("ref"), cat["id"] if cat and cat["type"] == row["type"] else None,
         (edit.get("note") or "").strip()[:200], payment))


def retarget_row(nxt, new_id):
    """020: a return address ending in #row-<id>[.<neighbour>...] points at `new_id` first (the row was replaced)."""
    base, sep, frag = (nxt or "").partition("#row-")
    return f"{base}#row-{new_id}.{frag}" if sep else nxt


def stored_row(conn, source, row):
    return conn.execute("SELECT * FROM statement_rows WHERE source = ? AND fingerprint = ? AND occurrence = ?",
                        (source, row["fingerprint"], row["occurrence"])).fetchone()


def review_rows(conn, pending):
    """Extracted rows with live status, default action, suggestions and saved values."""
    cat_names = category_paths(conn)
    checked, _ = current_rules(conn)
    out = []
    for idx, row in enumerate(json.loads(pending["rows"])):
        stored = stored_row(conn, pending["source"], row)
        parts = db.linked_parts(conn, stored["id"]) if stored else []
        status = R.classify(stored["snapshot"] if stored else None, parts)
        uncertain = list(row.get("uncertain") or [])
        if parts:
            category_id, note = parts[0]["category_id"], parts[0]["note"]
        else:
            category_id, guessed = suggest_category(conn, row["description"], row["type"])
            note = ""
            if guessed:
                uncertain.append("category")
        rule = ignored_by = None
        payment = ("bill" if parts[0]["card_payment"] else "card" if parts[0]["paid_by_card"] else "none") \
            if parts else "none"
        action = R.DEFAULT_ACTION[status]
        if status in (R.NEW, R.DELETED):
            m = RULES.match(checked, row["description"], row["type"], pending["source"])
            if m and m["action"] == "ignore":
                ignored_by, action = m["keyword"], "skip"
            elif m:
                rule, category_id = m["keyword"], m["category_id"]
                uncertain = [u for u in uncertain if u != "category"]
                if m["action"] == "card_bill" and row["type"] == "expense":
                    payment = "bill"
        saved = [{
            "date": p["date"], "type": p["type"], "amount": format_idr(p["amount"]),
            "category": cat_names.get(p["category_id"], "?"), "description": p["description"], "note": p["note"],
        } for p in parts]
        out.append({
            "idx": idx, "status": status, "action": action, "rule": rule, "ignored_by": ignored_by,
            "cents": row["amount"], "match_tx_id": None, "manual": None,
            "payment": payment,
            "allowed": list(R.ALLOWED_ACTIONS[status]),
            "date": row["date"], "description": row["description"], "type": row["type"],
            "amount": to_input(row["amount"]), "amount_display": format_idr(row["amount"]),
            "category_id": category_id, "note": note, "uncertain": uncertain, "ref": row.get("ref"),
            "hint_key": R.hint_key(row["description"]),
            "saved": saved,
            "diff": R.differing_fields(stored["snapshot"], parts) if status == R.OUT_OF_SYNC else [],
            "original": [{"category": cat_names.get(p["category_id"], "?"), "note": p["note"],
                          "amount": format_idr(p["amount"])} for p in json.loads(stored["snapshot"])]
            if stored else [],
        })
    _flag_manual_matches(conn, out, cat_names)
    conn.commit()
    return out


def manual_candidates(conn, dates):
    """Transactions typed in by hand that a bank row could be the same as (018): not from an import,
    not hidden, not split and not shared with friends."""
    if not dates:
        return []
    return [dict(t) for t in conn.execute(
        f"""SELECT id, date, type, amount, category_id, note, description, paid_by_card FROM transactions
            WHERE statement_row_id IS NULL AND deleted_by IS NULL AND split_group IS NULL
              AND id NOT IN (SELECT tx_id FROM shares) AND date IN ({",".join("?" * len(dates))})
            ORDER BY id""", sorted(dates))]


def _flag_manual_matches(conn, rows, cat_names):
    """Mark new rows that look like a manual transaction as Possible match (018)."""
    new = [r for r in rows if r["status"] == R.NEW and not r["ignored_by"]]
    manual = manual_candidates(conn, {r["date"] for r in new})
    pairs = R.match_manual([{"idx": r["idx"], "date": r["date"], "type": r["type"], "amount": r["cents"],
                             "category_id": r["category_id"]} for r in new], manual)
    by_id = {t["id"]: t for t in manual}
    for r in new:
        t = by_id.get(pairs.get(r["idx"]))
        if not t:
            continue
        r.update(status=R.MATCH, action=None, allowed=list(R.ALLOWED_ACTIONS[R.MATCH]), match_tx_id=t["id"],
                 manual={"date": _d(t["date"]).strftime("%d %b"), "amount": format_idr(t["amount"]), "type": t["type"],
                         "category": cat_names.get(t["category_id"], "?"),
                         "note": t["note"] or t["description"], "card": bool(t["paid_by_card"])})


def parse_parts(conn, ttype, total, raw_parts):
    """Validate split parts [(amount, category_id, note)] that must add up to `total` exactly."""
    parts, errors = [], []
    for n, (amount, cat_id, note) in enumerate(raw_parts, 1):
        try:
            cents = parse_amount(amount)
        except AmountError as exc:
            errors.append(f"Part {n}: {exc}")
            continue
        cat = db.category(conn, _int(cat_id))
        if not cat or cat["type"] != ttype:
            errors.append(f"Part {n}: choose an {ttype} category.")
            continue
        parts.append({"amount": cents, "category_id": cat["id"], "note": (note or "").strip()})
    if len(raw_parts) < 2:
        errors.append("A split needs at least two parts.")
    if not errors and sum(p["amount"] for p in parts) != total:
        diff = total - sum(p["amount"] for p in parts)
        errors.append(f"Parts must add up to {format_idr(total)} "
                      f"({format_idr(abs(diff))} {'left to allocate' if diff > 0 else 'too much'}).")
    return parts, errors


def apply_import(conn, pending, edits):
    """Validate the user's review choices and save them. Returns {"ok", "errors"|"counts"}."""
    extracted = json.loads(pending["rows"])
    reviewed = review_rows(conn, pending)
    edits_by_idx = {e.get("idx"): e for e in edits if isinstance(e, dict)}
    errors, plan = {}, []
    for idx, row in enumerate(extracted):
        e = edits_by_idx.get(idx, {})
        rv = reviewed[idx]
        stored = stored_row(conn, pending["source"], row)
        parts = db.linked_parts(conn, stored["id"]) if stored else []
        status = rv["status"]
        if e.get("status") and e["status"] != status:
            return {"ok": False, "error": "Your data changed since this file was extracted. Please extract it again."}
        action = e.get("action") or R.DEFAULT_ACTION[status]
        if status == R.MATCH and not action:
            errors[idx] = "Choose Same or Different: this looks like a transaction you typed in by hand."
            continue
        if action not in R.ALLOWED_ACTIONS[status]:
            errors[idx] = f"'{action}' isn't allowed for a {status.replace('_', ' ')} row."
            continue
        item = {"idx": idx, "row": row, "stored": stored, "parts": parts, "action": action, "review": rv, "edit": e}
        if action in R.ADDING:
            v, errs = parse_tx_form(conn, e)
            v["description"] = " ".join((e.get("description") or row["description"]).split())
            if not errs and e.get("parts"):
                split, perrs = parse_parts(conn, v["type"], v["amount"],
                                           [(p.get("amount"), p.get("category_id"), p.get("note")) for p in e["parts"]])
                errs += perrs
                v["split"] = split
            if errs:
                errors[idx] = " ".join(errs)
                continue
            item["values"] = v
        plan.append(item)
    if errors:
        return {"ok": False, "errors": {str(k): v for k, v in errors.items()},
                "error": f"{len(errors)} row(s) need attention."}

    counts = {"added": 0, "overwritten": 0, "kept": 0, "skipped": 0, "matched": 0, "kept_for_later": 0}
    import_id = conn.execute("INSERT INTO imports (source, filename) VALUES (?, ?)",
                             (pending["source"], pending["filename"])).lastrowid
    for item in plan:
        action, row, stored = item["action"], item["row"], item["stored"]
        if action == "same":
            row_id = insert_statement_row(conn, pending["source"], row, import_id)
            conn.execute("UPDATE transactions SET statement_row_id = ? WHERE id = ?",
                         (row_id, item["review"]["match_tx_id"]))
            conn.execute("UPDATE statement_rows SET snapshot = ? WHERE id = ?",
                         (R.snapshot(db.linked_parts(conn, row_id)), row_id))
            counts["matched"] += 1
            continue
        if action in ("keep", "skip"):
            counts["kept" if action == "keep" else "skipped"] += 1
            if action == "skip" and item["review"]["status"] == R.NEW and not item["review"]["ignored_by"]:
                keep_skipped_row(conn, pending["source"], row, import_id, item["edit"])
                counts["kept_for_later"] += 1
            continue
        v = item["values"]
        if stored is None:
            row_id = insert_statement_row(conn, pending["source"], row, import_id)
        else:
            row_id = stored["id"]
            conn.execute("DELETE FROM transactions WHERE statement_row_id = ?", (row_id,))
        split = v.get("split") or [{"amount": v["amount"], "category_id": v["category_id"], "note": v["note"]}]
        group = uuid.uuid4().hex if len(split) > 1 else None
        for p in split:
            db.insert_transaction(conn, v["date"], v["type"], p["amount"], p["category_id"], v["description"],
                                  p["note"], row_id, group, v["paid_by_card"], v["card_payment"])
        conn.execute("UPDATE statement_rows SET snapshot = ?, import_id = ? WHERE id = ?",
                     (R.snapshot(db.linked_parts(conn, row_id)), import_id, row_id))
        save_hint(conn, row["description"], split[0]["category_id"])
        counts["overwritten" if action == "overwrite" else "added"] += 1
    conn.execute("UPDATE imports SET added=?, overwritten=?, kept=?, skipped=?, matched=? WHERE id=?",
                 (counts["added"], counts["overwritten"], counts["kept"], counts["skipped"], counts["matched"],
                  import_id))
    conn.execute("DELETE FROM pending_imports WHERE id = ?", (pending["id"],))
    conn.commit()
    return {"ok": True, "counts": counts}
