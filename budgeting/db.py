"""SQLite storage. One local file; back it up by copying it."""

import os
import sqlite3
from datetime import datetime
from pathlib import Path

from . import tree

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "data" / "budget.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS categories (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL COLLATE NOCASE,
    type TEXT NOT NULL CHECK (type IN ('income', 'expense')),
    parent_id INTEGER REFERENCES categories(id) ON DELETE RESTRICT  -- sibling names unique: enforced in app
);
CREATE TABLE IF NOT EXISTS periods (
    id INTEGER PRIMARY KEY,
    start_date TEXT NOT NULL UNIQUE,
    end_date TEXT  -- NULL: runs until the day before the next period starts (or open)
);
CREATE TABLE IF NOT EXISTS budgets (
    period_id INTEGER NOT NULL REFERENCES periods(id) ON DELETE CASCADE,
    category_id INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE,
    amount INTEGER NOT NULL CHECK (amount > 0),
    PRIMARY KEY (period_id, category_id)
);
CREATE TABLE IF NOT EXISTS imports (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    filename TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    added INTEGER NOT NULL DEFAULT 0,
    overwritten INTEGER NOT NULL DEFAULT 0,
    kept INTEGER NOT NULL DEFAULT 0,
    skipped INTEGER NOT NULL DEFAULT 0,
    matched INTEGER NOT NULL DEFAULT 0     -- 018: rows confirmed as the same as a manual transaction
);
CREATE TABLE IF NOT EXISTS statement_rows (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    occurrence INTEGER NOT NULL,
    date TEXT NOT NULL,
    type TEXT NOT NULL,
    amount INTEGER NOT NULL,
    description TEXT NOT NULL,
    ref TEXT,
    import_id INTEGER REFERENCES imports(id),
    snapshot TEXT NOT NULL,
    UNIQUE (source, fingerprint, occurrence)
);
CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY,
    date TEXT NOT NULL,
    type TEXT NOT NULL CHECK (type IN ('income', 'expense')),
    amount INTEGER NOT NULL CHECK (amount > 0),
    category_id INTEGER NOT NULL REFERENCES categories(id),
    description TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    statement_row_id INTEGER REFERENCES statement_rows(id) ON DELETE SET NULL,
    split_group TEXT,
    deleted_by TEXT,            -- soft delete: 'rule:<keyword>' when hidden by an ignore rule
    deleted_at TEXT,
    keep_override INTEGER NOT NULL DEFAULT 0,  -- 1: restored by the user, ignore rules leave it alone
    paid_by_card INTEGER NOT NULL DEFAULT 0,   -- 1: bought with the credit card
    card_payment INTEGER NOT NULL DEFAULT 0,   -- 1: the credit card bill payment (pays card bill items)
    card_billing TEXT NOT NULL DEFAULT 'this', -- card purchase plan: billed 'this' period or 'next' month
    card_installments INTEGER NOT NULL DEFAULT 1,  -- card purchase plan: 1..36 installments
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_tx_date ON transactions(date);
CREATE INDEX IF NOT EXISTS idx_tx_row ON transactions(statement_row_id);
CREATE TABLE IF NOT EXISTS pending_imports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,  -- never reuse ids: an old review tab must not confirm a newer upload
    source TEXT NOT NULL,
    filename TEXT NOT NULL,
    parser TEXT NOT NULL,
    rows TEXT NOT NULL,
    warnings TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE TABLE IF NOT EXISTS category_hints (
    key TEXT PRIMARY KEY,
    category_id INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS default_budgets (
    category_id INTEGER PRIMARY KEY REFERENCES categories(id) ON DELETE CASCADE,
    amount INTEGER NOT NULL CHECK (amount > 0)
);
CREATE TABLE IF NOT EXISTS planned_items (
    id INTEGER PRIMARY KEY,
    first_month TEXT NOT NULL CHECK (first_month GLOB '[0-9][0-9][0-9][0-9]-[0-1][0-9]'),
    months INTEGER NOT NULL DEFAULT 1 CHECK (months BETWEEN 1 AND 36),
    category_id INTEGER NOT NULL REFERENCES categories(id) ON DELETE RESTRICT,
    amount INTEGER NOT NULL CHECK (amount > 0),   -- total; split over `months` by cardplan.split
    note TEXT NOT NULL DEFAULT '',
    draft INTEGER NOT NULL DEFAULT 0,             -- 1: what-if, counts in no budget
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS shares (                 -- feature 016: a friend's part of a purchase
    id INTEGER PRIMARY KEY,
    tx_id INTEGER NOT NULL UNIQUE REFERENCES transactions(id) ON DELETE CASCADE,
    person TEXT NOT NULL COLLATE NOCASE,          -- '' for a group share (018)
    label TEXT NOT NULL DEFAULT '',               -- 018: how a group share is listed on Owed to me
    forgiven INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE TABLE IF NOT EXISTS repayments (             -- feature 016: part of an incoming transfer that repays a share
    id INTEGER PRIMARY KEY,
    share_id INTEGER NOT NULL REFERENCES shares(id) ON DELETE CASCADE,
    tx_id INTEGER NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
    amount INTEGER NOT NULL CHECK (amount > 0),
    from_name TEXT NOT NULL DEFAULT ''              -- 018: optional name of who paid, for display
);
CREATE INDEX IF NOT EXISTS idx_repay_share ON repayments(share_id);
CREATE INDEX IF NOT EXISTS idx_repay_tx ON repayments(tx_id);
CREATE TABLE IF NOT EXISTS members (                -- feature 017: people the owner lets in with Google
    email TEXT PRIMARY KEY COLLATE NOCASE,
    name TEXT NOT NULL DEFAULT '',                  -- from Google
    display_name TEXT NOT NULL DEFAULT '',          -- the member's own profile name
    added_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    last_login_at TEXT
);
CREATE TABLE IF NOT EXISTS skipped_rows (           -- feature 018: rows skipped at confirm, can be added later
    id INTEGER PRIMARY KEY,
    import_id INTEGER NOT NULL REFERENCES imports(id) ON DELETE CASCADE,
    source TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    occurrence INTEGER NOT NULL,
    date TEXT NOT NULL,
    type TEXT NOT NULL,
    amount INTEGER NOT NULL,
    description TEXT NOT NULL,
    ref TEXT,
    category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL,
    note TEXT NOT NULL DEFAULT '',
    payment TEXT NOT NULL DEFAULT 'none',
    added_tx_id INTEGER REFERENCES transactions(id) ON DELETE SET NULL,
    added_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_skipped_import ON skipped_rows(import_id);
CREATE TABLE IF NOT EXISTS alerts_shown (
    period_id INTEGER NOT NULL REFERENCES periods(id) ON DELETE CASCADE,
    category_id INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE,
    threshold INTEGER NOT NULL,
    PRIMARY KEY (period_id, category_id, threshold)
);
"""

# (name, type, parent name)
DEFAULT_CATEGORIES = [
    ("Food", "expense", None), ("Cooking", "expense", "Food"), ("Eating Out", "expense", "Food"),
    ("Transport", "expense", None), ("Bills", "expense", None), ("Entertainment", "expense", None),
    ("Monthly Expenses", "expense", None), ("Other Expense", "expense", None),
    ("Salary", "income", None), ("Other Income", "income", None),
]
FALLBACK_CATEGORY = {"expense": "Other Expense", "income": "Other Income"}


def db_path():
    return Path(os.environ.get("BUDGET_DB") or DEFAULT_PATH)


def rules_path(db_file=None):
    """Rules JSON lives next to the database unless BUDGET_RULES points elsewhere."""
    return Path(os.environ.get("BUDGET_RULES") or Path(db_file or db_path()).with_name("category_rules.json"))


def connect(path=None):
    path = Path(path or db_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init(conn):
    """Create or upgrade the database. Returns the set of upgrades applied (e.g. {"card_plan"})."""
    tx_cols = _columns(conn, "transactions")
    upgrades = {"card_plan"} if tx_cols and "card_billing" not in tx_cols else set()
    migrate(conn)
    conn.executescript(SCHEMA)
    for table, column, ddl in (
            ("members", "display_name", "TEXT NOT NULL DEFAULT ''"),     # 017: per-account names
            ("imports", "matched", "INTEGER NOT NULL DEFAULT 0"),       # 018
            ("shares", "label", "TEXT NOT NULL DEFAULT ''"),            # 018
            ("repayments", "from_name", "TEXT NOT NULL DEFAULT ''"),    # 018
            ("periods", "name", "TEXT NOT NULL DEFAULT ''")):           # 027: optional period name
        if column not in _columns(conn, table):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
    conn.commit()
    if conn.execute("SELECT COUNT(*) FROM categories").fetchone()[0] == 0:
        ids = {}
        for name, ttype, parent in DEFAULT_CATEGORIES:
            ids[name] = conn.execute("INSERT INTO categories (name, type, parent_id) VALUES (?, ?, ?)",
                                     (name, ttype, ids.get(parent))).lastrowid
    conn.commit()
    return upgrades


def _columns(conn, table):
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]


def migrate(conn):
    """Upgrade an older database in place, after backing it up next to the original file."""
    cat_cols, period_cols = _columns(conn, "categories"), _columns(conn, "periods")
    needs_categories = bool(cat_cols) and "parent_id" not in cat_cols
    needs_periods = bool(period_cols) and "end_date" not in period_cols
    tx_cols = _columns(conn, "transactions")
    needs_soft_delete = bool(tx_cols) and "deleted_by" not in tx_cols
    needs_card = bool(tx_cols) and "paid_by_card" not in tx_cols
    needs_plan = bool(tx_cols) and "card_billing" not in tx_cols
    if not (needs_categories or needs_periods or needs_soft_delete or needs_card or needs_plan):
        return None
    backup = backup_file(conn)
    if needs_plan:
        conn.execute("ALTER TABLE transactions ADD COLUMN card_billing TEXT NOT NULL DEFAULT 'this'")
        conn.execute("ALTER TABLE transactions ADD COLUMN card_installments INTEGER NOT NULL DEFAULT 1")
        conn.commit()
    if needs_card:
        conn.execute("ALTER TABLE transactions ADD COLUMN paid_by_card INTEGER NOT NULL DEFAULT 0")
        conn.execute("ALTER TABLE transactions ADD COLUMN card_payment INTEGER NOT NULL DEFAULT 0")
        conn.commit()
    if needs_soft_delete:
        conn.execute("ALTER TABLE transactions ADD COLUMN deleted_by TEXT")
        conn.execute("ALTER TABLE transactions ADD COLUMN deleted_at TEXT")
        conn.execute("ALTER TABLE transactions ADD COLUMN keep_override INTEGER NOT NULL DEFAULT 0")
        conn.commit()
    if needs_periods:
        conn.execute("ALTER TABLE periods ADD COLUMN end_date TEXT")
        conn.commit()
    if needs_categories:
        # Rebuild to drop the old UNIQUE(name, type) and add parent_id, keeping every id.
        conn.commit()
        conn.execute("PRAGMA foreign_keys = OFF")
        try:
            conn.executescript("""
                BEGIN;
                CREATE TABLE categories_new (
                    id INTEGER PRIMARY KEY,
                    name TEXT NOT NULL COLLATE NOCASE,
                    type TEXT NOT NULL CHECK (type IN ('income', 'expense')),
                    parent_id INTEGER REFERENCES categories(id) ON DELETE RESTRICT
                );
                INSERT INTO categories_new (id, name, type, parent_id) SELECT id, name, type, NULL FROM categories;
                DROP TABLE categories;
                ALTER TABLE categories_new RENAME TO categories;
                COMMIT;
            """)
        finally:
            conn.execute("PRAGMA foreign_keys = ON")
        problems = conn.execute("PRAGMA foreign_key_check").fetchall()
        if problems:
            raise RuntimeError(f"Database upgrade found broken references; your backup is at {backup}")
    return backup


def backup_file(conn):
    """Copy the database to budget.backup-YYYYmmdd-HHMMSS.db beside it. Returns the path (None if in-memory)."""
    main = next((r[2] for r in conn.execute("PRAGMA database_list") if r[1] == "main"), "")
    if not main:
        return None
    src = Path(main)
    dest = src.with_name(f"{src.stem}.backup-{datetime.now():%Y%m%d-%H%M%S}{src.suffix}")
    target = sqlite3.connect(dest)
    with target:
        conn.backup(target)
    target.close()
    return dest


# ---------------------------------------------------------------- categories

def categories(conn, ttype=None):
    """Categories in tree order (expense tree first), as dicts with depth, path, ancestors, has_children."""
    rows = conn.execute("SELECT * FROM categories").fetchall()
    types = [ttype] if ttype else ["expense", "income"]
    return [c for t in types for c in tree.ordered(r for r in rows if r["type"] == t)]


def category(conn, cat_id):
    return conn.execute("SELECT * FROM categories WHERE id = ?", (cat_id,)).fetchone()


def fallback_category_id(conn, ttype):
    """Id of the 'Other ...' category for a type, creating it if the user deleted it."""
    name = FALLBACK_CATEGORY[ttype]
    row = conn.execute("SELECT id FROM categories WHERE name = ? AND type = ? ORDER BY parent_id IS NOT NULL, id",
                       (name, ttype)).fetchone()
    if row:
        return row["id"]
    return conn.execute("INSERT INTO categories (name, type) VALUES (?, ?)", (name, ttype)).lastrowid


def card_category_id(conn):
    """The "Credit Card" expense category that receives card bill remainders (created when missing).

    Its id is remembered in settings, so the user may rename or move it.
    """
    row = conn.execute("SELECT value FROM settings WHERE key = 'card_category_id'").fetchone()
    if row and conn.execute("SELECT 1 FROM categories WHERE id = ? AND type = 'expense'", (row[0],)).fetchone():
        return int(row[0])
    found = conn.execute("SELECT id FROM categories WHERE name = 'Credit Card' AND type = 'expense' "
                         "ORDER BY parent_id IS NOT NULL, id").fetchone()
    cat_id = found[0] if found else conn.execute(
        "INSERT INTO categories (name, type) VALUES ('Credit Card', 'expense')").lastrowid
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('card_category_id', ?)", (str(cat_id),))
    conn.commit()
    return cat_id


def _system_category(conn, key, name, ttype):
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    if row and conn.execute("SELECT 1 FROM categories WHERE id = ? AND type = ?", (row[0], ttype)).fetchone():
        return int(row[0])
    found = conn.execute("SELECT id FROM categories WHERE name = ? AND type = ? ORDER BY parent_id IS NOT NULL, id",
                         (name, ttype)).fetchone()
    cat_id = found[0] if found else conn.execute(
        "INSERT INTO categories (name, type) VALUES (?, ?)", (name, ttype)).lastrowid
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, str(cat_id)))
    conn.commit()
    return cat_id


def friends_paid_category_id(conn):
    """The "Paid for friends" expense category for friends' shares (016; created when missing, renamable)."""
    return _system_category(conn, "friends_paid_category_id", "Paid for friends", "expense")


def friends_repaid_category_id(conn):
    """The "Repaid by friends" income category for repayments (016; created when missing, renamable)."""
    return _system_category(conn, "friends_repaid_category_id", "Repaid by friends", "income")


# ---------------------------------------------------------------- periods

def periods(conn):
    return conn.execute("SELECT * FROM periods ORDER BY start_date").fetchall()


# ---------------------------------------------------------------- transactions

TX_SELECT = """
SELECT t.*, c.name AS category_name, s.source AS source
FROM transactions t
JOIN categories c ON c.id = t.category_id
LEFT JOIN statement_rows s ON s.id = t.statement_row_id
"""


def transaction(conn, tx_id):
    return conn.execute(TX_SELECT + " WHERE t.id = ?", (tx_id,)).fetchone()


SORTS = {
    "date": "t.date {d}, t.id {d}",
    "description": "LOWER(COALESCE(NULLIF(t.note, ''), t.description)) {d}, t.date DESC",
    "category": "LOWER(c.name) {d}, t.date DESC",
    "amount": "t.amount {d}, t.date DESC",  # by size, income or expense
    "origin": "LOWER(COALESCE(s.source, '')) {d}, t.date DESC",
}


def transactions_between(conn, start=None, end=None, category_ids=None, ttype=None, origin=None,
                         outside=None, deleted=False, sort="date", direction="desc", card=None):
    """Transactions filtered by date range, categories, type and origin.

    outside: list of (start, end_or_None) ranges; only transactions in none of them are returned
    (used for "No period").
    deleted: False lists active transactions only; True lists only those hidden by a rule.
    """
    sql, args = TX_SELECT + (" WHERE t.deleted_by IS NOT NULL" if deleted else " WHERE t.deleted_by IS NULL"), []
    if start:
        sql += " AND t.date >= ?"
        args.append(start)
    if end:
        sql += " AND t.date <= ?"
        args.append(end)
    for s, e in outside or []:
        sql += " AND NOT (t.date >= ? AND (? IS NULL OR t.date <= ?))"
        args += [s, e, e]
    if category_ids:
        sql += f" AND t.category_id IN ({','.join('?' * len(category_ids))})"
        args += list(category_ids)
    if ttype:
        sql += " AND t.type = ?"
        args.append(ttype)
    if card == "card":
        sql += " AND t.paid_by_card = 1"
    elif card == "bill":
        sql += " AND t.card_payment = 1"
    if origin == "manual":
        sql += " AND t.statement_row_id IS NULL"
    elif origin:
        sql += " AND s.source = ?"
        args.append(origin)
    order = SORTS.get(sort, SORTS["date"]).format(d="ASC" if direction == "asc" else "DESC")
    sql += " ORDER BY " + order
    return conn.execute(sql, args).fetchall()


def insert_transaction(conn, date, ttype, amount, category_id, description="", note="",
                       statement_row_id=None, split_group=None, paid_by_card=0, card_payment=0,
                       card_billing="this", card_installments=1):
    return conn.execute(
        """INSERT INTO transactions (date, type, amount, category_id, description, note,
                                     statement_row_id, split_group, paid_by_card, card_payment,
                                     card_billing, card_installments)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (date, ttype, amount, category_id, description or "", note or "", statement_row_id, split_group,
         int(bool(paid_by_card)), int(bool(card_payment)),
         card_billing if paid_by_card else "this", int(card_installments) if paid_by_card else 1),
    ).lastrowid


# ---------------------------------------------------------------- planned items (playground, feature 010)

def planned_items(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM planned_items ORDER BY first_month, id")]


def planned_item(conn, item_id):
    row = conn.execute("SELECT * FROM planned_items WHERE id = ?", (item_id,)).fetchone()
    return dict(row) if row else None


def save_planned(conn, item_id, first_month, months, category_id, amount, note, draft):
    values = (first_month, months, category_id, amount, note or "", int(bool(draft)))
    if item_id:
        conn.execute("UPDATE planned_items SET first_month=?, months=?, category_id=?, amount=?, note=?, draft=? "
                     "WHERE id=?", values + (item_id,))
        return item_id
    return conn.execute("INSERT INTO planned_items (first_month, months, category_id, amount, note, draft) "
                        "VALUES (?, ?, ?, ?, ?, ?)", values).lastrowid


def planned_count_for_category(conn, category_id):
    return conn.execute("SELECT COUNT(*) FROM planned_items WHERE category_id = ?", (category_id,)).fetchone()[0]


def linked_parts(conn, statement_row_id):
    return [dict(r) for r in conn.execute(
        "SELECT * FROM transactions WHERE statement_row_id = ? ORDER BY id", (statement_row_id,))]


def sources(conn):
    return [r[0] for r in conn.execute("SELECT DISTINCT source FROM statement_rows ORDER BY source")]


# ---------------------------------------------------------------- feature 015: clear budgets

def budget_counts(conn, period_id):
    """How many budget rows the period has per category type, and how many defaults exist."""
    counts = {"expense": 0, "income": 0}
    for t, n in conn.execute("SELECT c.type, COUNT(*) FROM budgets b JOIN categories c ON c.id = b.category_id "
                             "WHERE b.period_id = ? GROUP BY c.type", (period_id,)):
        counts[t] = n
    counts["defaults"] = conn.execute("SELECT COUNT(*) FROM default_budgets").fetchone()[0]
    return counts


def clear_budgets(conn, period_id, expense=True, income=True, defaults=False):
    """Delete the period's budgets of the chosen types (and optionally all defaults).

    Returns an undo snapshot {"period_id", "budgets": [[category_id, cents]], "defaults": [[...]]}.
    Transactions, periods, categories and Playground items are never touched. Caller commits."""
    types = [t for t, on in (("expense", expense), ("income", income)) if on]
    snap = {"period_id": period_id, "budgets": [], "defaults": []}
    if types:
        marks = ",".join("?" * len(types))
        rows = conn.execute(f"SELECT b.category_id, b.amount FROM budgets b JOIN categories c ON c.id = b.category_id "
                            f"WHERE b.period_id = ? AND c.type IN ({marks}) ORDER BY b.category_id",
                            (period_id, *types)).fetchall()
        snap["budgets"] = [[r[0], r[1]] for r in rows]
        conn.executemany("DELETE FROM budgets WHERE period_id = ? AND category_id = ?",
                         [(period_id, r[0]) for r in rows])
    if defaults:
        snap["defaults"] = [[r[0], r[1]] for r in conn.execute(
            "SELECT category_id, amount FROM default_budgets ORDER BY category_id")]
        conn.execute("DELETE FROM default_budgets")
    return snap


def restore_budgets(conn, snap):
    """Put back the rows of a clear_budgets snapshot (categories deleted since then are skipped). Caller commits."""
    alive = {r[0] for r in conn.execute("SELECT id FROM categories")}
    n = 0
    for cat, cents in snap.get("budgets", []):
        if cat in alive:
            conn.execute("INSERT OR REPLACE INTO budgets (period_id, category_id, amount) VALUES (?, ?, ?)",
                         (snap["period_id"], cat, cents))
            n += 1
    for cat, cents in snap.get("defaults", []):
        if cat in alive:
            conn.execute("INSERT OR REPLACE INTO default_budgets (category_id, amount) VALUES (?, ?)", (cat, cents))
            n += 1
    return n


# ---------------------------------------------------------------- feature 016: paid for friends

def add_share(conn, tx_id, person="", label=""):
    """A friend's part of a purchase: per person (016) or one group share with a label (018)."""
    return conn.execute("INSERT INTO shares (tx_id, person, label) VALUES (?, ?, ?)",
                        (tx_id, " ".join((person or "").split()), " ".join((label or "").split()))).lastrowid


def share_name(s):
    """How a share is listed: its label, else the friend's name, else the purchase note (018)."""
    return s["label"] or s["person"] or s["note"] or s["description"] or "Shared purchase"


def all_shares(conn):
    """Every share of a live transaction with its amount, repaid total and what is still owed, oldest first."""
    rows = conn.execute(
        """SELECT s.id, s.tx_id, s.person, s.label, s.forgiven, t.amount, t.date, t.category_id, t.note,
                  t.description, t.paid_by_card, t.split_group,
                  COALESCE((SELECT SUM(r.amount) FROM repayments r JOIN transactions rt ON rt.id = r.tx_id
                            WHERE r.share_id = s.id AND rt.deleted_by IS NULL), 0) AS repaid
           FROM shares s JOIN transactions t ON t.id = s.tx_id
           WHERE t.deleted_by IS NULL ORDER BY t.date, s.id""").fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["owed"] = 0 if d["forgiven"] else max(d["amount"] - d["repaid"], 0)
        d["status"] = ("forgiven" if d["forgiven"] else "repaid" if d["repaid"] >= d["amount"]
                       else "partly" if d["repaid"] else "open")
        d["group"] = not d["person"]
        d["name"] = share_name(d)
        out.append(d)
    return out


def share(conn, share_id):
    return next((s for s in all_shares(conn) if s["id"] == share_id), None)


def all_repayments(conn):
    """Links of live repayment transactions: id, share_id, tx_id, amount, date, person, from_name, note."""
    return [dict(r) for r in conn.execute(
        """SELECT r.id, r.share_id, r.tx_id, r.amount, r.from_name, t.date, t.note, t.description,
                  t.statement_row_id, s.person
           FROM repayments r
           JOIN transactions t ON t.id = r.tx_id JOIN shares s ON s.id = r.share_id
           WHERE t.deleted_by IS NULL ORDER BY t.date, r.id""")]


def people(conn):
    """Distinct friend names, most recently used first."""
    return [r[0] for r in conn.execute(
        "SELECT person FROM shares WHERE person != '' GROUP BY person ORDER BY MAX(id) DESC")]


def link_repayment(conn, tx_id, person, cents):
    """Link up to `cents` of repayment transaction `tx_id` to `person`'s open shares, oldest first.

    Returns the cents actually linked (never more than they owe). Caller commits."""
    left, linked = cents, 0
    for s in all_shares(conn):
        if left <= 0:
            break
        if s["person"].lower() != person.lower() or s["owed"] <= 0:
            continue
        take = min(s["owed"], left)
        conn.execute("INSERT INTO repayments (share_id, tx_id, amount, from_name) VALUES (?, ?, ?, ?)",
                     (s["id"], tx_id, take, s["person"]))
        left -= take
        linked += take
    return linked


def link_to_share(conn, tx_id, share_id, cents, from_name=""):
    """Link up to `cents` of `tx_id` to one share (018). Returns the cents linked (≤ what's owed). Caller commits."""
    s = share(conn, share_id)
    take = min(s["owed"], cents) if s else 0
    if take > 0:
        conn.execute("INSERT INTO repayments (share_id, tx_id, amount, from_name) VALUES (?, ?, ?, ?)",
                     (share_id, tx_id, take, " ".join((from_name or "").split())[:40]))
    return take


def unlink_repayment(conn, tx_id):
    """Remove every link of one repayment transaction. Returns how many links were removed. Caller commits."""
    return conn.execute("DELETE FROM repayments WHERE tx_id = ?", (tx_id,)).rowcount


def set_forgiven(conn, share_id, on):
    return conn.execute("UPDATE shares SET forgiven = ? WHERE id = ?", (int(bool(on)), share_id)).rowcount


# ---------------------------------------------------------------- feature 017: members

def members(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM members ORDER BY added_at, email")]


def is_member(conn, email):
    return bool(email) and conn.execute("SELECT 1 FROM members WHERE email = ?", (email,)).fetchone() is not None


def add_member(conn, email):
    conn.execute("INSERT INTO members (email) VALUES (?)", (email.strip().lower(),))
    conn.commit()


def remove_member(conn, email):
    n = conn.execute("DELETE FROM members WHERE email = ?", (email,)).rowcount
    conn.commit()
    return n


def member(conn, email):
    row = conn.execute("SELECT * FROM members WHERE email = ?", (email or "",)).fetchone()
    return dict(row) if row else None


def set_member_display_name(conn, email, name):
    conn.execute("UPDATE members SET display_name = ? WHERE email = ?", (name, email))
    conn.commit()


def touch_member(conn, email, name):
    conn.execute("UPDATE members SET last_login_at = datetime('now', 'localtime'), "
                 "name = CASE WHEN ? <> '' THEN ? ELSE name END WHERE email = ?", (name, name, email))
    conn.commit()
