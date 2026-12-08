from __future__ import annotations

from datetime import date, timedelta

import polars as pl
import pytest

from dashboard import lift_features as lf

_FLOATS = (
    "days working_sets hard_sets hard_reps hard_singles top_e1rm sessions sleep_h hrv_ms"
    " protein_g kcal weight_kg days_pw_4w hard_sets_pw_4w working_sets_pw_4w hard_reps_avg_4w"
    " singles_share_4w sessions_pw_4w sleep_h_4w hrv_ms_4w protein_g_4w kcal_4w bw_change_4w_kg"
    " best_6w gain_prev_8w_pct gain_next_8w_pct sleep_hit_4w protein_hit_4w macros_hit_4w"
).split()
_SCHEMA = {"lift": pl.String, "week": pl.Date, "block": pl.Int32} | dict.fromkeys(
    _FLOATS, pl.Float64
)


def _weekly(rows: list[dict]) -> pl.DataFrame:
    return pl.DataFrame([{c: r.get(c) for c in _SCHEMA} for r in rows], schema=_SCHEMA)


def _wk(i: int) -> date:
    return date(2022, 1, 3) + timedelta(weeks=i)


def _row(ranking: pl.DataFrame, lift: str, feature: str) -> dict:
    return ranking.filter((pl.col("lift") == lift) & (pl.col("feature") == feature)).row(
        0, named=True
    )


def test_rank_features_thirds_and_rho():
    rows = [
        {
            "lift": "squat",
            "week": _wk(i),
            "days_pw_4w": 1.0,
            "hard_reps_avg_4w": float(i + 1),
            "gain_next_8w_pct": float(i + 1),
        }
        for i in range(30)
    ]
    rows.append(
        {
            "lift": "squat",
            "week": _wk(30),
            "days_pw_4w": 0.25,
            "hard_reps_avg_4w": 100.0,
            "gain_next_8w_pct": 999.0,
        }
    )

    r = _row(lf.rank_features(_weekly(rows)), "squat", "hard_reps_avg_4w")

    assert r["n"] == 30
    assert (r["lo_ub"], r["lo_med"]) == (10.0, 5.5)
    assert (r["mid_ub"], r["mid_med"]) == (20.0, 15.5)
    assert r["hi_med"] == 25.5
    assert r["spread"] == 20.0
    assert r["rho"] == pytest.approx(1.0)


def test_rank_features_small_n_is_null():
    rows = [
        {
            "lift": "bench",
            "week": _wk(i),
            "days_pw_4w": 1.0,
            "hard_sets_pw_4w": float(i + 1),
            "gain_next_8w_pct": float(i + 1),
        }
        for i in range(29)
    ]

    r = _row(lf.rank_features(_weekly(rows)), "bench", "hard_sets_pw_4w")

    assert r["n"] == 29
    assert r["lo_med"] is None
    assert r["rho"] is None
    assert (r["rho_lo"], r["rho_hi"]) == (None, None)


def test_rank_features_ties_and_constant():
    rows = [
        {
            "lift": "squat",
            "week": _wk(i),
            "days_pw_4w": 1.0 if i < 15 else 2.0,
            "sessions_pw_4w": 3.0,
            "gain_next_8w_pct": float(i + 1),
        }
        for i in range(30)
    ]
    ranking = lf.rank_features(_weekly(rows))

    days = _row(ranking, "squat", "days_pw_4w")
    assert (days["lo_ub"], days["mid_ub"]) == (1.0, 2.0)
    assert days["hi_med"] is None

    sessions = _row(ranking, "squat", "sessions_pw_4w")
    assert sessions["n"] == 30
    assert sessions["lo_med"] == 15.5
    assert sessions["rho"] is None
    assert (sessions["rho_lo"], sessions["rho_hi"]) == (None, None)


def test_rank_features_empty_frame():
    assert lf.rank_features(_weekly([])).height == 0


def test_rank_features_rho_interval_brackets_rho():
    rows = [
        {
            "lift": "squat",
            "week": _wk(i),
            "days_pw_4w": 1.0,
            "hard_reps_avg_4w": float(i % 9),
            "gain_next_8w_pct": float(i % 9) + i % 2,
        }
        for i in range(80)
    ]
    weekly = _weekly(rows)

    ranking = lf.rank_features(weekly)
    r = _row(ranking, "squat", "hard_reps_avg_4w")

    assert 0 < r["rho_lo"] < r["rho"] < r["rho_hi"] <= 1
    assert ranking.equals(lf.rank_features(weekly))


def test_where_now_uses_ranking_bounds():
    rows = [
        {
            "lift": "squat",
            "week": _wk(i),
            "days_pw_4w": 1.0,
            "hard_reps_avg_4w": float(i + 1),
            "singles_share_4w": float(i + 1),
            "gain_next_8w_pct": float(i + 1),
        }
        for i in range(30)
    ]
    rows.append({"lift": "squat", "week": _wk(30), "days_pw_4w": 1.0, "hard_reps_avg_4w": 12.0})
    rows.append({"lift": "bench", "week": _wk(30)})
    weekly = _weekly(rows)

    now = lf.where_now(weekly, lf.rank_features(weekly))

    squat = now.filter(pl.col("lift") == "squat").to_dicts()
    assert [r["feature"] for r in squat] == ["hard_reps_avg_4w", "singles_share_4w"]
    assert (squat[0]["third"], squat[0]["third_med"], squat[0]["best_med"]) == ("mid", 15.5, 25.5)
    assert (squat[1]["value"], squat[1]["third"]) == (None, None)

    bench = now.filter(pl.col("lift") == "bench").to_dicts()
    assert len(bench) == 1
    assert bench[0]["feature"] is None


def test_where_now_skips_links_that_could_be_noise():
    rows = [
        {
            "lift": "squat",
            "week": _wk(i),
            "days_pw_4w": 1.0,
            "hard_reps_avg_4w": float(i + 1),
            "sleep_hit_4w": (i * 7 % 30) / 30,
            "gain_next_8w_pct": float(i + 1),
        }
        for i in range(30)
    ]
    rows.append({"lift": "squat", "week": _wk(30), "days_pw_4w": 1.0, "hard_reps_avg_4w": 12.0})
    rows.append({"lift": "bench", "week": _wk(30)})
    weekly = _weekly(rows)
    ranking = lf.rank_features(weekly)
    sleep = _row(ranking, "squat", "sleep_hit_4w")
    assert sleep["rho_lo"] < 0 < sleep["rho_hi"]

    now = lf.where_now(weekly, ranking)

    assert now.filter(pl.col("lift") == "squat")["feature"].to_list() == ["hard_reps_avg_4w"]


def test_where_now_value_on_lo_bound_is_lo():
    rows = [
        {
            "lift": "squat",
            "week": _wk(i),
            "days_pw_4w": 1.0,
            "hard_reps_avg_4w": float(i + 1),
            "gain_next_8w_pct": float(i + 1),
        }
        for i in range(30)
    ]
    rows.append({"lift": "squat", "week": _wk(30), "days_pw_4w": 1.0, "hard_reps_avg_4w": 10.0})
    weekly = _weekly(rows)

    now = lf.where_now(weekly, lf.rank_features(weekly))

    assert now.row(0, named=True)["third"] == "lo"


def test_now_text_flags_value_above_all_eligible_weeks():
    rows = [
        {
            "lift": "squat",
            "week": _wk(i),
            "days_pw_4w": 1.0,
            "singles_share_4w": min(i / 10, 1.0),
            "gain_next_8w_pct": float(i),
        }
        for i in range(30)
    ]
    rows.append({"lift": "squat", "week": _wk(30), "days_pw_4w": 1.0, "singles_share_4w": 1.5})
    weekly = _weekly(rows)

    now = lf.where_now(weekly, lf.rank_features(weekly)).row(0, named=True)

    assert (now["third"], now["third_med"]) == ("hi", None)
    assert lf.now_text(now) == "Singles share of hard sets 1.50 (above all eligible weeks)"


def test_block_report_rollup():
    tops = {15: 100.0, 16: 110.0, 17: 121.0}
    weights = {16: [80.0, 80.0, 81.0, 81.0]}
    rows = []
    i = 0
    for block, n_weeks in ((15, 4), (16, 4), (17, 3)):
        for j in range(n_weeks):
            rows.append(
                {
                    "lift": "squat",
                    "week": _wk(i),
                    "block": block,
                    "days": 1.0,
                    "hard_sets": 2.0,
                    "hard_reps": 6.0,
                    "top_e1rm": tops[block],
                    "sessions": 3.0,
                    "weight_kg": weights.get(block, [80.0] * 4)[j],
                }
            )
            i += 1

    report = lf.block_report(_weekly(rows[::-1]))

    assert report["block"].to_list() == [17, 16, 15]
    by_block = {r["block"]: r for r in report.to_dicts()}
    assert by_block[15]["squat_change_pct"] is None
    assert by_block[16]["squat_change_pct"] == pytest.approx(10.0)
    assert by_block[17]["squat_change_pct"] == pytest.approx(10.0)
    assert by_block[16]["squat_hard_pw"] == 2.0
    assert by_block[16]["squat_reps_hard"] == 3.0
    assert by_block[16]["bw_change_kg"] == pytest.approx(1.0)
    assert by_block[17]["bw_change_kg"] is None


def test_block_report_orders_blocks_by_first_week():
    rows = [
        {"lift": "squat", "week": _wk(i), "block": 2 - (i >= 4), "top_e1rm": 100.0 + 10 * (i >= 4)}
        for i in range(8)
    ]

    report = lf.block_report(_weekly(rows))

    assert report["block"].to_list() == [1, 2]
    assert report["squat_change_pct"].to_list() == [pytest.approx(10.0), None]


def test_block_report_empty_without_blocks():
    rows = [{"lift": "squat", "week": _wk(i), "top_e1rm": 100.0} for i in range(4)]

    assert lf.block_report(_weekly(rows)).height == 0


def test_typical_weeks_nearest_median_gain_and_12_weeks_apart():
    rows = [
        {
            "lift": "squat",
            "week": _wk(i),
            "days_pw_4w": 1.0,
            "best_6w": 100.0,
            "hard_reps_avg_4w": float(i),
            "gain_next_8w_pct": float(i % 30),
        }
        for i in range(90)
    ]
    stray = {"hard_reps_avg_4w": 14.0, "gain_next_8w_pct": 14.5, "best_6w": 100.0}
    rows.append({"lift": "squat", "week": _wk(90), "days_pw_4w": 0.25} | stray)
    rows.append({"lift": "bench", "week": _wk(14), "days_pw_4w": 1.0} | stray)

    out = lf.typical_weeks(_weekly(rows), "squat", "hard_reps_avg_4w")

    assert out["third"].to_list() == ["lo", "lo", "mid", "mid", "hi", "hi"]
    assert out["week"].to_list() == [_wk(i) for i in (14, 26, 44, 56, 74, 86)]
    assert out["value"].to_list() == [14.0, 26.0, 44.0, 56.0, 74.0, 86.0]
    assert out["best_after"].to_list() == pytest.approx([114, 126] * 3)


def test_typical_weeks_empty_frame():
    assert lf.typical_weeks(_weekly([]), "squat", "hard_reps_avg_4w").height == 0


_GOALS = {"sleep_hours": 7.0, "protein_g": 165.0, "carbs_g": 275.0, "fat_g": 60.0}


def _daily(days: list[int], **cols) -> pl.DataFrame:
    """Daily summary rows on 2025-03-03 + each offset; cols map name -> fn(offset)."""
    base = {"sleep_hours": 7.5, "protein_g": 170.0, "carbs_g": 280.0, "fat_g": 60.0}
    base |= {"logged_calories": 2300.0}
    return pl.DataFrame(
        {"date": [date(2025, 3, 3) + timedelta(days=d) for d in days]}
        | {c: [cols.get(c, lambda _, v=v: v)(d) for d in days] for c, v in base.items()}
    )


def test_recovery_shares_counts_goal_hits_over_4_weeks():
    daily = _daily(
        list(range(28)),
        sleep_hours=lambda d: 7.5 if d % 2 == 0 else 6.0,
        protein_g=lambda d: 170.0 if d < 7 else 150.0,
        carbs_g=lambda d: 260.0 if d < 14 else 200.0,
        logged_calories=lambda d: 300.0 if d == 27 else 2300.0,
    )
    shares = lf.recovery_shares(daily, _GOALS).sort("week")

    assert shares["week"].to_list() == [date(2025, 3, 3) + timedelta(weeks=i) for i in range(4)]
    week1, week3 = shares.row(1, named=True), shares.row(3, named=True)
    assert shares.row(0, named=True)["sleep_hit_4w"] is None  # 7 nights, below 14
    assert week1["sleep_hit_4w"] == pytest.approx(0.5)
    assert week1["protein_hit_4w"] == pytest.approx(0.5)
    assert week1["macros_hit_4w"] == pytest.approx(1.0)  # protein and carbs within 10% floor
    assert week3["sleep_hit_4w"] == pytest.approx(14 / 28)
    assert week3["protein_hit_4w"] == pytest.approx(7 / 27)  # day 27 under 500 kcal: not logged
    assert week3["macros_hit_4w"] == pytest.approx(14 / 27)


def test_recovery_shares_skip_weeks_with_no_data():
    shares = lf.recovery_shares(_daily([*range(7), *range(28, 35)]), _GOALS)
    assert shares.filter(pl.col("week") == date(2025, 3, 31))["sleep_hit_4w"].to_list() == [None]


def test_recovery_shares_fat_is_two_sided():
    shares = lf.recovery_shares(_daily(list(range(14)), fat_g=lambda d: 75.0), _GOALS)
    assert shares["macros_hit_4w"].to_list()[-1] == 0.0


def test_recovery_shares_empty_daily():
    shares = lf.recovery_shares(pl.DataFrame(), _GOALS)
    assert shares.height == 0
    assert set(shares.columns) == {"week", "sleep_hit_4w", "protein_hit_4w", "macros_hit_4w"}
    assert shares.schema["sleep_hit_4w"] == pl.Float64
