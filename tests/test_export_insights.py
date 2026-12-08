from __future__ import annotations

from datetime import date, timedelta

import duckdb
import numpy as np
import polars as pl
import pytest

from dashboard import export_insights as ei
from dashboard import lift_features as lf
from dashboard import lift_models as lm
from dashboard.config import POWERLIFTING_START
from tests.test_lift_features import _daily, _weekly
from tests.test_lift_models import _frame, _sets

WEEKS = 160
TABLES = {"weekly", "block_report", "ranking", "where_now", "typical_weeks", "by_era"}
TABLES |= {"partial_rho", "shift_test", "outcome_rate", "joint_model", "coupling", "readiness"}


def _world() -> pl.DataFrame:
    """Three lifts of noise habits, half the weeks before POWERLIFTING_START."""
    rng = np.random.default_rng(0)
    frames = []
    for lift in lf.LIFTS:
        cols = {f: rng.normal(size=WEEKS) for f in lm.TRAINING if f != "days_pw_4w"}
        best = 100 + np.cumsum(rng.normal(size=WEEKS))
        cols |= {"days_pw_4w": 1.0, "best_6w": best, "top_e1rm": best + rng.normal(size=WEEKS)}
        cols |= {g: rng.normal(size=WEEKS) for g in ("gain_next_8w_pct", "gain_prev_8w_pct")}
        frames.append(_frame(lift, cols))
    shift = (date(2022, 1, 3) - POWERLIFTING_START) // timedelta(weeks=1) + WEEKS // 2
    return pl.concat(frames).with_columns(pl.col("week") - timedelta(weeks=shift)).drop(lf.RECOVERY)


def _readiness() -> pl.DataFrame:
    d = date(2024, 1, 1)
    return pl.DataFrame({"date": [d], "readiness_score": [40.0]} | {c: [10.0] for c in lm.SCORES})


def _build() -> dict[str, pl.DataFrame]:
    sets = _sets([(date(2024, 1, 1), "Squat (Barbell)", "normal", 100.0, 1)])
    return ei.build(_world(), _daily(list(range(28))), sets, _readiness())


def test_build_makes_every_table_for_every_history():
    tables = _build()

    assert set(tables) == TABLES == set(ei.TABLES)
    for name, df in tables.items():
        if name in ("weekly", "block_report"):
            assert "history" not in df.columns, name
        else:
            assert set(df["history"]) == set(ei.HISTORIES), name


def test_primary_history_starts_at_powerlifting_start():
    tables = _build()
    ranking = tables["ranking"].filter(
        (pl.col("lift") == "squat") & (pl.col("feature") == "hard_sets_pw_4w")
    )
    n = dict(zip(ranking["history"], ranking["n"]))

    assert list(ei.HISTORIES) == ["Since Aug 2019", "All history"]
    assert n["Since Aug 2019"] < n["All history"]
    assert tables["weekly"]["week"].min() < POWERLIFTING_START
    assert "sleep_hit_4w" in tables["weekly"].columns


def test_build_of_empty_weekly_is_empty():
    assert ei.build(_weekly([]), pl.DataFrame(), pl.DataFrame(), pl.DataFrame()) == {}


def test_write_round_trips_tables_including_empty_ones(tmp_path):
    tables = {
        "full": pl.DataFrame({"week": [date(2024, 1, 1)], "rho": [0.5], "history": ["h"]}),
        "empty": pl.DataFrame(schema={"rho": pl.Float64, "history": pl.String}),
    }

    ei.write(tables, str(tmp_path), duckdb.connect())

    assert pl.read_parquet(tmp_path / "full.parquet").equals(tables["full"])
    assert pl.read_parquet(tmp_path / "empty.parquet").schema == tables["empty"].schema


def test_write_skips_tables_with_no_columns(tmp_path):
    ei.write({"none": pl.DataFrame()}, str(tmp_path), duckdb.connect())

    assert not (tmp_path / "none.parquet").exists()


def test_run_fails_when_there_is_nothing_to_model(monkeypatch):
    monkeypatch.setattr(ei.data, "load_lift_weekly_features", lambda: _weekly([]))
    for loader in ("load_daily_summary", "load_workout_sets", "load_training_readiness"):
        monkeypatch.setattr(ei.data, loader, pl.DataFrame)

    with pytest.raises(RuntimeError, match="no weekly lift features"):
        ei.run()
