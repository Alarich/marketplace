"""The numbers in the reports, on a fixed day: Wednesday 4 March 2026.

Seven days end on that day, so the window is 26 February to 4 March and the one
before it 19 to 25 February. Its ISO week is W10, from 2 to 8 March.
"""

from __future__ import annotations

import datetime as real

import pytest

from test_aiusage_accounting import load_aiusage

TODAY = real.datetime(2026, 3, 4, 15, 30)
WINDOW = ("2026-02-26", "2026-03-04")


class Book:
    def __init__(self, aiusage, conn, monkeypatch, capsys):
        self.aiusage = aiusage
        self.conn = conn
        self.monkeypatch = monkeypatch
        self.capsys = capsys
        self.now(TODAY)

    def now(self, moment):
        class Clock(real.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(*moment.timetuple()[:6], tzinfo=tz)

        self.monkeypatch.setattr(self.aiusage, "datetime", Clock)

    def add(self, date, cost, model="claude-opus-1", tokens=(1, 0, 0, 0), **fields):
        """A stored row. `tokens` are input, output, cache writes and cache reads."""
        names = ("input_tokens", "output_tokens")
        names += ("cache_create_tokens", "cache_read_tokens")
        key = (fields.get("host", "a"), fields.get("tool", "claude"), "p", model)
        self.aiusage.upsert_daily_row(
            self.conn,
            date,
            *key,
            dict(zip(names, tokens, strict=False)),
            cost,
            "{}",
            "x",
            date,
        )
        if counters := fields.get("counters"):
            self.aiusage.upsert_shape_row(
                self.conn, date, *key, counters, set(counters), "x", date
            )

    def show(self, render, *args, **options):
        """Print a view. Returns its text and the cells of its table rows."""
        render(*args, **options)
        text = self.capsys.readouterr().out
        rows = [
            [cell.strip() for cell in line.strip("|").split("|")]
            for line in text.splitlines()
            if line.startswith("|")
        ]
        return text, rows


@pytest.fixture
def book(tmp_path, monkeypatch, capsys):
    aiusage = load_aiusage()
    conn = aiusage.open_db(tmp_path / "usage.db")
    yield Book(aiusage, conn, monkeypatch, capsys)
    conn.close()


@pytest.fixture
def two_weeks(book):
    book.add("2026-02-18", 999, tokens=(10**9, 10**9, 0, 0))  # before both windows
    book.add("2026-02-19", 10, tokens=(300_000, 100_000, 200_000, 500_000))
    book.add("2026-02-25", 2, tokens=(0, 50_000, 0, 0))
    book.add("2026-02-26", 12, tokens=(1_000_000, 200_000, 500_000, 2_500_000))
    book.add("2026-03-04", 3, tokens=(0, 100_000, 0, 0), host="b")
    book.add("2026-03-05", 500, tokens=(10**9, 10**9, 0, 0))  # after today
    book.add("2026-02-24", 0.5, "grown", (1000, 2000, 0, 0))
    book.add("2026-03-01", 5, "grown", (1000, 2000, 0, 0))
    book.add("2026-02-24", 0.2, "small")
    book.add("2026-03-01", 0.5, "small")
    book.add("2026-02-24", 4, "retired", (0, 800, 0, 0))
    book.add("2026-03-01", 0, "no-price", (5000, 0, 0, 0))
    book.add("2026-03-01", 0.004, "crumbs")
    return book


COMPACT = [
    # 15 against 12 dollars, 300,000 / 15 output per dollar, 15 / 4.3M tokens,
    # 2.5 of 4 million input tokens from the cache against 0.5 of 1 million
    *("$15.00", "+25.0%", "20,000", "+7,500", "$3.49", "62.5%", "+12.5pp"),
]


def test_compact_report_compares_two_windows(two_weeks):
    text, rows = two_weeks.show(two_weeks.aiusage.report_run, two_weeks.conn, 7, False)
    assert (
        "7-day report: 2026-02-26 .. 2026-03-04 (vs 2026-02-19 .. 2026-02-25)" in text
    )
    start = next(i for i, row in enumerate(rows) if "Δ Cache%" in row)
    compact = {row[1]: row[2:] for row in rows[start + 1 : start + 5]}
    assert compact == {
        "claude-opus-1": COMPACT,
        # 5 dollars after 50 cents is no percentage
        "grown": ["$5.00", "new", "400", "-3,600", "$1666.67", "0.0%", "+0.0pp"],
        "small": ["$0.50", "—", "—", "—", "$500000.00", "0.0%", "+0.0pp"],
        "no-price": ["?", "?", "—", "—", "—", "0.0%", "—"],
    }
    assert "retired" not in text and "crumbs" not in "".join(
        map(str, rows[start : start + 6])
    )


def test_verbose_report_shows_totals_and_signed_differences(two_weeks):
    text, rows = two_weeks.show(
        two_weeks.aiusage.report_run, two_weeks.conn, 7, False, verbose=True
    )
    opus = [row[2:] for row in rows if row[1:2] == ["claude-opus-1"]]
    assert opus[:3] == [
        ["1,000,000", "300,000", "500,000", "2,500,000", "$15.00", "20,000"],
        ["300,000", "150,000", "200,000", "500,000", "$12.00", "12,500"],
        ["+700,000", "+150,000", "+300,000", "+2,000,000", "+3.00", "+7,500", "+25.0%"],
    ]
    start = next(i for i, row in enumerate(rows) if "% Cost" in row) + 1
    changes = {row[1]: row[2:] for row in rows[start : start + 6]}
    zero = "+0"
    assert changes["retired"] == [zero, "-800", zero, zero, "-4.00", "-200", "-100.0%"]
    assert changes["grown"][4:] == ["+4.50", "-3,600", "new (was $0.50)"]
    assert changes["small"][4:] == ["+0.30", "+0", "—"]
    assert changes["no-price"] == ["+5,000", zero, zero, zero, "?", "?", "?"]


def test_report_by_host_keeps_hosts_apart(two_weeks):
    _, rows = two_weeks.show(two_weeks.aiusage.report_run, two_weeks.conn, 7, True)
    start = next(i for i, row in enumerate(rows) if "Δ Cache%" in row)
    found = {
        (row[0], row[2]): row[3:5]
        for row in rows[start + 1 : start + 6]
        if row[2] == "claude-opus-1"
    }
    assert found == {
        ("a", "claude-opus-1"): ["$12.00", "+0.0%"],
        ("b", "claude-opus-1"): ["$3.00", "new"],
    }


def test_hosts_with_the_same_model_are_compared(two_weeks):
    two_weeks.add("2026-03-01", 5, "grown", (0, 1000, 0, 0), host="cheap")
    two_weeks.add("2026-03-02", 0.99, "grown", (0, 1000, 0, 0), host="idle")
    _, rows = two_weeks.show(
        two_weeks.aiusage._render_per_host_efficiency, two_weeks.conn, *WINDOW
    )
    # The dearest model first, then the dearest host. "small" ran on one host only.
    assert rows[1:] == [
        ["a", "claude", "claude-opus-1", "$12.00", "$2.86", "62.5%"],
        ["b", "claude", "claude-opus-1", "$3.00", "$30.00", "0.0%"],
        ["a", "claude", "grown", "$5.00", "$1666.67", "0.0%"],
        ["cheap", "claude", "grown", "$5.00", "$5000.00", "0.0%"],
    ]


def test_an_unpriced_part_makes_a_sum_a_lower_bound(book):
    book.add("2026-03-03", 6, tokens=(0, 600, 0, 0))
    book.add("2026-03-04", 0, tokens=(0, 900, 0, 0))
    (row,) = book.aiusage.query_totals(book.conn, *WINDOW)
    assert (row["output_tokens"], row["cost_usd"]) == (1500, 6)
    assert (row["unpriced"], row["output_per_dollar"]) == (True, 0)
    assert book.aiusage._fmt_cost(row["cost_usd"], row["unpriced"]) == "≥$6.00"
    assert book.aiusage._dollar_per_mtok(row) is None
    (row,) = book.aiusage.query_totals(book.conn, "2026-03-03", "2026-03-03")
    assert (row["unpriced"], row["output_per_dollar"]) == (False, 100)


# --- Daily --------------------------------------------------------------------


def daily(book, start, end):
    dates = [real.datetime.strptime(day, "%Y-%m-%d") for day in (start, end)]
    return book.show(book.aiusage._render_daily, book.conn, *dates)


def test_daily_view_compares_with_the_week_before(book):
    for date, cost in {
        "2026-02-01": 5,
        "2026-02-25": 3,
        "2026-02-26": 2,
        "2026-03-03": 9,
        "2026-03-04": 6,
        "2026-03-05": 400,
    }.items():
        book.add(date, cost)
    text, rows = daily(book, "2026-03-03", "2026-03-04")
    # The average of 3 March covers 25 February to 3 March: 14 / 7.
    assert rows[1][:7] == [
        *("2026-03-03", "Tue", "$9.00", "$0.00", "+9.00", "new", "$2.00")
    ]
    assert rows[2][:7] == [
        *("2026-03-04", "Wed", "$6.00", "$3.00", "+3.00", "+100.0%", "$2.43")
    ]
    assert rows[4][:6] == ["Window total", "", "$15.00", "$3.00", "+12.00", "+400.0%"]
    assert rows[5][:4] == ["Avg / day", "", "$7.50", "$1.50"]
    assert "7d-avg trajectory: $2 → $2  (+21.4%, accelerating)" in text
    # 15 dollars in 4 days, then 27 days at the 2 dollars a day of the last week.
    assert (
        "Mar MTD: $15.00 (day 4/31) → pace $69.00 @ trailing 7d avg $2.00/day "
        "(vs Feb $10.00, +590%)"
    ) in text


def test_daily_view_compares_days_under_a_dollar(book):
    book.add("2026-02-25", 0.5)
    book.add("2026-03-04", 0.25)
    _, rows = daily(book, "2026-03-04", "2026-03-04")
    assert rows[1][2:6] == ["$0.25", "$0.50", "-0.25", "-50.0%"]


@pytest.mark.parametrize(
    ("before", "after", "verdict"),
    [
        (100, 97, "(-3.0%, flat)"),
        (100, 96, "(-4.0%, slowing)"),
        (100, 103, "(+3.0%, flat)"),
        (100, 104, "(+4.0%, accelerating)"),
    ],
)
def test_daily_trajectory_names_the_direction(book, before, after, verdict):
    # Each day replaces one of the same week before it, a tenth of the average.
    book.add("2026-02-25", 7 * before)
    book.add("2026-03-04", 7 * after)
    text, _ = daily(book, "2026-03-03", "2026-03-04")
    assert f"${before} → ${after}  {verdict}" in text


def test_daily_view_does_not_calculate_with_unknown_prices(book):
    book.add("2026-02-25", 3)
    book.add("2026-03-03", 9)
    book.add("2026-03-04", 0)
    text, rows = daily(book, "2026-03-03", "2026-03-04")
    assert rows[1][2:7] == ["$9.00", "$0.00", "+9.00", "new", "$1.71"]
    assert rows[2][2:7] == ["?", "$3.00", "?", "?", "≥$1.29"]
    assert rows[4][2:6] == ["≥$9.00", "$3.00", "?", "?"]
    assert rows[5][2:4] == ["≥$4.50", "$1.50"]
    assert "trajectory" not in text
    # The week before today is priced, so the rate is exact and the pace is not.
    assert "pace ≥$55.29 @ trailing 7d avg $1.71/day (vs Feb $3.00)" in text


def test_daily_view_of_days_without_usage(book):
    book.add("2026-01-01", 5)
    text, rows = daily(book, "2026-03-03", "2026-03-04")
    assert rows[1][2:] == ["$0.00", "$0.00", "+0.00", "—", "$0.00", ""]
    assert rows[4][2:6] == ["$0.00", "$0.00", "+0.00", "—"]
    assert "trajectory" not in text
    assert "pace $0.00" in text and "vs" not in text


def test_month_pace_in_january_compares_with_december(book):
    for date, cost in (("2025-12-01", 31), ("2025-12-31", 31), ("2026-01-02", 4)):
        book.add(date, cost)
    book.add("2025-11-30", 999)
    text, _ = book.show(
        book.aiusage._render_month_pace, book.conn, real.datetime(2026, 1, 2)
    )
    # The last week has 31 dollars, and 29 days are left: 4 + 29 * 31 / 7
    assert "Jan MTD: $4.00 (day 2/31) → pace $132.43" in text
    assert "(vs Dec $62.00, +114%)" in text


# --- Weekly -------------------------------------------------------------------


@pytest.fixture
def weekly(book):
    book.add("2026-02-22", 999, tokens=(1, 1, 1, 1))  # the Sunday before W09
    book.add("2026-02-23", 3, tokens=(100_000, 40_000, 50_000, 0))
    book.add("2026-03-01", 1, tokens=(50_000, 60_000, 0, 200_000), host="b")
    book.add("2026-02-24", 6, "claude-opus-2", (0, 30_000, 0, 0))
    book.add("2026-03-02", 2, "claude-opus-2", (100_000, 100_000, 0, 300_000))
    book.add("2026-03-04", 0, "claude-opus-3", (1000, 0, 0, 3000))
    book.add("2026-03-09", 999, "claude-opus-2")  # the Monday after W10
    book.add("2026-03-02", 50, "gpt-5", (1, 1, 1, 1))
    return book


def test_weekly_sums_follow_iso_weeks(weekly):
    rows = weekly.aiusage.query_weekly(weekly.conn, 2, ("claude-opus",))
    found = {
        (row["iso_year"], row["iso_week"], row["span"], row["model"]): (
            *(row[key] for key in weekly.aiusage.ROLLUP_COUNTERS),
            *(row[key] for key in ("cost_usd", "output_per_dollar", "unpriced")),
        )
        for row in rows
    }
    w09, w10 = (2026, 9, "02-23→03-01"), (2026, 10, "03-02→08")
    assert found == {
        (*w09, "claude-opus-1"): (150_000, 100_000, 50_000, 200_000, 4, 25_000, False),
        (*w09, "claude-opus-2"): (0, 30_000, 0, 0, 6, 5000, False),
        (*w10, "claude-opus-2"): (100_000, 100_000, 0, 300_000, 2, 50_000, False),
        (*w10, "claude-opus-3"): (1000, 0, 0, 3000, 0, 0, True),
    }


def test_a_week_under_a_dollar_has_output_per_dollar(book):
    book.add("2026-03-02", 0.5, tokens=(0, 1000, 0, 0))
    (row,) = book.aiusage.query_weekly(book.conn, 1, ("claude-opus",))
    assert row["output_per_dollar"] == 2000


def test_weeks_cross_the_end_of_the_year(book):
    book.now(real.datetime(2026, 1, 1))
    for date, cost in (("2025-12-21", 9), ("2025-12-22", 1), ("2025-12-29", 2)):
        book.add(date, cost)
    book.add("2026-01-04", 3)
    rows = book.aiusage.query_weekly(book.conn, 2, ("claude",))
    assert {(row["iso_year"], row["week_label"]): row["cost_usd"] for row in rows} == {
        (2025, "W52"): 1,
        (2026, "W01"): 5,
    }
    _, table = book.show(book.aiusage.trend_run, book.conn, 3, ("claude",), "cost")
    assert [row[0:3:2] for row in table[1:]] == [
        *(["W51", "$9.00"], ["W52", "$1.00"], ["W01", "$5.00"])
    ]


@pytest.mark.parametrize(
    ("metric", "w09", "w10"),
    [
        ("cost", ["$4.00", "$6.00", "—"], ["—", "$2.00", "?"]),
        ("out_per_dollar", ["25,000", "5,000", "—"], ["—", "50,000", "?"]),
        ("dollar_per_mtok", ["$8.00", "$200.00", "—"], ["—", "$4.00", "?"]),
        ("cache_pct", ["50.0%", "0.0%", "—"], ["—", "75.0%", "75.0%"]),
    ],
)
def test_trend_shows_each_metric_per_model(weekly, metric, w09, w10):
    text, rows = weekly.show(
        *(weekly.aiusage.trend_run, weekly.conn, 3, ("claude-opus",), metric)
    )
    assert rows[0][6:] == ["1", "2", "3"]
    # W08 has the Sunday. Then the sums of all models of a week: 10 dollars for
    # 130,000 output and 530,000 tokens in all, and a week that is not all priced.
    assert rows[1][:3] == ["W08", "02-16→22", "$999.00"]
    assert rows[2] == [
        "W09",
        "02-23→03-01",
        "$10.00",
        "13,000",
        "$18.87",
        "50.0%",
        *w09,
    ]
    assert rows[3] == ["W10", "03-02→08", "≥$2.00", "—", "—", "75.0%", *w10]
    assert "claude-opus-3 (4,000 tok)" in text


def test_trend_includes_a_week_that_has_begun_in_utc(book):
    book.now(real.datetime(2026, 3, 8, 20))  # Sunday here, Monday in UTC
    monday = real.datetime(2026, 3, 9, tzinfo=real.timezone.utc)
    book.monkeypatch.setattr(book.aiusage, "_today_utc", lambda: monday)
    book.add("2026-03-08", 1)
    trend = (book.aiusage.trend_run, book.conn, 1, ("claude",), "cost")
    # Without usage it does not push out a week that was asked for.
    _, rows = book.show(*trend)
    assert [row[0:3:2] for row in rows[1:]] == [["W10", "$1.00"]]
    book.add("2026-03-09", 2)
    _, rows = book.show(*trend)
    assert [row[0:3:2] for row in rows[1:]] == [["W10", "$1.00"], ["W11", "$2.00"]]


def test_trend_without_data_or_weeks(book):
    book.add("2026-02-22", 1)
    text, rows = book.show(book.aiusage.trend_run, book.conn, 1, ("claude",), "cost")
    assert rows == [] and "no data for family prefix 'claude*' in last 1 weeks" in text
    assert book.aiusage.trend_run(book.conn, 1, ("claude",), "cost") == 0
    assert book.aiusage.trend_run(book.conn, 0, ("claude",), "cost") == 2


# --- Ratios -------------------------------------------------------------------


def test_efficiency_uses_only_days_that_measured(book):
    book.add(
        *("2026-03-01", 2, "m", (1000, 2000, 3000, 6000)),
        counters={"assistant_turns": 4, "tool_uses": 10, "tool_errors": 1},
    )
    book.add(
        *("2026-03-02", 1, "m", (0, 1000, 0, 0)),
        counters={"assistant_turns": 1},
        host="b",
    )
    book.add("2026-03-03", 1, "m", (0, 7000, 0, 0))
    book.add("2026-03-03", 9, "plain", (500, 0, 0, 0))
    book.add("2026-02-25", 9, "m", (10**9, 10**9, 0, 0), counters={"tool_uses": 999})
    first, second = book.aiusage.query_shape_efficiency(book.conn, *WINDOW)
    assert second["model"] == "m"
    assert (second["output_tokens"], second["cost_usd"]) == (10_000, 4)
    assert second["output_per_dollar"] == 2500
    assert second["ctx_out"] == 1  # 1000 + 3000 + 6000 for 10,000
    assert second["out_turn"] == 600  # 3000 in 5 turns
    assert second["tools_100k"] == 500  # 10 for 2000
    assert second["tool_error_rate"] == 0.1
    assert second["shape_rows"] == 2
    # Nothing to divide by.
    assert first["model"] == "plain"
    for ratio in ("ctx_out", "out_turn", "tools_100k", "tool_error_rate"):
        assert first[ratio] is None
    hosts = book.aiusage.query_shape_efficiency(book.conn, *WINDOW, by_host=True)
    assert {(row["host"], row["model"]): row["cost_usd"] for row in hosts} == {
        **{("a", "plain"): 9, ("a", "m"): 3, ("b", "m"): 1}
    }


def test_cache_share_and_token_price(book):
    share, price = book.aiusage._cache_pct, book.aiusage._dollar_per_mtok
    row = {
        "input_tokens": 100,
        "cache_create_tokens": 300,
        "cache_read_tokens": 600,
        "output_tokens": 1000,
        "cost_usd": 0.01,
    }
    assert share(row) == 60  # output is no input
    assert price(row) == pytest.approx(5)
    assert share({"output_tokens": 5}) == 0
    assert price({**row, "cost_usd": 0}) is None
    assert price({"cost_usd": 1}) is None


def test_median_is_the_middle_or_the_mean_of_the_middle_two(book):
    median = book.aiusage._median
    assert median([9, 1, 2, 100, 3]) == 3
    assert median([100, 1, 4, 2]) == 3
    assert median([]) is None


def test_driver_needs_a_clear_difference_to_the_median(book):
    driver = book.aiusage._driver_for_row

    def row(**ratios):
        return {"shape_rows": 1, **ratios}

    peers = [row(ctx_out=10, out_turn=100)] * 3
    assert driver(row(ctx_out=11.4), peers) == "mixed"
    assert driver(row(ctx_out=11.5), peers) == "context-heavy"
    assert driver(row(out_turn=200), peers) == "turn-efficient"
    assert driver(row(ctx_out=99, tools_100k=4), [*peers, row(tools_100k=2)]) == (
        "tool-heavy"
    )
    assert driver(row(ctx_out=99), peers[:1]) == "mixed"
    assert driver({"ctx_out": 99}, peers) == "unknown"
