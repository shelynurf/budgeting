from budgeting import reconcile as R


def row(**kw):
    base = {"date": "2026-06-05", "type": "expense", "amount": 2_600_000, "description": "TRANSAKSI DEBIT - KANTIN", "ref": None}
    base.update(kw)
    return base


def part(**kw):
    base = {"date": "2026-06-05", "type": "expense", "amount": 2_600_000, "category_id": 1,
            "description": "TRANSAKSI DEBIT - KANTIN", "note": ""}
    base.update(kw)
    return base


def test_fingerprint_ignores_whitespace_and_case_but_not_amount():
    assert R.fingerprint(row()) == R.fingerprint(row(description="transaksi  debit -  kantin"))
    assert R.fingerprint(row()) != R.fingerprint(row(amount=2_600_001))
    assert R.fingerprint(row()) != R.fingerprint(row(type="income"))


def test_fingerprint_uses_reference_when_present():
    assert R.fingerprint(row(ref="ABC123")) == "ref:ABC123"
    assert R.fingerprint(row(ref="ABC123", amount=1)) == "ref:ABC123"


def test_identical_rows_get_distinct_occurrences():
    rows = R.assign_occurrences([row(), row(), row(amount=5)])
    assert [r["occurrence"] for r in rows] == [1, 2, 1]
    assert rows[0]["fingerprint"] == rows[1]["fingerprint"]


def test_classify_statuses():
    snap = R.snapshot([part()])
    assert R.classify(None, []) == R.NEW
    assert R.classify(snap, []) == R.DELETED
    assert R.classify(snap, [part()]) == R.UNCHANGED
    assert R.classify(snap, [part(category_id=2)]) == R.OUT_OF_SYNC
    assert R.classify(snap, [part(amount=1)]) == R.OUT_OF_SYNC
    assert R.classify(snap, [part(note="lunch")]) == R.OUT_OF_SYNC
    assert R.classify(snap, [part(amount=1_600_000), part(amount=1_000_000, category_id=2)]) == R.OUT_OF_SYNC


def test_snapshot_is_order_independent_and_ignores_ids():
    a = part(amount=1, category_id=1)
    b = part(amount=2, category_id=2)
    assert R.snapshot([a, b]) == R.snapshot([dict(b, id=9), dict(a, id=3, created_at="x")])
    assert R.snapshot([part(note=None)]) == R.snapshot([part(note="")])


def test_differing_fields():
    snap = R.snapshot([part()])
    assert R.differing_fields(snap, [part(amount=1, category_id=3)]) == ["amount", "category"]
    assert R.differing_fields(snap, [part(note="x")]) == ["note"]
    assert R.differing_fields(snap, [part(), part()]) == ["split"]


def test_actions_per_status():
    assert R.ALLOWED_ACTIONS[R.UNCHANGED] == ("skip",)
    assert R.DEFAULT_ACTION[R.OUT_OF_SYNC] == "keep"  # never lose edits by default
    assert R.DEFAULT_ACTION[R.DELETED] == "skip"


def test_hint_key():
    assert R.hint_key("TRANSAKSI DEBIT - KANTIN BIG 002") == "transaksi debit kantin big"
    assert R.hint_key("Soto Tawang - Home Kitchen, Tingkir") == R.hint_key("soto tawang home kitchen tingkir")
    assert R.hint_key("12345") == ""
