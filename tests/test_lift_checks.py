from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import polars as pl
import pytest

from dashboard import lift_checks as lc
from tests.test_lift_features import _weekly, _wk
from tests.test_lift_models import BURN, _frame, _gain, _habit, _p

_BY = ["lift", "feature"]


def _rank(a: np.ndarray) -> np.ndarray:
    return pl.Series(a).rank("average").to_numpy()


def test_by_era_splits_history():
    starts = {date(2020, 6, 1): 1, date(2022, 6, 6): -1, date(2025, 6, 2): 1}
    rows = [
        {
            "lift": "bench",
            "week": start + timedelta(weeks=i),
            "days_pw_4w": 1.0,
            "hard_sets_pw_4w": float(i),
            "gain_next_8w_pct": sign * float(i),
        }
        for start, sign in starts.items()
        for i in range(5)
    ]

    eras = lc.by_era(_weekly(rows)).filter(pl.col("feature") == "hard_sets_pw_4w")

    assert eras["era"].cast(pl.String).to_list() == ["before 2021", "2021–23", "2024 on"]
    assert eras["n"].to_list() == [5, 5, 5]
    assert eras["rho"].to_list() == [pytest.approx(1.0), pytest.approx(-1.0), pytest.approx(1.0)]


def test_with_cycle_tracks_26_week_best():
    rows = [
        {"lift": "squat", "week": _wk(i), "best_6w": best}
        for i, best in enumerate([100.0, 110.0, 99.0])
    ]
    rows.append({"lift": "bench", "week": _wk(0), "best_6w": 50.0})

    out = lc.with_cycle(_weekly(rows[::-1]))

    squat = out.filter(pl.col("lift") == "squat").sort("week")["below_peak_pct"].to_list()
    assert squat == [0.0, 0.0, pytest.approx(-10.0)]
    assert out.filter(pl.col("lift") == "bench")["below_peak_pct"].to_list() == [0.0]


def test_with_cycle_counts_weeks_since_a_top_set_near_the_years_best():
    tops = {"squat": [100.0, 90.0, 98.0, 80.0, None, 101.0], "bench": [None, 50.0]}
    rows = [
        {"lift": lift, "week": _wk(i), "top_e1rm": top}
        for lift, ts in tops.items()
        for i, top in enumerate(ts)
    ]

    out = lc.with_cycle(_weekly(rows[::-1]))

    since = {
        lift: out.filter(pl.col("lift") == lift).sort("week")["weeks_since_peak"].to_list()
        for lift in tops
    }
    assert since == {"squat": [0, 1, 0, 1, 2, 0], "bench": [None, 0]}


def _cycle_world(rng: np.random.Generator, beta: float) -> tuple[pl.DataFrame, float | None]:
    """16-week cycles peaking at week 0: reps per hard set and gain both follow the phase,
    and gain also follows the reps' own swings by beta. Returns the weeks and the raw p."""
    n = 320
    phase = np.digitize(np.arange(n) % 16, lc.PHASES)
    swing = _habit(rng, n)[BURN:]
    reps = np.array([4.0, 5.0, 6.0, 6.0])[phase] + 0.5 * swing
    gain = np.array([-3.0, -1.0, 2.0, 3.0])[phase] + beta * swing + _gain(rng, np.zeros(n + BURN))
    top = np.where(np.arange(n) % 16 == 0, 100.0, 90.0)
    cols = {"days_pw_4w": 1.0, "hard_reps_avg_4w": reps, "gain_next_8w_pct": gain}
    cols |= {"top_e1rm": top, "best_6w": 100 + rng.normal(size=n)}
    return _frame("squat", cols), _p(reps, gain)


def _p_cycle(weekly: pl.DataFrame) -> float:
    out = lc.partial_rho(lc.with_cycle(weekly))
    return out.filter(pl.col("feature") == "hard_reps_avg_4w")["p_cycle"].item()


def test_cycle_check_flags_a_link_the_cycle_makes():
    rng = np.random.default_rng(5)
    raw, cycle = [], []
    for _ in range(200):
        weekly, p = _cycle_world(rng, beta=0.0)
        raw.append(p < 0.05)
        cycle.append(_p_cycle(weekly) < 0.05)

    assert np.mean(raw) >= 0.9
    assert np.mean(cycle) <= 0.1


def test_cycle_check_keeps_a_habit_that_works_beyond_the_cycle():
    rng = np.random.default_rng(6)

    hits = [_p_cycle(_cycle_world(rng, beta=0.5)[0]) < 0.05 for _ in range(200)]

    assert np.mean(hits) >= 0.8


def _phased(rng: np.random.Generator, x_of_phase: bool) -> tuple[pl.DataFrame, np.ndarray]:
    n = 120
    since = np.arange(n) % 16
    phase = np.digitize(since, lc.PHASES)
    below = -5 * np.abs(rng.normal(size=n))
    x = phase * 1.0 if x_of_phase else phase + below / 5 + rng.normal(size=n)
    y = x + 2 * phase - below + rng.normal(size=n)
    cols = {"days_pw_4w": 1.0, "hard_reps_avg_4w": x, "gain_next_8w_pct": y}
    weekly = _frame("squat", cols).with_columns(
        weeks_since_peak=pl.Series(since), below_peak_pct=pl.Series(below)
    )
    dummies = phase[:, None] == np.arange(1, 4)
    return weekly, np.column_stack([_rank(x), _rank(y), dummies, _rank(below)])


def _cycle_row(weekly: pl.DataFrame) -> dict:
    out = lc.partial_rho(weekly).filter(pl.col("feature") == "hard_reps_avg_4w")
    return out.row(0, named=True)


def test_cycle_check_matches_the_precision_matrix_with_phase_and_depth():
    weekly, cols = _phased(np.random.default_rng(12), x_of_phase=False)
    prec = np.linalg.inv(np.cov(cols, rowvar=False))

    r = _cycle_row(weekly)

    assert r["rho_cycle"] == pytest.approx(-prec[0, 1] / np.sqrt(prec[0, 0] * prec[1, 1]))
    assert r["p_cycle"] is not None


def test_cycle_check_has_nothing_to_test_when_the_phase_fixes_the_habit():
    r = _cycle_row(_phased(np.random.default_rng(13), x_of_phase=True)[0])

    assert (r["rho_cycle"], r["p_cycle"]) == (None, None)


def _confounded():
    rng = np.random.default_rng(3)
    z = rng.normal(size=60)
    x = z + rng.normal(size=60)
    y = x + 2 * z + rng.normal(size=60)
    rows = [
        {
            "lift": "deadlift",
            "week": _wk(i),
            "days_pw_4w": 1.0,
            "hard_reps_avg_4w": x[i],
            "gain_next_8w_pct": y[i],
            "best_6w": 100.0,
        }
        for i in range(60)
    ]
    return x, y, z, _weekly(rows).with_columns(below_peak_pct=pl.Series(z), weeks_since_peak=0)


def test_partial_rho_matches_residual_method():
    x, y, z, weekly = _confounded()

    r = lc.partial_rho(weekly).filter(pl.col("feature") == "hard_reps_avg_4w").row(0, named=True)

    def residual(v, c):
        design = np.c_[np.ones(60), _rank(c)]
        return _rank(v) - design @ np.linalg.lstsq(design, _rank(v), rcond=None)[0]

    def partial(c):
        return np.corrcoef(residual(x, c), residual(y, c))[0, 1]

    assert r["n"] == 60
    assert r["rho"] == pytest.approx(np.corrcoef(_rank(x), _rank(y))[0, 1])
    assert r["rho_below_peak_pct"] == pytest.approx(partial(z))
    assert r["rho_week"] == pytest.approx(partial(np.arange(60.0)))
    assert r["rho_cycle"] == pytest.approx(partial(z))


def test_partial_rho_uses_rows_with_every_control():
    x, y, z, weekly = _confounded()
    weekly = weekly.with_columns(below_peak_pct=pl.Series([None, *z[1:]]))

    r = lc.partial_rho(weekly).filter(pl.col("feature") == "hard_reps_avg_4w").row(0, named=True)

    assert r["n"] == 59
    assert r["rho"] == pytest.approx(np.corrcoef(_rank(x[1:]), _rank(y[1:]))[0, 1])


def test_shift_test_floor_p_for_perfect_rank_match():
    rows = [
        {
            "lift": "squat",
            "week": _wk(i),
            "days_pw_4w": 1.0,
            "hard_reps_avg_4w": float(i),
            "gain_next_8w_pct": float(i),
        }
        for i in range(60)
    ]

    out = lc.shift_test(_weekly(rows))

    r = out.filter(pl.col("feature") == "hard_reps_avg_4w").row(0, named=True)
    assert r["rho"] == pytest.approx(1.0)
    assert r["p"] == pytest.approx(1 / 60)
    assert r["q"] == pytest.approx(1 / 60)
    untested = out.filter(pl.col("feature") == "hard_sets_pw_4w").row(0, named=True)
    assert (untested["p"], untested["q"]) == (None, None)


def test_shift_test_null_keeps_weeks_whose_own_gain_is_missing():
    habit = np.random.default_rng(0).permutation(60).astype(float)
    rows = [
        {
            "lift": "squat",
            "week": _wk(i),
            "days_pw_4w": 1.0,
            "hard_reps_avg_4w": habit[i],
            "gain_next_8w_pct": habit[i] if i % 2 else None,
        }
        for i in range(60)
    ]

    r = (
        lc.shift_test(_weekly(rows))
        .filter(pl.col("feature") == "hard_reps_avg_4w")
        .row(0, named=True)
    )

    assert (r["n"], r["rho"]) == (30, pytest.approx(1.0))
    assert r["p"] == pytest.approx(1 / 60)


def test_shift_test_p_is_calibrated_over_every_alignment():
    pulse = (np.arange(60) < 10).astype(float)
    ps = []
    for lag in range(60):
        rows = [
            {
                "lift": "squat",
                "week": _wk(i),
                "days_pw_4w": 1.0,
                "hard_reps_avg_4w": pulse[i],
                "gain_next_8w_pct": np.roll(pulse, lag)[i],
            }
            for i in range(60)
        ]
        out = lc.shift_test(_weekly(rows)).filter(pl.col("feature") == "hard_reps_avg_4w")
        ps.append(out["p"].item())

    assert np.mean(np.array(ps) < 0.05) <= 0.05


def test_bh_adjusts_and_keeps_order():
    assert lc._bh(np.array([0.01, 0.04, 0.03])).tolist() == pytest.approx([0.03, 0.04, 0.04])


def _noisy(n: int) -> tuple[np.ndarray, pl.DataFrame]:
    e1rm = 100 * np.exp(np.random.default_rng(5).normal(0, 0.05, n))
    best = pl.col("best_6w")
    frame = (
        pl.DataFrame({"week": [_wk(i) for i in range(n)], "top_e1rm": e1rm})
        .with_columns(best_6w=pl.col("top_e1rm").rolling_max(6, min_samples=1))
        .with_columns(
            gain_prev_8w_pct=(best / best.shift(8) - 1) * 100,
            gain_next_8w_pct=(best.shift(-8) / best - 1) * 100,
        )
    )
    return e1rm, _weekly([{"lift": "squat", "days_pw_4w": 1.0} | r for r in frame.to_dicts()])


def test_coupling_noise_null_is_negative():
    e1rm, weekly = _noisy(120)

    r = lc.coupling(weekly).row(0, named=True)

    both = weekly.drop_nulls(["gain_prev_8w_pct", "gain_next_8w_pct"])
    observed = both.select(
        pl.corr("gain_prev_8w_pct", "gain_next_8w_pct", method="spearman")
    ).item()
    assert r["n"] == both.height
    assert r["rho"] == pytest.approx(observed)
    assert r["null_lo"] < r["null_med"] < r["null_hi"]
    assert r["null_med"] < 0
    assert r["noise_sd_pct"] == pytest.approx(np.diff(np.log(e1rm)).std() / np.sqrt(2) * 100)


def test_coupling_simulates_history_before_the_window():
    e1rm, weekly = _noisy(140)
    window = pl.col("week").is_between(_wk(100), _wk(109))

    r = lc.coupling(weekly, window).row(0, named=True)

    kept = weekly.filter(window)
    observed = kept.select(pl.corr("gain_prev_8w_pct", "gain_next_8w_pct", method="spearman"))
    assert r["n"] == 10
    assert r["rho"] == pytest.approx(observed.item())
    assert r["null_lo"] < r["null_med"] < r["null_hi"]
    assert r["noise_sd_pct"] == pytest.approx(
        np.diff(np.log(e1rm[100:110])).std() * 100 / np.sqrt(2)
    )


def test_coupling_short_history_has_no_pairs():
    r = lc.coupling(_noisy(5)[1]).row(0, named=True)

    assert (r["n"], r["rho"], r["null_med"]) == (0, None, None)


def test_outcome_rate_by_third():
    rows = [
        {
            "lift": "squat",
            "week": _wk(i),
            "days_pw_4w": 1.0,
            "best_6w": 100.0,
            "hard_reps_avg_4w": float(i),
            "gain_next_8w_pct": 1.0 if i < 10 else None,
        }
        for i in range(30)
    ]
    rows.append({"lift": "squat", "week": _wk(30), "days_pw_4w": 0.25, "hard_reps_avg_4w": 99.0})
    rows.append({"lift": "squat", "week": _wk(31), "days_pw_4w": 1.0, "hard_reps_avg_4w": 99.0})
    immature = {"lift": "squat", "days_pw_4w": 1.0, "best_6w": 100.0, "hard_reps_avg_4w": 99.0}
    rows += [immature | {"week": _wk(i)} for i in range(32, 40)]

    out = lc.outcome_rate(_weekly(rows)).filter(pl.col("feature") == "hard_reps_avg_4w")

    assert out["third"].to_list() == ["lo", "mid", "hi"]
    assert out["weeks"].to_list() == [10, 10, 10]
    assert out["with_outcome"].to_list() == [1.0, 0.0, 0.0]


@pytest.mark.parametrize(
    "check",
    [
        lc.by_era,
        lambda w: lc.partial_rho(lc.with_cycle(w)),
        lc.shift_test,
        lc.coupling,
        lc.outcome_rate,
    ],
)
def test_checks_handle_empty_frame(check):
    assert check(_weekly([])).height == 0
