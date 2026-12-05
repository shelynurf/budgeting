"""Re-import detection: fingerprints, snapshots and row status. Pure functions."""

import hashlib
import json
import re

NEW, UNCHANGED, OUT_OF_SYNC, DELETED = "new", "unchanged", "out_of_sync", "deleted"
MATCH = "match"   # 018: a new row that looks like a transaction typed in by hand

ALLOWED_ACTIONS = {
    NEW: ("add", "skip"),
    UNCHANGED: ("skip",),
    OUT_OF_SYNC: ("keep", "overwrite"),
    DELETED: ("skip", "readd"),
    MATCH: ("same", "different"),
}
# MATCH has no default: the owner must say Same or Different before confirming.
DEFAULT_ACTION = {NEW: "add", UNCHANGED: "skip", OUT_OF_SYNC: "keep", DELETED: "skip", MATCH: None}
ADDING = ("add", "overwrite", "readd", "different")


def normalize_description(text):
    return " ".join((text or "").lower().split())


def fingerprint(row):
    """Stable identity of an extracted row (the source is stored alongside it).

    Rows with a statement reference (e.g. a GoPay transaction ID) use it; others
    hash date, type, amount and normalized description.
    """
    if row.get("ref"):
        return "ref:" + row["ref"]
    key = f"{row['date']}|{row['type']}|{row['amount']}|{normalize_description(row['description'])}"
    return hashlib.sha1(key.encode("utf-8")).hexdigest()


def assign_occurrences(rows):
    """Set row['fingerprint'] and row['occurrence'] (1, 2, ... for identical rows in one file)."""
    seen = {}
    for row in rows:
        fp = fingerprint(row)
        seen[fp] = seen.get(fp, 0) + 1
        row["fingerprint"], row["occurrence"] = fp, seen[fp]
    return rows


def snapshot(parts):
    """Canonical JSON of the transactions saved from one statement row."""
    keys = ("date", "type", "amount", "category_id", "description", "note")
    items = [{k: (p.get(k) or "") if k in ("description", "note") else p.get(k) for k in keys}
             for p in parts]
    items.sort(key=lambda p: json.dumps(p, sort_keys=True))
    return json.dumps(items, sort_keys=True)


def classify(stored_snapshot, linked_parts):
    """Status of an extracted row given its stored statement row (None if never seen)."""
    if stored_snapshot is None:
        return NEW
    if not linked_parts:
        return DELETED
    return UNCHANGED if snapshot(linked_parts) == stored_snapshot else OUT_OF_SYNC


def differing_fields(stored_snapshot, parts):
    """Fields changed since the row was saved: compares the stored snapshot with current parts."""
    original = json.loads(stored_snapshot)
    if len(original) != 1 or len(parts) != 1:
        return ["split"]
    before, now = original[0], parts[0]
    names = {"category_id": "category"}
    return [names.get(k, k) for k in ("date", "type", "amount", "category_id", "description", "note")
            if (before.get(k) or "") != (now.get(k) or "")]


def hint_key(description):
    """Key for category suggestions: words of the description without digits or punctuation."""
    words = re.sub(r"[^a-z\s]", " ", (description or "").lower()).split()
    words = [w for w in words if len(w) > 1]
    return " ".join(words[:8])


def match_key(item):
    return (item["date"], item["type"], item["amount"], item["category_id"])


def match_manual(rows, manual):
    """Pair new import rows with transactions typed in by hand (018), one-to-one.

    `rows`: dicts with idx, date, type, amount (cents), category_id, in statement order.
    `manual`: candidate manual transactions (id, date, type, amount, category_id) that are not linked
    to a bank row, not deleted, not split and not shared; the caller filters those.
    Each row takes the oldest unpaired transaction with the same date, type, amount and category.
    Returns {row idx: transaction id}.
    """
    pool = {}
    for t in sorted(manual, key=lambda t: t["id"]):
        pool.setdefault(match_key(t), []).append(t["id"])
    out = {}
    for r in rows:
        ids = pool.get(match_key(r))
        if ids:
            out[r["idx"]] = ids.pop(0)
    return out
