"""Rank which weekly training habits preceded each lift's e1RM gains."""

from __future__ import annotations

import polars as pl

FEATURES: dict[str, str] = {
    "days_pw_4w": "Days/wk of the lift",
    "hard_sets_pw_4w": "Hard sets/wk",
    "working_sets_pw_4w": "Working sets/wk",
    "hard_reps_avg_4w": "Reps per hard set",
    "singles_share_4w": "Singles share of hard sets",
    "sessions_pw_4w": "Workout days/wk",
    "gain_prev_8w_pct": "Gain in previous 8 wks (%)",
}
MIN_N = 30
TOP = 3
LIFTS = ("squat", "bench", "deadlift")
_THIRDS = ("lo", "mid", "hi")
_GAIN = "gain_next_8w_pct"


def eligible(weekly: pl.DataFrame) -> pl.DataFrame:
    return weekly.filter(pl.col(_GAIN).is_not_null() & (pl.col("days_pw_4w") * 4 >= 2))


def rank_features(weekly: pl.DataFrame) -> pl.DataFrame:
    by = ["lift", "feature"]
    long = (
        eligible(weekly)
        .unpivot(index=["lift", _GAIN], on=list(FEATURES), variable_name="feature")
        .drop_nulls("value")
        .with_columns(n=pl.len().over(by))
        .with_columns(third=(pl.col("value").rank("min").over(by) - 1) * 3 // pl.col("n"))
    )
    in_third = {t: pl.col("third") == i for i, t in enumerate(_THIRDS)}
    stats = long.group_by(by).agg(
        pl.len().alias("n"),
        pl.col("value").filter(in_third["lo"]).max().alias("lo_ub"),
        pl.col(_GAIN).filter(in_third["lo"]).median().alias("lo_med"),
        pl.col("value").filter(in_third["mid"]).max().alias("mid_ub"),
        pl.col(_GAIN).filter(in_third["mid"]).median().alias("mid_med"),
        pl.col(_GAIN).filter(in_third["hi"]).median().alias("hi_med"),
        pl.corr("value", _GAIN, method="spearman").fill_nan(None).alias("rho"),
    )
    stats = stats.with_columns(spread=pl.col("hi_med") - pl.col("lo_med"))
    gated = ["lo_ub", "lo_med", "mid_ub", "mid_med", "hi_med", "spread", "rho"]
    return (
        weekly.select("lift")
        .unique()
        .join(pl.DataFrame({"feature": list(FEATURES)}), how="cross")
        .join(stats, on=by, how="left")
        .with_columns(pl.col("n").fill_null(0))
        .with_columns(pl.when(pl.col("n") >= MIN_N).then(pl.col(c)).alias(c) for c in gated)
        .select(["lift", "feature", "n", *gated])
        .sort(
            ["lift", pl.col("rho").abs(), "feature"],
            descending=[False, True, False],
            nulls_last=True,
        )
    )


def where_now(weekly: pl.DataFrame, ranking: pl.DataFrame) -> pl.DataFrame:
    latest = weekly.filter(pl.col("week") == pl.col("week").max().over("lift"))
    values = latest.unpivot(index="lift", on=list(FEATURES), variable_name="feature")
    top = (
        ranking.filter((pl.col("n") >= MIN_N) & pl.col("rho").is_not_null())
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
        .select("lift", "week", "block", "feature", "value", "third", "third_med", "best_med")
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
    report = report.sort("block").with_columns(
        ((pl.col(f"{lift}_best") / pl.col(f"{lift}_best").shift(1) - 1) * 100).alias(
            f"{lift}_change_pct"
        )
        for lift in LIFTS
    )
    return report.sort("block", descending=True)
