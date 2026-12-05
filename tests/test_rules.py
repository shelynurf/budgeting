import json

from budgeting import rules as R
from budgeting import tree

CATS = tree.ordered([
    {"id": 1, "name": "Food", "parent_id": None, "type": "expense"},
    {"id": 2, "name": "Eating Out", "parent_id": 1, "type": "expense"},
    {"id": 3, "name": "Transport", "parent_id": None, "type": "expense"},
    {"id": 4, "name": "Other", "parent_id": 1, "type": "expense"},
    {"id": 5, "name": "Other", "parent_id": 3, "type": "expense"},
    {"id": 9, "name": "Salary", "parent_id": None, "type": "income"},
])
RULES = R.check(R.default_rules("Food > Eating Out", "Transport"), CATS)


def test_resolve_by_path_or_unique_name():
    assert R.resolve(CATS, "Food > Eating Out")["id"] == 2
    assert R.resolve(CATS, "food › eating out")["id"] == 2
    assert R.resolve(CATS, "Eating Out")["id"] == 2
    assert R.resolve(CATS, "Other") is None             # ambiguous leaf name
    assert R.resolve(CATS, "Transport > Other")["id"] == 5
    assert R.resolve(CATS, "Missing") is None


def test_match_is_case_insensitive_first_wins():
    assert R.match(RULES, "TRANSAKSI DEBIT - KANTIN BIG", "expense")["category_id"] == 2
    assert R.match(RULES, "TRANSAKSI DEBIT - SPBU 44.50", "expense")["category_id"] == 3
    assert R.match(RULES, "TARIKAN ATM 20/06", "expense")["action"] == "ignore"
    assert R.match(RULES, "Indomaret", "expense") is None
    both = R.check([{"keyword": "kantin", "action": "ignore", "type": "any"}] + R.default_rules("Food > Eating Out", "Transport"), CATS)
    assert R.match(both, "kantin", "expense")["action"] == "ignore"


def test_match_respects_direction_and_category_type():
    assert R.match(RULES, "kantin refund", "income") is None   # Eating Out is an expense category
    rules = R.check([{"keyword": "atm", "action": "ignore", "type": "expense"},
                     {"keyword": "transfer", "action": "category", "category": "Salary", "type": "any"}], CATS)
    assert R.match(rules, "TARIKAN ATM", "income") is None
    assert R.match(rules, "BI-FAST TRANSFER", "income")["category_id"] == 9
    assert R.match(rules, "BI-FAST TRANSFER", "expense") is None


def test_keyword_is_literal_not_regex():
    rules = R.check([{"keyword": "44.50", "action": "category", "category": "Transport", "type": "any"}], CATS)
    assert R.match(rules, "SPBU 44.50", "expense")
    assert R.match(rules, "SPBU 44x50", "expense") is None


def test_broken_rules_are_flagged_and_skipped():
    rules = R.check([{"keyword": "x", "action": "category", "category": "Nope", "type": "any"},
                     {"keyword": "y", "action": "category", "category": "Salary", "type": "expense"}], CATS)
    assert "doesn't exist" in rules[0]["broken"]
    assert "income category" in rules[1]["broken"]
    assert R.match(rules, "x y", "expense") is None


def test_validate_normalizes_and_reports():
    rules, problems = R.validate({"rules": [
        {"keyword": "  kantin  ", "category": "Food › Eating Out"},
        {"keyword": "", "action": "ignore"},
        {"keyword": "a", "action": "delete"},
        {"keyword": "b", "action": "category"},
        {"keyword": "c", "action": "ignore", "type": "EXPENSE"},
        "nope",
    ]})
    assert rules == [{"keyword": "kantin", "action": "category", "type": "any", "category": "Food > Eating Out"},
                     {"keyword": "c", "action": "ignore", "type": "expense"}]
    assert len(problems) == 4
    assert R.validate([]) == ([], [])
    assert R.validate("x") == ([], ['The file must contain {"rules": [ ... ]}.'])


def test_load_save_roundtrip_reload_and_bad_json(tmp_path):
    import os, time
    path = tmp_path / "rules.json"
    assert R.load(path) == ([{"origin": None, "rules": []}], None)
    R.save(path, [{"keyword": "kantin", "action": "ignore", "type": "any"}])
    assert R.load(path)[0][0]["rules"][0]["keyword"] == "kantin"
    assert json.loads(path.read_text(encoding="utf-8"))["groups"][0]["rules"][0]["action"] == "ignore"
    path.write_text("not json", encoding="utf-8")
    os.utime(path, (time.time() + 5, time.time() + 5))
    groups, error = R.load(path)
    assert groups[0]["rules"][0]["keyword"] == "kantin" and "not valid JSON" in error


def test_rename_paths_updates_descendants():
    rules = [{"keyword": "a", "action": "category", "category": "Food > Eating Out"},
             {"keyword": "b", "action": "category", "category": "Food"},
             {"keyword": "c", "action": "category", "category": "Foodie"},
             {"keyword": "d", "action": "ignore"}]
    out = R.rename_paths(rules, "Food", "Meals")
    assert [r.get("category") for r in out] == ["Meals > Eating Out", "Meals", "Foodie", None]
    out = R.rename_paths(rules, "Food › Eating Out", "Dining")
    assert out[0]["category"] == "Dining"



def test_plan_reapply():
    rules = R.check([{"keyword": "atm", "action": "ignore", "type": "any"},
                     {"keyword": "kantin", "action": "category", "category": "Food > Eating Out", "type": "any"}], CATS)
    base = {"type": "expense", "category_id": 99, "split_group": None, "deleted_by": None, "keep_override": 0}
    txs = [
        {**base, "id": 1, "description": "TARIKAN ATM"},                       # hide
        {**base, "id": 2, "description": "TARIKAN ATM", "keep_override": 1},   # user restored: leave
        {**base, "id": 3, "description": "KANTIN BIG"},                        # recategorize (fallback 99)
        {**base, "id": 4, "description": "KANTIN BIG", "category_id": 1},      # not in fallback: leave
        {**base, "id": 5, "description": "KANTIN", "split_group": "g"},        # split: leave
        {**base, "id": 6, "description": "old atm", "deleted_by": "rule:atm"}, # still ignored: stays hidden
        {**base, "id": 7, "description": "parking", "deleted_by": "rule:park"},# rule gone: restore
    ]
    plan = R.plan_reapply(rules, txs, {99})
    assert plan == {"recategorize": [(3, 2)], "hide": [(1, "atm")], "restore": [7], "mark_bill": []}



# ---------------------------------------------------------------- rule groups (004)

GROUPS = R.check_groups([
    {"origin": None, "rules": [{"keyword": "transfer", "action": "category", "category": "Transport", "type": "any"},
                               {"keyword": "kantin", "action": "category", "category": "Food > Eating Out", "type": "any"}]},
    {"origin": "GoPay", "rules": [{"keyword": "transfer", "action": "ignore", "type": "any"}]},
    {"origin": "BCA", "rules": [{"keyword": "TRSF E-BANKING", "action": "ignore", "type": "any"}]},
], CATS)


def test_origin_group_first_then_general():
    assert R.match(GROUPS, "Ditransfer ke Rudi", "expense", "GoPay")["action"] == "ignore"
    assert R.match(GROUPS, "Ditransfer ke Rudi", "expense", "Jago 1234")["category_id"] == 3   # General only
    assert R.match(GROUPS, "TRSF E-BANKING DB", "expense", "BCA 1234567890")["action"] == "ignore"
    assert R.match(GROUPS, "TRSF E-BANKING DB", "expense", "GoPay") is None
    assert R.match(GROUPS, "kantin", "expense", "GoPay")["category_id"] == 2                   # falls through to General
    assert R.match(GROUPS, "TRSF E-BANKING DB", "expense") is None                             # no source: General only


def test_origin_matches():
    assert R.origin_matches("BCA", "BCA") and R.origin_matches("bca", "BCA 1234567890")
    assert R.origin_matches("BCA", "BCA Digital")  # documented: first-word match
    assert not R.origin_matches("BCA", "BCAX 1") and not R.origin_matches(None, "BCA")


def test_validate_groups_legacy_and_new():
    groups, problems = R.validate_groups({"rules": [{"keyword": "a", "action": "ignore"}]})
    assert groups == [{"origin": None, "rules": [{"keyword": "a", "action": "ignore", "type": "any"}]}] and not problems
    groups, problems = R.validate_groups({"groups": [
        {"origin": "GoPay", "rules": [{"keyword": "x", "action": "ignore"}]},
        {"origin": None, "rules": [{"keyword": "y", "action": "ignore"}]},
        {"origin": "gopay", "rules": [{"keyword": "z", "action": "ignore"}, {"keyword": ""}]},
    ]})
    assert [g["origin"] for g in groups] == [None, "GoPay"]                  # General first; duplicates merged
    assert [r["keyword"] for r in groups[1]["rules"]] == ["x", "z"]
    assert problems == ["gopay: Rule 2 has no keyword."]
    groups, _ = R.validate_groups({"groups": [{"origin": "BCA", "rules": []}]})
    assert groups[0] == {"origin": None, "rules": []}                        # General always exists


def test_save_writes_groups_and_drops_empty_origin_groups(tmp_path):
    path = tmp_path / "r.json"
    R.save(path, [{"origin": None, "rules": []}, {"origin": "Jago", "rules": []},
                  {"origin": "GoPay", "rules": [{"keyword": "x", "action": "ignore", "type": "any"}]}])
    data = json.loads(path.read_text(encoding="utf-8"))
    assert [g["origin"] for g in data["groups"]] == [None, "GoPay"]
    assert R.load(path)[0][1]["rules"][0]["keyword"] == "x"


def test_rename_and_plan_reapply_with_groups():
    groups = [{"origin": "GoPay", "rules": [{"keyword": "a", "action": "category", "category": "Food > Eating Out"}]}]
    assert R.rename_paths(groups, "Food", "Meals")[0]["rules"][0]["category"] == "Meals > Eating Out"
    base = {"type": "expense", "category_id": 99, "split_group": None, "deleted_by": None, "keep_override": 0}
    txs = [{**base, "id": 1, "description": "Ditransfer ke X", "source": "GoPay"},
           {**base, "id": 2, "description": "Ditransfer ke X", "source": "BCA 1"}]
    plan = R.plan_reapply(GROUPS, txs, {99})
    assert plan["hide"] == [(1, "transfer")] and plan["recategorize"] == [(2, 3)]



# ---------------------------------------------------------------- case & whitespace insensitivity (007)

def test_keyword_match_ignores_case_whitespace_and_nbsp():
    rules = R.check([{"keyword": "tarikan  atm", "action": "ignore", "type": "any"},
                     {"keyword": "\u0130STANBUL", "action": "ignore", "type": "any"}], CATS)
    assert R.match(rules, "TARIKAN ATM 20/06", "expense")
    assert R.match(rules, "Tarikan\u00a0Atm", "expense")              # non-breaking space from a PDF
    assert R.match(rules, "tarikan   ATM", "expense")
    assert R.match(rules, "i\u0307stanbul kebab", "expense")          # Unicode case folding


def test_origin_and_category_paths_ignore_case_and_spaces():
    assert R.origin_matches("gopay", "GoPay") and R.origin_matches("  bca ", "BCA  1234567890")
    assert R.resolve(CATS, "  FOOD   >  eating out ")["id"] == 2
    groups, _ = R.validate_groups({"groups": [{"origin": "GoPay", "rules": [{"keyword": "a", "action": "ignore"}]},
                                              {"origin": "gopay", "rules": [{"keyword": "b", "action": "ignore"}]}]})
    assert [g["origin"] for g in groups] == [None, "GoPay"] and len(groups[1]["rules"]) == 2
    out = R.rename_paths([{"keyword": "x", "action": "category", "category": "food > Eating Out"}], "Food", "Meals")
    assert out[0]["category"] == "Meals > Eating Out"
