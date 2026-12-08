"""Nightly model run: every Performance Insights table, per history, written to S3 parquet."""

from __future__ import annotations

from collections import defaultdict
from datetime import date

import duckdb
import polars as pl

from dashboard import data
from dashboard.config import GOALS, POWERLIFTING_START
from dashboard.lift_checks import (
    by_era,
    coupling,
    outcome_rate,
    partial_rho,
    shift_test,
    with_below_peak,
)
from dashboard.lift_features import (
    FEATURES,
    LIFTS,
    block_report,
    rank_features,
    recovery_shares,
    typical_weeks,
    where_now,
)
from dashboard.lift_models import joint_model, readiness_model, session_ratios

HISTORIES = {f"Since {POWERLIFTING_START:%b %Y}": POWERLIFTING_START, "All history": date.min}
TABLES = ("weekly", "block_report", "ranking", "where_now", "typical_weeks", "by_era")
TABLES += ("partial_rho", "shift_test", "outcome_rate", "joint_model", "coupling", "readiness")


def _per_history(weekly: pl.DataFrame, sessions: pl.DataFrame, readiness: pl.DataFrame, start):
    since = pl.col("week") >= start
    kept, checked = weekly.filter(since), with_below_peak(weekly).filter(since)
    ranking = rank_features(kept)
    if start != POWERLIFTING_START:  # exploratory history: its links stay leads
        ranking = ranking.with_columns(link=pl.col("link").replace("proven", "lead"))
    typical = [
        typical_weeks(kept, lift, f).with_columns(lift=pl.lit(lift), feature=pl.lit(f))
        for lift in LIFTS
        for f in FEATURES
    ]
    return {
        "ranking": ranking,
        "where_now": where_now(kept, ranking),
        "typical_weeks": pl.concat(typical),
        "by_era": by_era(kept),
        "partial_rho": partial_rho(checked),
        "shift_test": shift_test(checked),
        "outcome_rate": outcome_rate(checked),
        "joint_model": joint_model(kept),
        "coupling": coupling(weekly, since),
        "readiness": readiness_model(sessions.filter(pl.col("date") >= start), readiness),
    }


def build(
    weekly: pl.DataFrame, daily: pl.DataFrame, sets: pl.DataFrame, readiness: pl.DataFrame
) -> dict[str, pl.DataFrame]:
    if weekly.is_empty():
        return {}
    weekly = weekly.join(recovery_shares(daily, GOALS), on="week", how="left")
    sessions = session_ratios(sets)
    out = defaultdict(list)
    for history, start in HISTORIES.items():
        for name, df in _per_history(weekly, sessions, readiness, start).items():
            out[name].append(df.with_columns(history=pl.lit(history)))
    tables = {name: pl.concat(dfs) for name, dfs in out.items()}
    return {"weekly": weekly, "block_report": block_report(weekly)} | tables


def write(tables: dict[str, pl.DataFrame], dest: str, conn: duckdb.DuckDBPyConnection) -> None:
    for name, df in tables.items():
        if not df.width:  # ponytail: an old file stays; no table ever goes from rows to none
            continue
        conn.register("insight", df)
        conn.execute(f"COPY insight TO '{dest}/{name}.parquet' (FORMAT parquet)")
        conn.unregister("insight")


def run() -> None:
    tables = build(
        data.load_lift_weekly_features(),
        data.load_daily_summary(),
        data.load_workout_sets(),
        data.load_training_readiness(),
    )
    if not tables:
        raise RuntimeError("no weekly lift features to model; the old tables stay")
    write(tables, data.get_s3_path("insights"), data.get_connection().cursor())
    print(f"insights: {len(tables)} tables, {sum(df.height for df in tables.values())} rows")
