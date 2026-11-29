from datetime import date, timedelta

import duckdb
import polars as pl

from dashboard import export_trmnl

# Every key the TRMNL health template reads; dropping one blanks part of the screen.
TEMPLATE_KEYS = {
    "latest": set(export_trmnl.LATEST_KEYS) | {"readiness_score"},
    "goals": {"sleep_hours", "steps", "hrv_ms", "resting_hr_bpm"},
    "averages": {"sleep_hours_7d", "calories_7d"},
    "weight": {"avg_7d"},
    "workouts": {
        "workout_date",
        "workout_name",
        "workout_duration_minutes",
        "total_volume_kg",
        "avg_rpe",
    },
    "e1rm": {"squat_e1rm", "bench_e1rm", "deadlift_e1rm", "estimated_total"},
    "prs": {"squat_pr_kg", "bench_pr_kg", "deadlift_pr_kg", "total_pr_kg", "best_dots"},
}


def test_snapshot_has_every_template_key(monkeypatch, tmp_path):
    today = date.today()
    days = [today - timedelta(days=i) for i in range(8, -1, -1)]
    daily: dict[str, list] = {k: [1.0] * len(days) for k in export_trmnl.LATEST_KEYS}
    daily["date"] = days
    daily["sleep_hours"] = [7.0] * 7 + [8.0, 0.0]  # today unsynced: excluded from the 7d avg
    daily["weight_kg"] = [80.0] * 7 + [79.5, None]  # newest logged value wins over today's NULL
    tables = {
        "fct_daily_summary": daily,
        "fct_training_readiness": {"date": days[-2:], "readiness_score": [60.0, 72.0]},
        "fct_nutrition_rolling_averages": {"date": [today], "calories_avg_7d": [2400.0]},
        "fct_weight_rolling_averages": {"date": [today], "avg_7d": [79.8]},
        "fct_workouts": {
            "workout_date": [today - timedelta(days=1), today],
            "started_at": [1, 2],
            "workout_name": ["Lower", "Upper"],
            "workout_duration_minutes": [60, 70],
            "total_volume_kg": [9000.0, 8000.0],
            "avg_rpe": [8.0, 7.5],
        },
        "fct_e1rm_rolling_total": {
            "workout_date": [today],
            **{k: [100.0] for k in TEMPLATE_KEYS["e1rm"]},
        },
        "fct_personal_bests": {k: [200.0] for k in TEMPLATE_KEYS["prs"]},
    }
    for name, cols in tables.items():
        pl.DataFrame(cols).write_parquet(tmp_path / f"{name}.parquet")
    monkeypatch.setattr(export_trmnl, "get_s3_path", lambda t: str(tmp_path / f"{t}.parquet"))
    monkeypatch.setattr(export_trmnl, "get_connection", lambda: duckdb.connect())

    snap = export_trmnl.build_snapshot()

    for section, keys in TEMPLATE_KEYS.items():
        value = snap[section][0] if isinstance(snap[section], list) else snap[section]
        assert keys <= value.keys(), f"{section} missing {keys - value.keys()}"
    assert snap["last_data_date"] == today.isoformat()
    assert snap["latest"]["weight_kg"] == 79.5
    assert snap["latest"]["readiness_score"] == 72.0
    assert snap["averages"]["sleep_hours_7d"] == round((7.0 * 5 + 8.0) / 6, 2)
    assert snap["workouts"][0]["workout_name"] == "Upper"
