"""Write web/data/dashboard.json with only the keys the TRMNL health screen's template reads.

The Terminus extension polls this file's raw.githubusercontent.com URL, so the path is fixed.

    uv run python run.py export-trmnl
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from dashboard.config import GOALS, USER_NAME
from dashboard.data import get_connection, get_s3_path

OUT_PATH = Path(__file__).resolve().parents[2] / "web" / "data" / "dashboard.json"

LATEST_KEYS = [
    "sleep_hours",
    "sleep_deep_hours",
    "sleep_rem_hours",
    "hrv_ms",
    "resting_hr_bpm",
    "vo2_max",
    "weight_kg",
    "bmi",
    "steps",
    "protein_g",
    "carbs_g",
    "fat_g",
    "logged_calories",
]
GOAL_KEYS = ["sleep_hours", "steps", "hrv_ms", "resting_hr_bpm"]


def _clean(value: Any) -> Any:
    if isinstance(value, date):
        return value.isoformat()[:10]
    if isinstance(value, (float, Decimal)):
        return round(float(value), 2)
    return value


def _rows(conn, sql: str) -> list[dict[str, Any]]:
    cur = conn.execute(sql)
    cols = [d[0] for d in cur.description]
    return [{c: _clean(v) for c, v in zip(cols, row)} for row in cur.fetchall()]


def build_snapshot() -> dict[str, Any]:
    conn = get_connection().cursor()

    def src(table: str) -> str:
        return f"read_parquet('{get_s3_path(table)}')"

    def newest(table: str, cols: str, order: str = "date") -> list[dict[str, Any]]:
        return _rows(conn, f"SELECT {cols} FROM {src(table)} ORDER BY {order} DESC LIMIT 1")

    daily = src("fct_daily_summary")
    # arg_max skips NULLs, so each metric is its newest logged value, not the newest row's.
    latest_cols = ", ".join(f"arg_max({k}, date) AS {k}" for k in LATEST_KEYS)
    (latest,) = _rows(
        conn,
        f"SELECT max(date) AS last_data_date, {latest_cols} FROM {daily} "
        "WHERE date >= current_date - INTERVAL 120 DAY",
    )
    last_data_date = latest.pop("last_data_date")
    readiness = newest("fct_training_readiness", "readiness_score")
    latest["readiness_score"] = readiness[0]["readiness_score"] if readiness else None

    (averages,) = _rows(
        conn,
        "SELECT avg(sleep_hours) FILTER (WHERE sleep_hours > 0) AS sleep_hours_7d "
        f"FROM (SELECT sleep_hours FROM {daily} ORDER BY date DESC LIMIT 7)",
    )
    calories = newest("fct_nutrition_rolling_averages", "calories_avg_7d AS calories_7d")
    averages.update(calories[0] if calories else {})

    prs = _rows(
        conn,
        "SELECT squat_pr_kg, bench_pr_kg, deadlift_pr_kg, total_pr_kg, best_dots "
        f"FROM {src('fct_personal_bests')} LIMIT 1",
    )

    return {
        "last_data_date": last_data_date,
        "user_name": USER_NAME,
        "goals": {k: GOALS[k] for k in GOAL_KEYS},
        "latest": latest,
        "averages": averages,
        # One-row lists: the template reads these with `| last` / `| first`.
        "weight": newest("fct_weight_rolling_averages", "avg_7d"),
        "workouts": _rows(
            conn,
            "SELECT workout_date, workout_name, workout_duration_minutes, total_volume_kg, avg_rpe "
            f"FROM {src('fct_workouts')} ORDER BY workout_date DESC, started_at DESC LIMIT 1",
        ),
        "e1rm": newest(
            "fct_e1rm_rolling_total",
            "squat_e1rm, bench_e1rm, deadlift_e1rm, estimated_total",
            "workout_date",
        ),
        "prs": prs[0] if prs else {},
    }


def run() -> None:
    snapshot = build_snapshot()
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(snapshot, indent=2) + "\n")
    print(f"Wrote {OUT_PATH} (data as of {snapshot['last_data_date']})")


if __name__ == "__main__":
    run()
