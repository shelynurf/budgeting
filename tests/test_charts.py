from budgeting.charts import bar_chart, bar_path, category_points, nice_ticks
from budgeting.money import parse_amount as rp
from budgeting.summary import summarize

FOOD, EAT, TRANSPORT = 1, 2, 3
CATS = [{"id": FOOD, "name": "Food", "parent_id": None}, {"id": EAT, "name": "Eating Out", "parent_id": FOOD},
        {"id": TRANSPORT, "name": "Transport", "parent_id": None}]


def period(txs, budgets):
    return summarize(txs, CATS, budgets)


JUNE = period([("expense", rp("500000.50"), FOOD), ("expense", rp("700000"), EAT),
               ("expense", rp("200000"), TRANSPORT)],
              {FOOD: rp("1000000"), EAT: rp("300000"), TRANSPORT: rp("150000")})


def test_category_points_top_level_with_descendants():
    pts = category_points(JUNE)
    assert [(p["name"], p["budget"], p["actual"], p["over"]) for p in pts] == [
        ("Food", rp("1000000"), rp("1200000.50"), True),        # Eating Out rolled up into Food
        ("Transport", rp("150000"), rp("200000"), True),
    ]


def test_category_points_skip_empty_and_shorten_labels():
    cats = CATS + [{"id": 9, "name": "Entertainment & Hobbies", "parent_id": None},
                   {"id": 10, "name": "Unused", "parent_id": None}]
    s = summarize([("expense", 100, 9)], cats, {TRANSPORT: 500})
    pts = category_points(s)
    assert [p["name"] for p in pts] == ["Entertainment & Hobbies", "Transport"]   # Food & Unused have nothing
    assert pts[0]["label"] == "Entertainm…" and pts[0]["budget"] is None and not pts[0]["over"]


def test_nice_ticks_cover_the_max():
    assert nice_ticks(rp("1200000")) == [0, rp("500000"), rp("1000000"), rp("1500000")]
    assert nice_ticks(0) == [0, 100_000_00]
    ticks = nice_ticks(rp("987654.32"))
    assert ticks[0] == 0 and ticks[-1] >= rp("987654.32") and len(ticks) <= 6


def test_bar_chart_groups_and_gaps():
    points = [{"label": "A", "budget": None, "actual": rp("900000"), "over": False},
              {"label": "B", "budget": rp("1000000"), "actual": rp("1200000"), "over": True},
              {"label": "C", "budget": rp("1150000"), "actual": rp("700000.50"), "over": False}]
    chart = bar_chart(points)
    pts = chart["points"]
    assert len(pts) == 3
    assert pts[0]["budget_bar"] is None                      # no budget: no bar
    assert pts[1]["budget_bar"]["x"] < pts[1]["actual_bar"]["x"]  # budget left, actual right
    assert pts[1]["actual_bar"]["x"] - (pts[1]["budget_bar"]["x"] + pts[1]["budget_bar"]["w"]) == 2  # 2px gap
    # Heights are proportional and every bar sits on the baseline.
    for p in pts:
        b = p["actual_bar"]
        assert round(b["y"] + b["h"], 2) == chart["bottom"]
    assert pts[1]["actual_bar"]["h"] > pts[1]["budget_bar"]["h"] and pts[1]["over"]
    assert [p["cx"] for p in pts] == sorted(p["cx"] for p in pts)
    zero = bar_chart([{"label": "a", "budget": None, "actual": 0, "over": False}])
    assert zero["points"][0]["actual_bar"]["d"] is None
    assert bar_chart([]) is None


def test_bar_path_rounds_top_only():
    d = bar_path(10, 20, 12, 50)
    assert d.startswith("M10 70 V24") and d.endswith("V70 Z") and d.count("Q") == 2
    assert "V22" in bar_path(0, 20, 12, 2)  # radius never exceeds the bar height
