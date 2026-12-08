"""Models behind the habit ranking: training habits judged together, and day-of readiness."""

from __future__ import annotations

import numpy as np
import polars as pl

from dashboard.lift_features import FEATURES, MIN_N, RECOVERY, _per_lift, corr_test, midrank

TRAINING = tuple(f for f in FEATURES if f not in RECOVERY)
TANGLED_VIF = 10
COMP = {
    "Squat (Barbell)": "squat",
    "Low Bar Squat": "squat",
    "Bench Press (Barbell)": "bench",
    "Paused Bench Press (Barbell)": "bench",
    "Deadlift (Barbell)": "deadlift",
    "Sumo Deadlift": "deadlift",
}
SCORES = ("hrv_score", "rhr_score", "sleep_score", "deep_score")

_JOINT = {"lift": pl.String, "feature": pl.String, "n": pl.Int64}
_JOINT |= dict.fromkeys(["n_eff", "rho", "p", "lo", "hi", "vif"], pl.Float64)


def _resid(v: np.ndarray, controls: np.ndarray) -> np.ndarray:
    design = np.column_stack([np.ones(len(v)), controls])
    return v - design @ np.linalg.lstsq(design, v, rcond=None)[0]


def joint_model(weekly: pl.DataFrame) -> pl.DataFrame:
    """Each training habit's partial Spearman rho with gain, the other training habits held
    fixed, over eligible weeks that have them all. VIF > 10 means too tangled to separate."""
    out = []
    for lift, g, ok, y in _per_lift(weekly):
        x = {f: g[f].cast(pl.Float64).fill_null(np.nan).to_numpy() for f in TRAINING}
        used = [f for f in TRAINING if (~np.isnan(x[f][ok])).any() and np.nanstd(x[f][ok]) > 0]
        rows = ok & ~np.isnan(
            np.column_stack([x[f] for f in used] or [np.full(len(ok), np.nan)])
        ).any(axis=1)
        if rows.sum() < MIN_N:
            continue
        ranks = {f: midrank(np.where(rows, x[f], np.nan))[rows] for f in used}
        gain = midrank(np.where(rows, y, np.nan))[rows]
        for f in used:
            controls = np.column_stack(
                [ranks[c] for c in used if c != f] or [np.empty((rows.sum(), 0))]
            )
            rx, ry = _resid(ranks[f], controls), _resid(gain, controls)
            vif = ranks[f].var() / rx.var() if rx.var() > 1e-9 * ranks[f].var() else np.inf
            a, b = np.full(len(rows), np.nan), np.full(len(rows), np.nan)
            a[rows], b[rows] = rx, ry
            rho, n, n_eff, p, lo, hi = corr_test(a, b, k=controls.shape[1])
            if vif > TANGLED_VIF:
                p = lo = hi = None
            out.append((lift, f, n, n_eff, rho, p, lo, hi, float(vif)))
    return pl.DataFrame(out, schema=_JOINT, orient="row")


def session_ratios(sets: pl.DataFrame) -> pl.DataFrame:
    """Each comp lift's top e1RM per training day as % of its best over the prior 6 weeks."""
    reps, kg = pl.col("reps"), pl.col("weight_kg")
    e1rm = pl.when(reps == 1).then(kg).otherwise(kg * (1 + reps / 30))
    best = pl.col("top_e1rm").rolling_max_by("date", window_size="42d", closed="left")
    return (
        sets.filter(
            pl.col("exercise_name").is_in(list(COMP))
            & pl.col("set_type").is_in(["normal", "failure"])
            & (kg > 0)
            & (reps > 0)
        )
        .group_by(
            pl.col("workout_date").cast(pl.Date).alias("date"),
            pl.col("exercise_name").replace_strict(COMP).alias("lift"),
        )
        .agg(e1rm.max().alias("top_e1rm"))
        .sort("lift", "date")
        .with_columns(best_prev_6w=best.over("lift"))
        .with_columns(pct_of_best=pl.col("top_e1rm") / pl.col("best_prev_6w") * 100)
    )


def readiness_model(sessions: pl.DataFrame, readiness: pl.DataFrame) -> pl.DataFrame:
    """Spearman rho of the day's readiness score with that day's mean % of best, over training
    days whose score has all four parts (a missing part would count as 0)."""
    days = (
        sessions.drop_nulls("pct_of_best")
        .group_by("date")
        .agg(pl.col("pct_of_best").mean())
        .join(
            readiness.drop_nulls(list(SCORES)).select(
                pl.col("date").cast(pl.Date), pl.col("readiness_score").cast(pl.Float64)
            ),
            on="date",
        )
        .sort("date")
    )
    score, pct = days["readiness_score"].to_numpy(), days["pct_of_best"].to_numpy()
    rho, n, n_eff, p, lo, hi = corr_test(midrank(score), midrank(pct))
    high = pl.col("readiness_score") >= pl.col("readiness_score").median()
    meds = days.select(
        low_med=pl.col("pct_of_best").filter(~high).median(),
        high_med=pl.col("pct_of_best").filter(high).median(),
    )
    schema = {"n_dates": pl.Int64} | dict.fromkeys(["n_eff", "rho", "p", "lo", "hi"], pl.Float64)
    stats = pl.DataFrame([(n, n_eff, rho, p, lo, hi)], schema=schema, orient="row")
    return pl.concat([stats, meds.cast(pl.Float64)], how="horizontal")
