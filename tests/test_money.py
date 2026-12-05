import pytest

from budgeting.money import AmountError, format_idr, parse_amount, percent_used, to_input


@pytest.mark.parametrize("text,cents", [
    ("150000", 15_000_000),
    ("150,000", 15_000_000),
    ("150.000", 15_000_000),
    ("1.500.000", 150_000_000),
    ("1,500,000", 150_000_000),
    ("150000.5", 15_000_050),
    ("150000.50", 15_000_050),
    ("150000,50", 15_000_050),
    ("150,000.50", 15_000_050),
    ("1.234.567,89", 123_456_789),
    ("Rp 39.000", 3_900_000),
    ("Rp39.000", 3_900_000),
    ("rp. 12.328", 1_232_800),
    ("  25000  ", 2_500_000),
    ("0.01", 1),
    ("999999999999.99", 99_999_999_999_999),
    ("304,700.00", 30_470_000),
])
def test_parse_amount_valid(text, cents):
    assert parse_amount(text) == cents


@pytest.mark.parametrize("text", ["", "   ", None, "abc", "12a", "1.2.3,4.5", "1,23,456", "1.000,5.5", ",", "."])
def test_parse_amount_invalid(text):
    with pytest.raises(AmountError):
        parse_amount(text)


def test_parse_amount_rejects_more_than_two_decimals():
    # Exactly three digits after a single separator means thousands, so use mixed separators.
    with pytest.raises(AmountError, match="2 decimal"):
        parse_amount("1,000.555")


def test_parse_amount_zero_and_negative():
    with pytest.raises(AmountError):
        parse_amount("0")
    with pytest.raises(AmountError):
        parse_amount("-5000")
    assert parse_amount("0", allow_zero=True) == 0
    assert parse_amount("-Rp12.328", allow_negative=True) == -1_232_800
    assert parse_amount("-5,000.25", allow_negative=True) == -500_025


def test_parse_amount_too_large():
    with pytest.raises(AmountError, match="too large"):
        parse_amount("1000000000000")


@pytest.mark.parametrize("cents,text", [
    (0, "Rp 0"),
    (150_000_000, "Rp 1,500,000"),
    (150_000_050, "Rp 1,500,000.50"),
    (5, "Rp 0.05"),
    (-30_000_000, "-Rp 300,000"),
    (99_999_999_999_999, "Rp 999,999,999,999.99"),
])
def test_format_idr(cents, text):
    assert format_idr(cents) == text


def test_format_signed_and_input_roundtrip():
    assert format_idr(100, signed=True) == "+Rp 1"
    for cents in (1, 99, 100, 2_750_050, 15_000_000):
        assert parse_amount(to_input(cents)) == cents


def test_sums_are_exact():
    # 0.1 + 0.2 style float drift must not happen.
    parts = [parse_amount(x) for x in ("0.10", "0.20", "250000.50", "5000000")]
    assert sum(parts) == 525_000_080
    assert format_idr(sum(parts)) == "Rp 5,250,000.80"


@pytest.mark.parametrize("spent,budget,pct", [
    (150_000_000, 200_000_000, 75),
    (0, 100, 0),
    (79_500, 100_000, 80),   # 79.5% displays as 80 (rounded half up)
    (79_499, 100_000, 79),
    (230_000_000, 200_000_000, 115),
])
def test_percent_used(spent, budget, pct):
    assert percent_used(spent, budget) == pct


def test_percent_used_without_budget():
    assert percent_used(100, 0) is None


def test_format_short():
    from budgeting.money import format_short
    assert format_short(0) == "Rp 0"
    assert format_short(parse_amount("750000")) == "Rp 750K"
    assert format_short(parse_amount("1500000")) == "Rp 1.5M"
    assert format_short(parse_amount("2000000000")) == "Rp 2B"
    assert format_short(parse_amount("999")) == "Rp 999"


# ---------------------------------------------------------------- calculator (004)

@pytest.mark.parametrize("text,cents", [
    ("502325-100000", 40_232_500),
    ("(150000+25000)*2", 35_000_000),
    ("100000/3", 3_333_333),            # 33,333.333... rounded half-up to the cent
    ("200000/3", 6_666_667),
    ("1.500.000 - 250.000", 125_000_000),
    ("Rp 50.000 + Rp 25.000,50", 7_500_050),
    ("10000*1.5", 1_500_000),
    ("-(100-300)", 20_000),
    ("+11.000.000,00", 1_100_000_000),  # leading plus sign (Jago)
    ("2*(3+(4-1))*1000", 1_200_000),
])
def test_calculator_expressions(text, cents):
    assert parse_amount(text) == cents


@pytest.mark.parametrize("text,msg", [
    ("1+", "valid calculation"), ("(1", "valid calculation"), ("5/0", "divide by zero"),
    ("2*", "valid calculation"), ("1 x 2", "valid"), ("()", "valid calculation"),
])
def test_calculator_errors(text, msg):
    with pytest.raises(AmountError, match=msg):
        parse_amount(text)


def test_calculator_result_rules():
    with pytest.raises(AmountError, match="greater than zero"):
        parse_amount("100-100")
    with pytest.raises(AmountError, match="greater than zero"):
        parse_amount("100-300")
    assert parse_amount("100-300", allow_negative=True) == -20_000
    assert parse_amount("-Rp12.328", allow_negative=True) == -1_232_800  # still a plain signed number
