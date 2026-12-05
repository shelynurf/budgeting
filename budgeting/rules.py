"""Auto-categorization rules for extracted statement rows, stored in a JSON file.

File shape (rule groups):
    {"groups": [
        {"origin": null, "rules": [            # General: applies to every import
            {"keyword": "kantin", "action": "category", "category": "Food > Eating Out", "type": "any"}]},
        {"origin": "GoPay", "rules": [         # only for statements whose source is / starts with "GoPay"
            {"keyword": "Ditransfer ke", "action": "ignore", "type": "any"}]}]}

The older shape {"rules": [...]} is still read, as the General group.
A row is checked against its origin group(s) first, then General; within a group rules run in
order, and the first rule whose keyword occurs in the description (ignoring case) and that fits
the row's direction wins.
"""

import json
import os
import re
from pathlib import Path

ACTIONS = ("category", "ignore", "card_bill")  # card_bill: set category + mark as credit card bill payment
CATEGORY_ACTIONS = ("category", "card_bill")
DIRECTIONS = ("any", "expense", "income")

_cache = {}  # path -> {"mtime": float, "rules": [...], "error": str|None}


def fold(text):
    """Comparison key: case-insensitive (casefold, so "İ"/"ß" behave), whitespace collapsed (incl. non-breaking)."""
    return " ".join(str(text or "").replace("\u00a0", " ").casefold().split())


def split_path(ref):
    return [p.strip() for p in re.split(r"[›>]", ref or "") if p.strip()]


def resolve(cats, ref):
    """Category for a path like "Food > Eating Out" (or a unique leaf name). cats: tree dicts with path."""
    parts = [fold(p) for p in split_path(ref)]
    if not parts:
        return None
    for c in cats:
        if [fold(p) for p in split_path(c["path"])] == parts:
            return c
    if len(parts) == 1:
        named = [c for c in cats if fold(c["name"]) == parts[0]]
        if len(named) == 1:
            return named[0]
    return None


def validate(raw):
    """Normalize rules from parsed JSON. Returns (rules, problems). Bad entries are dropped."""
    if isinstance(raw, dict):
        raw = raw.get("rules")
    if not isinstance(raw, list):
        return [], ['The file must contain {"rules": [ ... ]}.']
    rules, problems = [], []
    for n, r in enumerate(raw, 1):
        if not isinstance(r, dict):
            problems.append(f"Rule {n} is not an object.")
            continue
        keyword = " ".join(str(r.get("keyword") or "").split())
        action = str(r.get("action") or "category").lower()
        direction = str(r.get("type") or "any").lower()
        category = " > ".join(split_path(str(r.get("category") or "")))
        if not keyword:
            problems.append(f"Rule {n} has no keyword.")
            continue
        if action not in ACTIONS:
            problems.append(f"Rule {n} ('{keyword}'): action must be 'category', 'ignore' or 'card_bill'.")
            continue
        if direction not in DIRECTIONS:
            problems.append(f"Rule {n} ('{keyword}'): type must be 'any', 'expense' or 'income'.")
            continue
        if action in CATEGORY_ACTIONS and not category:
            problems.append(f"Rule {n} ('{keyword}') needs a category.")
            continue
        rules.append({"keyword": keyword, "action": action, "type": direction,
                      **({"category": category} if action in CATEGORY_ACTIONS else {})})
    return rules, problems


def validate_groups(raw):
    """Normalize a parsed rules file into groups. Returns (groups, problems); General comes first."""
    if isinstance(raw, dict) and isinstance(raw.get("groups"), list):
        groups, problems = [], []
        for n, g in enumerate(raw["groups"], 1):
            if not isinstance(g, dict):
                problems.append(f"Group {n} is not an object.")
                continue
            origin = " ".join(str(g.get("origin") or "").split()) or None
            rules, probs = validate(g.get("rules") or [])
            label = origin or "General"
            problems += [f"{label}: {p}" for p in probs]
            existing = next((x for x in groups if fold(x["origin"]) == fold(origin)), None)
            if existing:
                existing["rules"] += rules
            else:
                groups.append({"origin": origin, "rules": rules})
    else:
        rules, problems = validate(raw)
        groups = [{"origin": None, "rules": rules}]
    if not any(g["origin"] is None for g in groups):
        groups.insert(0, {"origin": None, "rules": []})
    groups.sort(key=lambda g: g["origin"] is not None)  # stable: General first, others in file order
    return groups, problems


def load(path):
    """(groups, error). Re-reads the file when it changes; on invalid JSON keeps the last good rules."""
    path = Path(path)
    key = str(path.resolve())
    try:
        mtime = path.stat().st_mtime
    except FileNotFoundError:
        return [{"origin": None, "rules": []}], None
    cached = _cache.get(key)
    if cached and cached["mtime"] == mtime:
        return cached["groups"], cached["error"]
    try:
        groups, problems = validate_groups(json.loads(path.read_text(encoding="utf-8")))
        error = " ".join(problems) or None
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        groups = cached["groups"] if cached else [{"origin": None, "rules": []}]
        error = f"{path.name} is not valid JSON ({exc}). Using the last valid rules until it's fixed."
    _cache[key] = {"mtime": mtime, "groups": groups, "error": error}
    return groups, error


def as_groups(rules_or_groups):
    """Accept a flat rule list (General only) or a list of groups."""
    items = list(rules_or_groups)
    if items and isinstance(items[0], dict) and "rules" in items[0] and "keyword" not in items[0]:
        return items
    return [{"origin": None, "rules": items}]


def save(path, rules_or_groups):
    """Write rule groups atomically (temp file + replace). Empty origin groups are dropped."""
    groups = [g for g in as_groups(rules_or_groups) if g["origin"] is None or g["rules"]]
    data = {"groups": [{"origin": g["origin"], "rules": g["rules"]} for g in groups]}
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    _cache.pop(str(path.resolve()), None)


def all_rules(groups):
    return [r for g in as_groups(groups) for r in g["rules"]]


def origin_matches(origin, source):
    """Group "BCA" applies to source "BCA" and "BCA 1234567890" (ignoring case)."""
    if not origin or not source:
        return False
    o, s_ = fold(origin), fold(source)
    return s_ == o or s_.startswith(o + " ")


def check(rules, cats):
    """Annotate rules with the resolved category (or a 'broken' reason) for display and matching."""
    out = []
    for r in rules:
        item = dict(r)
        if r["action"] in CATEGORY_ACTIONS:
            cat = resolve(cats, r["category"])
            if not cat:
                item["broken"] = f"Category '{r['category']}' doesn't exist."
            elif r["type"] != "any" and cat["type"] != r["type"]:
                item["broken"] = f"'{cat['path']}' is an {cat['type']} category but the rule is for {r['type']}."
            else:
                item["category_id"], item["category_path"], item["category_type"] = cat["id"], cat["path"], cat["type"]
        out.append(item)
    return out


def check_groups(groups, cats):
    return [{"origin": g["origin"], "rules": check(g["rules"], cats)} for g in as_groups(groups)]


def match(checked, description, ttype, source=None):
    """First applicable rule for a description, type and source, or None.

    checked: check()ed flat rules, or check_groups() output (origin groups first, then General).
    """
    groups = as_groups(checked) if checked else []
    ordered = ([r for g in groups if origin_matches(g["origin"], source) for r in g["rules"]]
               + [r for g in groups if g["origin"] is None for r in g["rules"]])
    text = fold(description)
    for r in ordered:
        if r.get("broken") or fold(r["keyword"]) not in text:
            continue
        if r["type"] != "any" and r["type"] != ttype:
            continue
        if r["action"] in CATEGORY_ACTIONS and r["category_type"] != ttype:
            continue
        return r
    return None


def rename_paths(rules, old_path, new_path):
    """Rewrite category paths after a rename/move of `old_path` (and everything under it).

    Works on a flat rule list or on groups (returns the same shape it was given).
    """
    if rules and "rules" in rules[0] and "keyword" not in rules[0]:
        return [{"origin": g["origin"], "rules": rename_paths(g["rules"], old_path, new_path)} for g in rules]
    old, new = [fold(p) for p in split_path(old_path)], split_path(new_path)
    out = []
    for r in rules:
        r = dict(r)
        if r.get("category"):
            parts = split_path(r["category"])
            if [fold(p) for p in parts[:len(old)]] == old:
                r["category"] = " > ".join(new + parts[len(old):])
        out.append(r)
    return out


def default_rules(eating_out_path, transport_path):
    return [
        {"keyword": "kantin", "action": "category", "category": eating_out_path, "type": "any"},
        {"keyword": "spbu", "action": "category", "category": transport_path, "type": "any"},
        {"keyword": "TARIKAN ATM", "action": "ignore", "type": "any"},
    ]


def plan_reapply(checked, transactions, fallback_ids):
    """Decide what "Re-apply rules" does to existing imported transactions.

    transactions: mappings with id, description, type, category_id, split_group, deleted_by, keep_override
    and (optionally) source, which selects the origin rule group.
    Returns {"recategorize": [(id, category_id)], "hide": [(id, keyword)], "restore": [id]}:
      - active rows matching an ignore rule are hidden (soft delete), unless the user restored them;
      - rows hidden by a rule that no longer matches any ignore rule are restored;
      - active, unsplit rows still in a fallback category get the matching category rule.
    Rows deleted by the user are physically gone and never appear here.
    """
    plan = {"recategorize": [], "hide": [], "restore": [], "mark_bill": []}
    for t in transactions:
        m = match(checked, t["description"], t["type"], t.get("source"))
        hidden_by_rule = (t["deleted_by"] or "").startswith("rule:")
        if hidden_by_rule:
            if not (m and m["action"] == "ignore"):
                plan["restore"].append(t["id"])
        elif t["deleted_by"] is None:
            if m and m["action"] == "ignore":
                if not t["keep_override"]:
                    plan["hide"].append((t["id"], m["keyword"]))
                continue
            if m and m["action"] == "card_bill" and not t.get("card_payment") and t["type"] == "expense":
                plan["mark_bill"].append(t["id"])
            if (m and t["category_id"] in fallback_ids and not t["split_group"]
                  and m["category_id"] != t["category_id"]):
                plan["recategorize"].append((t["id"], m["category_id"]))
    return plan
