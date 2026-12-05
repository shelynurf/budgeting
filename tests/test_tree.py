from budgeting import tree

CATS = [
    {"id": 1, "name": "Food", "parent_id": None},
    {"id": 2, "name": "Eating Out", "parent_id": 1},
    {"id": 3, "name": "Cooking", "parent_id": 1},
    {"id": 4, "name": "Coffee", "parent_id": 2},
    {"id": 5, "name": "Bills", "parent_id": None},
]


def test_depth_first_order_with_sorted_siblings():
    out = tree.ordered(CATS)
    assert [c["name"] for c in out] == ["Bills", "Food", "Cooking", "Eating Out", "Coffee"]
    coffee = out[-1]
    assert coffee["depth"] == 2 and coffee["ancestors"] == [1, 2]
    assert coffee["path"] == "Food › Eating Out › Coffee"
    assert out[1]["has_children"] and not coffee["has_children"]


def test_paths_and_descendants():
    assert tree.paths(CATS)[3] == "Food › Cooking"
    assert sorted(tree.descendants(CATS, 1)) == [2, 3, 4]
    assert tree.descendants(CATS, 4) == []


def test_can_move_prevents_cycles():
    assert tree.can_move(CATS, 2, 5)          # Eating Out under Bills
    assert tree.can_move(CATS, 2, None)       # to top level
    assert not tree.can_move(CATS, 1, 4)      # Food under its grandchild
    assert not tree.can_move(CATS, 1, 1)


def test_orphans_and_cycles_never_hide_or_loop():
    weird = [{"id": 1, "name": "A", "parent_id": 99}, {"id": 2, "name": "B", "parent_id": 3},
             {"id": 3, "name": "C", "parent_id": 2}]
    out = tree.ordered(weird)
    assert [c["name"] for c in out] == ["A"]  # cycle members are unreachable but nothing loops
