from datetime import date

from budgeting import periods as P

APR1, MAY1, JUN1 = date(2026, 4, 1), date(2026, 5, 1), date(2026, 6, 1)
OCT25, NOV24, DEC23 = date(2026, 10, 25), date(2026, 11, 24), date(2026, 12, 23)


def test_ranges_end_day_before_next_start():
    assert P.ranges([(NOV24, None), (OCT25, None)]) == [(OCT25, date(2026, 11, 23)), (NOV24, None)]


def test_ranges_single_open_period_and_empty():
    assert P.ranges([(OCT25, None)]) == [(OCT25, None)]
    assert P.ranges([]) == []


def test_ranges_explicit_end_leaves_gap():
    rng = P.ranges([(APR1, date(2026, 4, 20)), (JUN1, None)])
    assert rng == [(APR1, date(2026, 4, 20)), (JUN1, None)]


def test_index_for_date_with_gap():
    rng = P.ranges([(APR1, date(2026, 4, 20)), (JUN1, None)])
    assert P.index_for_date(rng, date(2026, 4, 20)) == 0
    assert P.index_for_date(rng, date(2026, 4, 21)) is None  # in the gap
    assert P.index_for_date(rng, date(2026, 3, 31)) is None  # before the first
    assert P.index_for_date(rng, date(2027, 1, 1)) == 1


def test_index_for_date_derived_ends():
    rng = P.ranges([(OCT25, None), (NOV24, None), (DEC23, None)])
    assert P.index_for_date(rng, date(2026, 11, 23)) == 0
    assert P.index_for_date(rng, NOV24) == 1


def test_validate_past_and_inserted_periods():
    existing = [(JUN1, None)]
    assert P.validate(existing, APR1) is None          # before the first period
    assert P.validate(existing + [(APR1, None)], MAY1) is None  # between two (April shortens)
    assert "already starts" in P.validate(existing, JUN1)


def test_validate_end_dates():
    assert "before the start" in P.validate([], MAY1, APR1)
    assert P.validate([], MAY1, MAY1) is None  # one-day period
    # End must stay before the next period's start.
    assert "before the next period" in P.validate([(JUN1, None)], MAY1, JUN1)
    assert P.validate([(JUN1, None)], MAY1, date(2026, 5, 31)) is None


def test_validate_overlap_with_fixed_end():
    others = [(APR1, date(2026, 5, 10))]
    assert "overlaps" in P.validate(others, MAY1)
    assert P.validate(others, date(2026, 5, 11)) is None


def test_current_index():
    rng = P.ranges([(OCT25, None), (NOV24, None)])
    assert P.current_index(rng, date(2026, 11, 30)) == 1
    assert P.current_index(rng, date(2026, 11, 1)) == 0
    assert P.current_index(rng, date(2026, 1, 1)) == 0
    assert P.current_index([], date(2026, 1, 1)) is None
    gap = P.ranges([(APR1, date(2026, 4, 20)), (JUN1, date(2026, 6, 30))])
    assert P.current_index(gap, date(2026, 5, 5)) == 0   # in a gap: latest started period
    assert P.current_index(gap, date(2026, 8, 1)) == 1



def test_day_info_inclusive_counts():
    start, end = date(2026, 9, 26), date(2026, 10, 25)
    assert P.day_info(start, end, date(2026, 10, 12)) == {"days": 30, "elapsed": 17, "day": 17, "left": 13}
    assert P.day_info(start, end, start) == {"days": 30, "elapsed": 1, "day": 1, "left": 29}
    assert P.day_info(start, end, end) == {"days": 30, "elapsed": 30, "day": 30, "left": 0}
    assert P.day_info(start, end, date(2026, 11, 1)) == {"days": 30, "elapsed": 30, "day": None, "left": None}
    assert P.day_info(start, end, date(2026, 9, 1)) == {"days": 30, "elapsed": 0, "day": None, "left": None}
    assert P.day_info(start, start, start)["days"] == 1


def test_day_info_open_period():
    start = date(2026, 10, 12)
    assert P.day_info(start, None, date(2026, 10, 12)) == {"days": None, "elapsed": 1, "day": 1, "left": None}
    assert P.day_info(start, None, date(2026, 10, 20))["elapsed"] == 9
    assert P.day_info(date(2026, 2, 1), date(2026, 2, 28), date(2026, 3, 5))["days"] == 28


# ---------------------------------------------------------------- 010: months and pay periods

from budgeting.periods import add_months, date_month, month_index, month_of, nominal_end, period_months, ranges

D = date


def test_add_months_and_month_of():
    assert add_months("2026-11", 3) == "2027-02"
    assert add_months("2027-01", -1) == "2026-12"
    assert add_months("2026-12", 0) == "2026-12"
    assert month_of(D(2026, 11, 22)) == "2026-11"


def test_nominal_end_clamps_day():
    assert nominal_end(D(2026, 9, 26)) == D(2026, 10, 25)
    assert nominal_end(D(2027, 1, 31)) == D(2027, 2, 27)
    assert nominal_end(D(2028, 1, 31)) == D(2028, 2, 28)   # leap year: 29 Feb - 1


def test_open_period_covers_nominal_month_through_today():
    rng = ranges([(D(2026, 9, 26), None)])
    assert period_months(rng, D(2026, 11, 22)) == [["2026-10", "2026-11"]]
    assert "2026-12" not in month_index(rng, D(2026, 11, 22))
    rng = ranges([(D(2026, 11, 26), None)])
    assert period_months(rng, D(2026, 11, 27)) == [["2026-12"]]
    assert period_months(rng, D(2027, 1, 3)) == [["2026-12", "2027-01"]]


def test_closed_period_belongs_to_its_end_month():
    rng = ranges([(D(2026, 9, 26), None), (D(2026, 11, 26), None)])   # first ends 25 Nov implicitly
    assert period_months(rng, D(2026, 11, 30)) == [["2026-11"], ["2026-12"]]
    assert "2026-10" not in month_index(rng, D(2026, 11, 30))
    rng = ranges([(D(2026, 10, 26), D(2026, 11, 25))])
    assert period_months(rng, D(2026, 12, 30)) == [["2026-11"]]


def test_later_period_wins_a_shared_end_month():
    rng = ranges([(D(2026, 11, 1), D(2026, 11, 10)), (D(2026, 11, 11), D(2026, 11, 30))])
    assert period_months(rng, D(2026, 12, 5)) == [[], ["2026-11"]]


def test_date_month():
    today = D(2026, 11, 22)
    rng = ranges([(D(2026, 10, 26), None), (D(2026, 11, 26), D(2026, 12, 25))])
    assert date_month(rng, D(2026, 11, 10), today) == "2026-11"
    assert date_month(rng, D(2026, 11, 28), today) == "2026-12"
    rng = ranges([(D(2026, 9, 26), None)])
    assert date_month(rng, D(2026, 11, 10), today) == "2026-11"
    assert date_month(rng, D(2026, 10, 2), today) == "2026-10"
    assert date_month(rng, D(2026, 9, 28), today) == "2026-10"       # nearest covered month
    assert date_month(rng, D(2026, 8, 1), today) == "2026-08"        # no period
    rng = ranges([(D(2026, 11, 1), D(2026, 11, 10)), (D(2026, 11, 11), D(2026, 11, 30))])
    assert date_month(rng, D(2026, 11, 5), D(2026, 12, 5)) == "2026-11"   # period with no month: calendar
