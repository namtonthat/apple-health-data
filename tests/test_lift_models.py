"""Simulation proofs: planted habit effects are found, and noise passes at about the 5% rate."""

from __future__ import annotations

import re
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import polars as pl
import pytest
from numpy.lib.stride_tricks import sliding_window_view

from dashboard import lift_features as lf
from dashboard import lift_models as lm
from tests.test_lift_features import _SCHEMA, _wk

BURN = 20
WEEKLY_SQL = Path(__file__).parents[1] / "dbt_project/models/marts/fct_lift_weekly_features.sql"


def _habit(rng: np.random.Generator, n: int = 320) -> np.ndarray:
    """z-scored 4-week mean of an AR(1) phi 0.8 weekly habit, BURN weeks longer than n."""
    h = np.zeros(n + BURN)
    for t in range(1, n + BURN):
        h[t] = 0.8 * h[t - 1] + rng.normal()
    h = np.convolve(h, np.ones(4) / 4)[: n + BURN]
    return (h - h.mean()) / h.std()


def _gain(rng: np.random.Generator, drive: np.ndarray, gap: float = 0.0) -> np.ndarray:
    """Strength steps by 0.3*drive a week; % change of the 6-week best over the next 8 weeks."""
    e1rm = 100 + np.cumsum(0.3 * drive) + rng.normal(size=len(drive))
    best = sliding_window_view(np.r_[np.full(5, -np.inf), e1rm], 6).max(axis=1)
    gain = np.full(len(e1rm), np.nan)
    gain[:-8] = (best[8:] / best[:-8] - 1) * 100
    gain = gain[BURN:]
    gain[rng.random(len(gain)) < gap] = np.nan
    return gain


def _frame(lift: str, cols: dict[str, np.ndarray | float]) -> pl.DataFrame:
    n = len(cols["gain_next_8w_pct"])
    data = {"lift": [lift] * n, "week": [_wk(i) for i in range(n)]}
    data |= {c: np.broadcast_to(np.asarray(v, float), n) for c, v in cols.items()}
    return (
        pl.DataFrame(data)
        .with_columns(pl.selectors.float().fill_nan(None))
        .select(
            pl.lit(None).cast(t).alias(c) if c not in data else pl.col(c)
            for c, t in _SCHEMA.items()
        )
    )


def _p(x: np.ndarray, y: np.ndarray) -> float | None:
    both = ~np.isnan(x) & ~np.isnan(y)
    ranks = [lf.midrank(np.where(both, v, np.nan)) for v in (x, y)]
    return lf.corr_test(*ranks)[3]


def test_null_rate_is_calibrated_with_gaps():
    rng = np.random.default_rng(1)
    zero = np.zeros(320 + BURN)

    ps = [_p(_habit(rng)[BURN:], _gain(rng, zero, gap=0.2)) for _ in range(1000)]

    assert 0.02 <= np.mean(np.array(ps) < 0.05) <= 0.07


def test_holm_tail_is_calibrated_when_few_weeks_are_eligible():
    rng = np.random.default_rng(9)
    zero = np.zeros(320 + BURN)
    ps = []
    for _ in range(20000):
        off = _habit(rng)[BURN:] * 4 < 2  # about 70% of weeks ineligible
        x = np.where(off, np.nan, _habit(rng)[BURN:])
        ps.append(_p(x, _gain(rng, zero, gap=0.2)))

    tail = 0.05 / 27
    assert np.mean([p is not None and p < tail for p in ps]) <= 1.25 * tail


def test_planted_effect_is_found():
    rng = np.random.default_rng(2)
    hits = []
    for _ in range(200):
        h = _habit(rng)
        hits.append(_p(h[BURN:], _gain(rng, h, gap=0.2)) < 0.05)

    assert np.mean(hits) >= 0.6


@pytest.mark.parametrize("days_shift", [3.0, 1.2, 0.0])  # about 100%, 75%, 30% of weeks eligible
def test_ranking_rarely_proves_anything_under_27_correlated_nulls(days_shift):
    rng = np.random.default_rng(3)
    zero = np.zeros(320 + BURN)
    proven = []
    for _ in range(200):
        common = _habit(rng)
        habits = {f: ((common + _habit(rng)) / np.sqrt(2))[BURN:] for f in lf.FEATURES}
        habits["days_pw_4w"] = habits["days_pw_4w"] + days_shift
        weekly = pl.concat(
            _frame(lift, habits | {"gain_next_8w_pct": _gain(rng, zero, gap=0.2)})
            for lift in lf.LIFTS
        )
        ranking = lf.rank_features(weekly)
        proven.append((ranking["link"] == "proven").any())

    assert np.mean(proven) <= 0.08


def _decoy_world(rng: np.random.Generator, beta: float) -> pl.DataFrame:
    planted = _habit(rng)
    decoy = 0.7 * planted + 0.71 * _habit(rng)
    return _frame(
        "squat",
        {
            "days_pw_4w": 1.0,
            "hard_sets_pw_4w": planted[BURN:],
            "working_sets_pw_4w": decoy[BURN:],
            "hard_reps_avg_4w": _habit(rng)[BURN:],
            "gain_next_8w_pct": _gain(rng, beta * planted, gap=0.2),
        },
    )


def _p_of(table: pl.DataFrame, feature: str) -> float:
    p = table.filter(pl.col("feature") == feature)["p"].item()
    return 1.0 if p is None else p


def test_joint_model_drops_a_correlated_decoy():
    rng = np.random.default_rng(4)
    marginal, decoy, planted = [], [], []
    for _ in range(200):
        weekly = _decoy_world(rng, beta=1.0)
        joint = lm.joint_model(weekly)
        marginal.append(_p_of(lf.rank_features(weekly), "working_sets_pw_4w") < 0.05)
        decoy.append(_p_of(joint, "working_sets_pw_4w") < 0.05)
        planted.append(_p_of(joint, "hard_sets_pw_4w") < 0.05)

    assert np.mean(marginal) >= 0.5
    assert np.mean(decoy) <= 0.08
    assert np.mean(planted) >= 0.6


def test_joint_model_null_rate():
    rng = np.random.default_rng(5)
    zero = np.zeros(320 + BURN)
    hits = []
    for _ in range(200):
        habits = {f: _habit(rng)[BURN:] for f in lm.TRAINING if f != "days_pw_4w"}
        weekly = _frame(
            "squat", habits | {"days_pw_4w": 1.0, "gain_next_8w_pct": _gain(rng, zero, gap=0.2)}
        )
        hits += (lm.joint_model(weekly)["p"].drop_nulls() < 0.05).to_list()

    assert len(hits) == 200 * 5
    assert np.mean(hits) <= 0.07


def test_joint_model_flags_a_duplicate_as_tangled():
    rng = np.random.default_rng(6)
    h = _habit(rng)[BURN:]
    weekly = _frame(
        "squat",
        {
            "days_pw_4w": 1.0,
            "hard_sets_pw_4w": h,
            "working_sets_pw_4w": 2 * h + 1,
            "hard_reps_avg_4w": _habit(rng)[BURN:],
            "gain_next_8w_pct": _gain(rng, np.zeros(320 + BURN)),
        },
    )

    joint = lm.joint_model(weekly)

    assert set(joint["feature"]) == {"hard_sets_pw_4w", "working_sets_pw_4w", "hard_reps_avg_4w"}
    dup = joint.filter(pl.col("feature").is_in(["hard_sets_pw_4w", "working_sets_pw_4w"]))
    assert (dup["vif"] > 10).all()
    assert dup["p"].is_null().all()
    assert dup["rho"].is_null().all()
    assert joint.filter(pl.col("feature") == "hard_reps_avg_4w")["p"].is_not_null().all()


def test_joint_model_short_history_is_empty():
    weekly = _frame(
        "squat", {"hard_sets_pw_4w": np.arange(10.0), "gain_next_8w_pct": np.arange(10.0)}
    )

    assert lm.joint_model(weekly).height == 0
    assert lm.joint_model(weekly.clear()).height == 0


def test_comp_matches_weekly_mart():
    rows = re.findall(r"\('([^']+)', '(\w+)', true\)", WEEKLY_SQL.read_text())

    assert lm.COMP == dict(rows)


def _sets(rows: list[tuple]) -> pl.DataFrame:
    schema = {"workout_date": pl.Date, "exercise_name": pl.String, "set_type": pl.String}
    schema |= {"weight_kg": pl.Float64, "reps": pl.Int64}
    return pl.DataFrame(rows, schema=schema, orient="row")


def test_session_ratios_use_prior_six_weeks_best():
    d = date(2024, 1, 1)
    sets = _sets(
        [
            (d, "Squat (Barbell)", "normal", 100.0, 1),
            (d + timedelta(days=7), "Low Bar Squat", "normal", 90.0, 3),
            (d + timedelta(days=7), "Squat (Barbell)", "warmup", 200.0, 1),
            (d + timedelta(days=7), "Front Squat", "normal", 200.0, 1),
            (d + timedelta(days=42), "Squat (Barbell)", "failure", 80.0, 1),
            (d + timedelta(days=43), "Squat (Barbell)", "normal", 80.0, 1),
        ]
    )

    out = lm.session_ratios(sets)

    assert out["top_e1rm"].to_list() == pytest.approx([100.0, 99.0, 80.0, 80.0])
    assert out["best_prev_6w"][0] is None
    assert out["best_prev_6w"].to_list()[1:] == pytest.approx([100.0, 100.0, 99.0])
    assert out["pct_of_best"].to_list()[1:] == pytest.approx([99.0, 80.0, 80 / 99 * 100])


def _readiness_world(rng: np.random.Generator, beta: float) -> tuple[pl.DataFrame, pl.DataFrame]:
    days = 1100
    score = np.zeros(days)
    for t in range(1, days):
        score[t] = 0.7 * score[t - 1] + rng.normal()
    level = {lift: np.cumsum(rng.normal(0, 0.5, days)) for lift in lf.LIFTS}
    names = {
        "squat": "Squat (Barbell)",
        "bench": "Bench Press (Barbell)",
        "deadlift": "Sumo Deadlift",
    }
    d0 = date(2022, 1, 1)
    rows = []
    for t in np.flatnonzero(rng.random(days) < 0.5):
        for lift in lf.LIFTS:
            if rng.random() < 0.6:
                kg = 150 + level[lift][t] + beta * score[t] + rng.normal(0, 2)
                rows.append((d0 + timedelta(days=int(t)), names[lift], "normal", kg, 1))
    parts = np.round(np.clip(12 + 4 * score[:, None] + rng.normal(0, 2, (days, 4)), 0, 25))
    parts[rng.random((days, 4)) < 0.05] = np.nan
    readiness = pl.DataFrame(
        {"date": [d0 + timedelta(days=t) for t in range(days)]}
        | {c: parts[:, i] for i, c in enumerate(lm.SCORES)}
        | {"readiness_score": np.nan_to_num(parts).sum(axis=1)}
    ).with_columns(pl.selectors.float().fill_nan(None))
    return lm.session_ratios(_sets(rows)), readiness


def test_readiness_null_rate():
    rng = np.random.default_rng(7)
    ps = []
    for _ in range(200):
        p = lm.readiness_model(*_readiness_world(rng, beta=0.0))["p"].item()
        ps.append(1.0 if p is None else p)

    assert np.mean(np.array(ps) < 0.05) <= 0.07


def test_readiness_planted_effect_is_found():
    rng = np.random.default_rng(8)
    ps = [lm.readiness_model(*_readiness_world(rng, beta=1.0))["p"].item() for _ in range(100)]

    assert np.mean(np.array(ps) < 0.05) >= 0.8


def test_readiness_needs_every_component_and_one_row_per_date():
    d = date(2024, 3, 1)
    sessions = pl.DataFrame(
        {"date": [d, d, d + timedelta(days=1)], "lift": ["squat", "bench", "squat"]}
        | {"pct_of_best": [90.0, 100.0, 80.0]}
    )
    readiness = pl.DataFrame(
        {"date": [d, d + timedelta(days=1)], "hrv_score": [10.0, None]}
        | {c: [10.0, 10.0] for c in lm.SCORES[1:]}
        | {"readiness_score": [40.0, 30.0]}
    )

    r = lm.readiness_model(sessions, readiness).row(0, named=True)

    assert (r["n_dates"], r["rho"], r["p"]) == (1, None, None)
    assert r["high_med"] == 95.0


def test_partial_test_counts_only_controls_that_add_something():
    rng = np.random.default_rng(14)
    c = rng.normal(size=(60, 1))
    x, y = c[:, 0] + rng.normal(size=60), c[:, 0] + 0.3 * rng.normal(size=60)
    rows = np.ones(60, bool)

    one = lf.partial_test(x, y, rows, c)
    padded = lf.partial_test(x, y, rows, np.column_stack([c, np.ones(60), 2 * c]))

    assert one[3] is not None
    assert padded[3] == pytest.approx(one[3])


def test_readiness_days_two_months_apart_count_as_independent():
    rng = np.random.default_rng(15)
    score = np.zeros(100)
    for t in range(1, 100):
        score[t] = 0.9 * score[t - 1] + rng.normal()
    dates = [date(2015, 1, 1) + timedelta(days=60 * t) for t in range(100)]
    sessions = pl.DataFrame(
        {"date": dates, "lift": "squat", "pct_of_best": 90 + score + rng.normal(size=100)}
    )
    readiness = pl.DataFrame(
        {"date": dates, "readiness_score": 40 + 4 * score} | {c: 10.0 for c in lm.SCORES}
    )

    r = lm.readiness_model(sessions, readiness).row(0, named=True)

    assert r["n_eff"] == pytest.approx(r["n_dates"])


def test_session_ratios_count_deadlift_barbell_as_comp_only_before_2023():
    sets = _sets(
        [
            (date(2022, 12, 31), "Deadlift (Barbell)", "normal", 200.0, 1),
            (date(2023, 1, 2), "Deadlift (Barbell)", "normal", 150.0, 1),
        ]
    )

    assert lm.session_ratios(sets)["top_e1rm"].to_list() == [200.0]
