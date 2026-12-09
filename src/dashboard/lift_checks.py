"""Checks behind the habit ranking in lift_features, rerun on live data for the dashboard."""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import polars as pl
from numpy.lib.stride_tricks import sliding_window_view

from dashboard.lift_features import (
    _BY,
    _GAIN,
    FEATURES,
    THIRD,
    _per_lift,
    _row_rho,
    corr_test,
    eligible,
    midrank,
)
from dashboard.lift_models import _resid

ERAS = ("before 2021", "2021–23", "2024 on")
CONTROLS = ("below_peak_pct", "week")
PEAK_SHARE = 0.975
PHASES = (4, 8, 12)
SIMS = 200


def _rho(a: str, b: str) -> pl.Expr:
    return pl.corr(a, b, method="spearman")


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


def with_cycle(weekly: pl.DataFrame) -> pl.DataFrame:
    """Adds where each week sits in the cycle, from past weeks only: how far best_6w sits below
    its 26-week high, and weeks since a top set within 2.5% of the past year's best.
    Run on full history, then filter."""
    best, top = pl.col("best_6w"), pl.col("top_e1rm")
    peak = pl.when(top >= PEAK_SHARE * top.rolling_max(52, min_samples=1)).then(pl.col("week"))
    return weekly.sort("lift", "week").with_columns(
        below_peak_pct=((best / best.rolling_max(26, min_samples=1) - 1) * 100).over("lift"),
        weeks_since_peak=((pl.col("week") - peak.forward_fill()).dt.total_days() // 7).over("lift"),
    )


def _cycle(weekly: pl.DataFrame) -> pl.DataFrame:
    """Partial Spearman rho and p of each habit with gain, phase since the last peak (0-3, 4-7,
    8-11, 12+ weeks) and depth below the 26-week best held fixed."""
    out = []
    for lift, g, ok, y in _per_lift(weekly):
        since, below = (
            g[c].cast(pl.Float64).fill_null(np.nan).to_numpy()
            for c in ("weeks_since_peak", "below_peak_pct")
        )
        phase = np.digitize(np.nan_to_num(since), PHASES)
        base = ok & ~np.isnan(since) & ~np.isnan(below) & ~np.isnan(y)
        for f in FEATURES:
            x = g[f].cast(pl.Float64).fill_null(np.nan).to_numpy()
            rows = base & ~np.isnan(x)
            if not rows.any():
                continue
            dummies = phase[rows][:, None] == np.unique(phase[rows])[1:]
            controls = np.column_stack([dummies, midrank(np.where(rows, below, np.nan))[rows]])
            a, b = np.full(len(x), np.nan), np.full(len(x), np.nan)
            a[rows] = _resid(midrank(np.where(rows, x, np.nan))[rows], controls)
            b[rows] = _resid(midrank(np.where(rows, y, np.nan))[rows], controls)
            rho, _, _, p, *_ = corr_test(a, b, k=controls.shape[1])
            out.append((lift, f, rho, p))
    schema = {"lift": pl.String, "feature": pl.String, "rho_cycle": pl.Float64}
    return pl.DataFrame(out, schema=schema | {"p_cycle": pl.Float64}, orient="row")


def partial_rho(weekly: pl.DataFrame) -> pl.DataFrame:
    """Spearman rho, then the same rho with each control partialled out, and with the cycle."""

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
        .join(_cycle(weekly), on=_BY, how="left")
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
    for lift, g, _, y in _per_lift(weekly):
        n = g.height
        shifted = (np.arange(n) - np.arange(1, n)[:, None]) % n
        trained = g.select(pl.col("days_pw_4w") * 4 >= 2).to_series().fill_null(False).to_numpy()
        has_gain = ~np.isnan(y)
        for f in FEATURES:
            x = g[f].cast(pl.Float64).to_numpy()
            has = trained & ~np.isnan(x)
            seen = has & has_gain
            rho = _row_rho(x[None], y[None], seen[None]).item() if seen.any() else None
            null = _row_rho(
                np.broadcast_to(x, shifted.shape), y[shifted], has & has_gain[shifted]
            ).drop_nulls()
            p = None
            if rho is not None and null.len():
                p = (1 + (null.abs() >= abs(rho)).sum()) / (1 + null.len())
            out.append((lift, f, int(seen.sum()), rho, p))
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
    """Share of trained weeks with a heavy best that also get a gain, by third of each habit.
    Each lift's last 8 weeks are left out: their gain can't be known yet."""
    mature = pl.col("week") <= pl.col("week").max().over("lift") - timedelta(weeks=8)
    return (
        weekly.filter((pl.col("days_pw_4w") * 4 >= 2) & pl.col("best_6w").is_not_null() & mature)
        .unpivot(index=["lift", _GAIN], on=list(FEATURES), variable_name="feature")
        .drop_nulls("value")
        .with_columns(third=THIRD)
        .group_by(*_BY, "third")
        .agg(pl.len().alias("weeks"), pl.col(_GAIN).is_not_null().mean().alias("with_outcome"))
        .sort(*_BY, "third")
        .with_columns(pl.col("third").replace_strict({0: "lo", 1: "mid", 2: "hi"}))
    )
