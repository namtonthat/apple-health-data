"""Checks behind the habit ranking in lift_features, rerun on live data for the dashboard."""

from __future__ import annotations

from datetime import date

import numpy as np
import polars as pl
from numpy.lib.stride_tricks import sliding_window_view

from dashboard.lift_features import (
    _BY,
    _GAIN,
    FEATURES,
    THIRD,
    _per_lift,
    _rho_interval,
    _row_rho,
    eligible,
)

RUNS = (6, 8, 12, 16)
ERAS = ("before 2021", "2021–23", "2024 on")
CONTROLS = ("below_peak_pct", "week")
SIMS = 200


def _rho(a: str, b: str) -> pl.Expr:
    return pl.corr(a, b, method="spearman")


def run_lengths(weekly: pl.DataFrame) -> pl.DataFrame:
    """The rho interval at each mean bootstrap run length; 12 is the ranking's."""
    return pl.concat([_rho_interval(weekly, run).with_columns(run=pl.lit(run)) for run in RUNS])


def by_era(weekly: pl.DataFrame) -> pl.DataFrame:
    week = pl.col("week")
    era = (
        pl.when(week < date(2021, 1, 1))
        .then(pl.lit(ERAS[0]))
        .when(week < date(2024, 1, 1))
        .then(pl.lit(ERAS[1]))
        .otherwise(pl.lit(ERAS[2]))
        .cast(pl.Enum(ERAS))
    )
    return (
        eligible(weekly)
        .unpivot(index=["lift", "week", _GAIN], on=list(FEATURES), variable_name="feature")
        .drop_nulls("value")
        .group_by(*_BY, era.alias("era"))
        .agg(pl.len().alias("n"), _rho("value", _GAIN).fill_nan(None).alias("rho"))
        .sort(*_BY, "era")
    )


def with_below_peak(weekly: pl.DataFrame) -> pl.DataFrame:
    """Adds how far best_6w sits below its 26-week high; run on full history, then filter."""
    best = pl.col("best_6w")
    return weekly.sort("lift", "week").with_columns(
        below_peak_pct=((best / best.rolling_max(26, min_samples=1) - 1) * 100).over("lift")
    )


def partial_rho(weekly: pl.DataFrame) -> pl.DataFrame:
    """Spearman rho, then the same rho with each control partialled out."""

    def given(z: str) -> pl.Expr:
        xy, xz, yz = _rho("value", _GAIN), _rho("value", z), _rho(_GAIN, z)
        return ((xy - xz * yz) / ((1 - xz**2) * (1 - yz**2)).sqrt()).fill_nan(None)

    return (
        eligible(weekly)
        .with_columns(pl.col("week").to_physical())
        .unpivot(index=["lift", _GAIN, *CONTROLS], on=list(FEATURES), variable_name="feature")
        .drop_nulls(["value", *CONTROLS])
        .group_by(_BY)
        .agg(
            pl.len().alias("n"),
            _rho("value", _GAIN).fill_nan(None).alias("rho"),
            *(given(z).alias(f"rho_{z}") for z in CONTROLS),
        )
        .sort(_BY)
    )


def _bh(p: np.ndarray) -> np.ndarray:
    """Benjamini-Hochberg q-values."""
    order = np.argsort(p)
    q = p[order] * len(p) / np.arange(1, len(p) + 1)
    out = np.empty_like(q)
    out[order] = np.minimum(np.minimum.accumulate(q[::-1])[::-1], 1)
    return out


def shift_test(weekly: pl.DataFrame) -> pl.DataFrame:
    """p over every wrapped shift of gain against the habit; skipping small shifts biases p low."""
    out = []
    for lift, g, ok, y in _per_lift(weekly):
        n = g.height
        shifted = (np.arange(n) - np.arange(1, n)[:, None]) % n
        for f in FEATURES:
            x = g[f].cast(pl.Float64).to_numpy()
            has = ok & ~np.isnan(x)
            rho = _row_rho(x[None], y[None], has[None]).item() if has.any() else None
            null = _row_rho(
                np.broadcast_to(x, shifted.shape), y[shifted], has & ok[shifted]
            ).drop_nulls()
            p = None
            if rho is not None and null.len():
                p = (1 + (null.abs() >= abs(rho)).sum()) / (1 + null.len())
            out.append((lift, f, int(has.sum()), rho, p))
    schema = {"lift": pl.String, "feature": pl.String, "n": pl.Int64}
    schema |= {"rho": pl.Float64, "p": pl.Float64}
    res = pl.DataFrame(out, schema=schema, orient="row")
    tested = res.drop_nulls("p")
    q = tested.select(_BY).with_columns(q=pl.Series(_bh(tested["p"].to_numpy())))
    return res.join(q, on=_BY, how="left")


def coupling(weekly: pl.DataFrame, keep: pl.Expr = pl.lit(True)) -> pl.DataFrame:
    """rho(prev gain, next gain) on `keep` weeks against e1RM noise alone; pass full history."""
    out = []
    for lift, g, ok, y in _per_lift(weekly):
        n = g.height
        kept = g.select(keep.fill_null(False)).to_series()
        ok = ok & kept.to_numpy()
        e1rm = g["top_e1rm"]
        sd = np.diff(np.log(e1rm.filter(kept).drop_nulls().to_numpy())).std() / np.sqrt(2)
        rng = np.random.default_rng(1)
        level = np.where(e1rm.is_not_null().to_numpy(), rng.normal(0, sd, (SIMS, n)), np.nan)
        # mirrors the mart: best of 6 weeks, compared 8 weeks back and 8 ahead
        padded = np.hstack([np.full((SIMS, 5), np.nan), level])
        best = np.fmax.reduce(sliding_window_view(padded, 6, axis=1), axis=2)
        step, gap = best[:, 8:] - best[:, :-8], np.full((SIMS, min(n, 8)), np.nan)
        prev, nxt = np.hstack([gap, step]), np.hstack([step, gap])
        null = _row_rho(prev, nxt, ok & ~np.isnan(prev) & ~np.isnan(nxt))
        gp = g["gain_prev_8w_pct"].to_numpy()
        has = ok & ~np.isnan(gp)
        rho = _row_rho(gp[None], y[None], has[None]).item() if has.any() else None
        quantiles = (null.median(), null.quantile(0.05), null.quantile(0.95))
        out.append((lift, int(has.sum()), rho, *quantiles, sd * 100))
    schema = {"lift": pl.String, "n": pl.Int64}
    schema |= dict.fromkeys(("rho", "null_med", "null_lo", "null_hi", "noise_sd_pct"), pl.Float64)
    return pl.DataFrame(out, schema=schema, orient="row")


def outcome_rate(weekly: pl.DataFrame) -> pl.DataFrame:
    """Share of trained weeks with a heavy best that also get a gain, by third of each habit."""
    return (
        weekly.filter((pl.col("days_pw_4w") * 4 >= 2) & pl.col("best_6w").is_not_null())
        .unpivot(index=["lift", _GAIN], on=list(FEATURES), variable_name="feature")
        .drop_nulls("value")
        .with_columns(third=THIRD)
        .group_by(*_BY, "third")
        .agg(pl.len().alias("weeks"), pl.col(_GAIN).is_not_null().mean().alias("with_outcome"))
        .sort(*_BY, "third")
        .with_columns(pl.col("third").replace_strict({0: "lo", 1: "mid", 2: "hi"}))
    )
