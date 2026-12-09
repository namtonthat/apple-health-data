"""Rank which weekly training habits preceded each lift's e1RM gains."""

from __future__ import annotations

import math
from datetime import timedelta

import numpy as np
import polars as pl

FEATURES: dict[str, str] = {
    "days_pw_4w": "Days/wk of the lift",
    "hard_sets_pw_4w": "Hard sets/wk",
    "working_sets_pw_4w": "Working sets/wk",
    "hard_reps_avg_4w": "Reps per hard set",
    "singles_share_4w": "Singles share of hard sets",
    "sessions_pw_4w": "Workout days/wk",
    "sleep_hit_4w": "Share of nights at sleep goal",
    "protein_hit_4w": "Share of days at protein goal",
    "macros_hit_4w": "Share of days on all macros",
}
RECOVERY = ("sleep_hit_4w", "protein_hit_4w", "macros_hit_4w")
MIN_DAYS = 14
MIN_N = 30
TOP = 3
LIFTS = ("squat", "bench", "deadlift")
_THIRDS = ("lo", "mid", "hi")
_GAIN = "gain_next_8w_pct"
_ELIGIBLE = pl.col(_GAIN).is_not_null() & (pl.col("days_pw_4w") * 4 >= 2)
ALPHA = 0.05
_BY = ["lift", "feature"]
THIRD = (pl.col("value").rank("min").over(_BY) - 1) * 3 // pl.len().over(_BY)


def eligible(weekly: pl.DataFrame) -> pl.DataFrame:
    return weekly.filter(_ELIGIBLE)


def _per_lift(weekly: pl.DataFrame):
    """Each lift's calendar weeks in order, with its eligibility mask and gain as arrays."""
    for (lift,), g in sorted(weekly.sort("week").partition_by("lift", as_dict=True).items()):
        yield (
            lift,
            g,
            g.select(_ELIGIBLE.fill_null(False)).to_series().to_numpy(),
            g[_GAIN].to_numpy(),
        )


def _row_rho(x: np.ndarray, y: np.ndarray, m: np.ndarray) -> pl.Series:
    """Spearman rho of x against y within each row, over the cells where m is set."""
    rep = np.broadcast_to(np.arange(m.shape[0])[:, None], m.shape)
    return (
        pl.DataFrame({"rep": rep[m], "x": x[m], "y": y[m]})
        .group_by("rep")
        .agg(pl.corr("x", "y", method="spearman").fill_nan(None).alias("r"))
        .get_column("r")
    )


def midrank(a: np.ndarray) -> np.ndarray:
    """0-based ranks with ties averaged; NaN stays NaN."""
    out = np.full(a.shape, np.nan)
    ok = ~np.isnan(a)
    _, inv, cnt = np.unique(a[ok], return_inverse=True, return_counts=True)
    out[ok] = (np.cumsum(cnt) - cnt + (cnt - 1) / 2)[inv]
    return out


def _acf(a: np.ndarray, lags: int) -> np.ndarray:
    ok = ~np.isnan(a)
    d = np.where(ok, a - a[ok].mean(), 0.0)
    var = (d**2).sum() / ok.sum()
    out = np.zeros(lags)
    for j in range(1, lags + 1):
        both = (ok[:-j] & ok[j:]).sum()
        if both > 2:
            out[j - 1] = (d[:-j] * d[j:]).sum() / both / var
    return out


def corr_test(a: np.ndarray, b: np.ndarray, k: int = 0) -> tuple:
    """(r, n, n_eff, p, lo, hi): Pearson r over weeks with both, tested on the
    Pyper-Peterman effective n so persistent series don't count every week as new."""
    both = ~np.isnan(a) & ~np.isnan(b)
    n = int(both.sum())
    if n < 3 or a[both].std() == 0 or b[both].std() == 0:
        return None, n, None, None, None, None
    r = float(np.clip(np.corrcoef(a[both], b[both])[0, 1], -1 + 1e-12, 1 - 1e-12))
    lags = min(n // 5, len(a) - 1)
    acf = [_acf(np.where(both, v, np.nan), lags) for v in (a, b)]
    # Bartlett for gappy series: a lag counts only as often as it occurs in the used weeks
    pairs = np.array([(both[:-j] & both[j:]).sum() for j in range(1, lags + 1)]) / n
    n_eff = n / max(1.0, 1 + 2 * float((pairs * acf[0] * acf[1]).sum()))
    if n_eff - 3 - k <= 1:
        return r, n, n_eff, None, None, None
    se, z = 1 / math.sqrt(n_eff - 3 - k), math.atanh(r)
    p = math.erfc(abs(z) / se / math.sqrt(2))
    return r, n, n_eff, p, math.tanh(z - 1.96 * se), math.tanh(z + 1.96 * se)


def _resid(v: np.ndarray, design: np.ndarray) -> np.ndarray:
    e = v - design @ np.linalg.lstsq(design, v, rcond=None)[0]
    # what's left of a full fit is roundoff, not variation to test
    ss = ((v - v.mean()) ** 2).sum()
    return e if ss > 0 and e @ e > 1e-9 * ss else np.zeros_like(e)


def partial_test(x: np.ndarray, y: np.ndarray, rows: np.ndarray, controls: np.ndarray) -> tuple:
    """corr_test of x's and y's ranks over rows with controls (one row per used week) fitted
    out, then x's VIF. Only controls that add to the fit count against the test."""
    design = np.column_stack([np.ones(int(rows.sum())), controls])
    ranks = [midrank(np.where(rows, v, np.nan))[rows] for v in (x, y)]
    res = [np.full(len(rows), np.nan) for _ in ranks]
    for a, r in zip(res, ranks):
        a[rows] = _resid(r, design)
    ex = res[0][rows]
    vif = ranks[0].var() / ex.var() if ex.any() else np.inf
    return *corr_test(*res, k=np.linalg.matrix_rank(design) - 1), float(vif)


def holm(p: np.ndarray) -> np.ndarray:
    order = np.argsort(p)
    m = len(p)
    out = np.empty(m)
    out[order] = np.maximum.accumulate((m - np.arange(m)) * p[order]).clip(max=1)
    return out


def _tests(weekly: pl.DataFrame) -> pl.DataFrame:
    out = []
    for lift, g, ok, y in _per_lift(weekly):
        for f in FEATURES:
            x = g[f].cast(pl.Float64).to_numpy()
            both = ok & ~np.isnan(x)
            r, _, n_eff, p, lo, hi = corr_test(
                midrank(np.where(both, x, np.nan)), midrank(np.where(both, y, np.nan))
            )
            out.append((lift, f, r, n_eff, p, lo, hi))
    schema = {"lift": pl.String, "feature": pl.String}
    schema |= dict.fromkeys(["rho", "n_eff", "p", "rho_lo", "rho_hi"], pl.Float64)
    return pl.DataFrame(out, schema=schema, orient="row")


def rank_features(weekly: pl.DataFrame) -> pl.DataFrame:
    by = _BY
    long = (
        eligible(weekly)
        .unpivot(index=["lift", _GAIN], on=list(FEATURES), variable_name="feature")
        .drop_nulls("value")
        .with_columns(third=THIRD)
    )
    in_third = {t: pl.col("third") == i for i, t in enumerate(_THIRDS)}
    stats = long.group_by(by).agg(
        pl.len().alias("n"),
        pl.col("value").filter(in_third["lo"]).max().alias("lo_ub"),
        pl.col(_GAIN).filter(in_third["lo"]).median().alias("lo_med"),
        pl.col("value").filter(in_third["mid"]).max().alias("mid_ub"),
        pl.col(_GAIN).filter(in_third["mid"]).median().alias("mid_med"),
        pl.col(_GAIN).filter(in_third["hi"]).median().alias("hi_med"),
    )
    stats = stats.with_columns(spread=pl.col("hi_med") - pl.col("lo_med"))
    gated = ["lo_ub", "lo_med", "mid_ub", "mid_med", "hi_med", "spread", "rho", "rho_lo", "rho_hi"]
    gated += ["n_eff", "p"]
    out = (
        _tests(weekly)
        .join(stats, on=by, how="left")
        .with_columns(pl.col("n").fill_null(0))
        .with_columns(pl.when(pl.col("n") >= MIN_N).then(pl.col(c)).alias(c) for c in gated)
        .select(["lift", "feature", "n", *gated])
    )
    tested = out.drop_nulls("p")
    adj = tested.select(by).with_columns(p_holm=pl.Series(holm(tested["p"].to_numpy())))
    link = pl.when(pl.col("p_holm") < ALPHA).then(pl.lit("proven"))
    link = link.when(pl.col("p") < ALPHA).then(pl.lit("lead"))
    return (
        out.join(adj, on=by, how="left")
        .with_columns(link=link)
        .sort(
            ["lift", pl.col("rho").abs(), "feature"],
            descending=[False, True, False],
            nulls_last=True,
        )
    )


def recovery_shares(daily: pl.DataFrame, goals: dict) -> pl.DataFrame:
    """Per week, the share of the 4 weeks to it that hit each sleep and diet goal.

    Macros count as hit when all three are green on the Nutrition page: protein and carbs
    no more than 10% under goal, fat within 10% either way. A share needs 14 nights or
    logged days (over 500 kcal) in the window.
    """
    if daily.is_empty():
        return pl.DataFrame(schema={"week": pl.Date} | dict.fromkeys(RECOVERY, pl.Float64))
    logged = pl.col("protein_g").is_not_null() & (pl.col("logged_calories") > 500)
    floor = {c: pl.col(c) >= 0.9 * goals[c] for c in ("protein_g", "carbs_g")}
    fat = (pl.col("fat_g") - goals["fat_g"]).abs() <= 0.1 * goals["fat_g"]
    counts = (
        daily.select(
            week=pl.col("date").dt.truncate("1w"),
            nights=pl.col("sleep_hours") > 0,
            sleep=pl.col("sleep_hours") >= goals["sleep_hours"],
            logged=logged,
            protein=logged & (pl.col("protein_g") >= goals["protein_g"]),
            macros=logged & floor["protein_g"] & floor["carbs_g"] & fat,
        )
        .group_by("week")
        .agg(pl.exclude("week").sum())
        .sort("week")
        .upsample("week", every="1w")
        .with_columns(pl.exclude("week").fill_null(0).rolling_sum(4, min_samples=1))
    )

    def share(hits: str, of: str) -> pl.Expr:
        return pl.when(pl.col(of) >= MIN_DAYS).then(pl.col(hits) / pl.col(of)).cast(pl.Float64)

    return counts.drop_nulls("week").select(
        "week",
        sleep_hit_4w=share("sleep", "nights"),
        protein_hit_4w=share("protein", "logged"),
        macros_hit_4w=share("macros", "logged"),
    )


def where_now(weekly: pl.DataFrame, ranking: pl.DataFrame) -> pl.DataFrame:
    latest = weekly.filter(pl.col("week") == pl.col("week").max().over("lift"))
    values = latest.unpivot(index="lift", on=list(FEATURES), variable_name="feature")
    top = (
        ranking.filter(pl.col("link").is_not_null())
        .sort("lift", "p", "feature")
        .group_by("lift", maintain_order=True)
        .head(TOP)
        .with_row_index("_order")
    )
    v = pl.col("value")
    third = (
        pl.when(v.is_null())
        .then(None)
        .when(v <= pl.col("lo_ub"))
        .then(pl.lit("lo"))
        .when(v <= pl.col("mid_ub"))
        .then(pl.lit("mid"))
        .otherwise(pl.lit("hi"))
    )
    return (
        latest.select("lift", "week", "block")
        .join(top, on="lift", how="left")
        .join(values, on=["lift", "feature"], how="left")
        .with_columns(third=third)
        .with_columns(
            third_med=pl.coalesce(
                pl.when(pl.col("third") == t).then(pl.col(f"{t}_med")) for t in _THIRDS
            ),
            best_med=pl.max_horizontal(f"{t}_med" for t in _THIRDS),
        )
        .sort(["lift", "_order"], nulls_last=True)
        .select(
            "lift",
            "week",
            "block",
            "feature",
            "rho",
            "link",
            "value",
            "third",
            "third_med",
            "best_med",
        )
    )


def now_text(r: dict) -> str:
    label = FEATURES[r["feature"]]
    if r["third"] is None:
        return f"{label} —"
    if r["third_med"] is None:
        return f"{label} {r['value']:.2f} (above all eligible weeks)"
    return (
        f"{label} {r['value']:.2f} ({r['third']} third, median {r['third_med']:+.1f}%)"
        f" · best third {r['best_med']:+.1f}%"
    )


def typical_weeks(weekly: pl.DataFrame, lift: str, feature: str) -> pl.DataFrame:
    """Per third of `feature`, the 2 weeks nearest that third's median gain, windows not shared."""
    gain = pl.col(_GAIN)
    long = (
        eligible(weekly)
        .filter(pl.col("lift") == lift)
        .select("lift", "week", "best_6w", _GAIN, pl.col(feature).alias("value"))
        .drop_nulls("value")
        .with_columns(feature=pl.lit(feature))
        .with_columns(third=THIRD)
        .sort((gain - gain.median().over("third")).abs(), "week")
        .with_row_index()
    )
    picked: dict[int, list] = {}
    keep = []
    for i, third, week in long.select("index", "third", "week").iter_rows():
        mine = picked.setdefault(third, [])
        if len(mine) < 2 and all(abs(week - w) >= timedelta(weeks=14) for w in mine):
            mine.append(week)
            keep.append(i)
    return (
        long.filter(pl.col("index").is_in(keep))
        .sort("third", "week")
        .select(
            pl.col("third").replace_strict(dict(enumerate(_THIRDS)), return_dtype=pl.String),
            "week",
            "value",
            "best_6w",
            (pl.col("best_6w") * (1 + gain / 100)).alias("best_after"),
            _GAIN,
        )
    )


def block_report(weekly: pl.DataFrame) -> pl.DataFrame:
    blocks = weekly.filter(pl.col("block").is_not_null()).sort("week")
    if blocks.is_empty():
        return pl.DataFrame()
    weeks = pl.len()
    common = (
        blocks.filter(pl.col("lift") == "squat")
        .group_by("block")
        .agg(
            pl.col("week").min().alias("start"),
            weeks.alias("weeks"),
            (pl.col("sessions").sum() / weeks).alias("sessions_pw"),
            *(pl.col(c).mean() for c in ("sleep_h", "hrv_ms", "kcal", "protein_g")),
            pl.when(weeks >= 4)
            .then(pl.col("weight_kg").tail(2).mean() - pl.col("weight_kg").head(2).mean())
            .alias("bw_change_kg"),
        )
    )
    report = common
    for lift in LIFTS:
        hard = pl.col("hard_sets").sum()
        per_lift = (
            blocks.filter(pl.col("lift") == lift)
            .group_by("block")
            .agg(
                pl.col("top_e1rm").max().alias(f"{lift}_best"),
                (pl.col("days").sum() / weeks).alias(f"{lift}_days_pw"),
                (hard / weeks).alias(f"{lift}_hard_pw"),
                pl.when(hard > 0).then(pl.col("hard_reps").sum() / hard).alias(f"{lift}_reps_hard"),
            )
        )
        report = report.join(per_lift, on="block", how="left")
    report = report.sort("start").with_columns(
        ((pl.col(f"{lift}_best") / pl.col(f"{lift}_best").shift(1) - 1) * 100).alias(
            f"{lift}_change_pct"
        )
        for lift in LIFTS
    )
    return report.sort("start", descending=True)
