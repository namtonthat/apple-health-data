from __future__ import annotations

from datetime import date, timedelta
from functools import cache

import polars as pl

from dashboard import export_insights as ei
from dashboard.insights_note import alex_note
from tests.test_export_insights import _readiness, _world
from tests.test_lift_features import _SCHEMA, _daily
from tests.test_lift_models import _sets

SINCE, ALL = ei.HISTORIES


def _tables(effect: float) -> dict[str, pl.DataFrame]:
    """The export test world, squat gain planted on reps per hard set, two blocks and 8 weeks
    of daily logs at the end."""
    weekly = _world()
    last = weekly["week"].max()
    weeks_back = (last - pl.col("week")).dt.total_days() // 7
    squat = pl.col("lift") == "squat"
    weekly = weekly.with_columns(
        gain_next_8w_pct=pl.col("gain_next_8w_pct")
        + pl.when(squat).then(effect * pl.col("hard_reps_avg_4w")).otherwise(0.0),
        block=pl.when(weeks_back < 4).then(2).when(weeks_back < 8).then(1).cast(_SCHEMA["block"]),
    )
    offset = date(2025, 3, 3) - (last - timedelta(weeks=8))
    daily = _daily(list(range(63))).with_columns(pl.col("date") - offset)
    sets = _sets([(date(2024, 1, 1), "Squat (Barbell)", "normal", 100.0, 1)])
    return ei.build(weekly, daily, sets, _readiness())


@cache
def _planted() -> dict[str, pl.DataFrame]:
    return _tables(effect=3.0)


@cache
def _noise() -> dict[str, pl.DataFrame]:
    return _tables(effect=0.0)


def _section(note: str, title: str) -> str:
    return note.split(f"#### {title}")[1].split("\n#### ")[0]


def _asks(note: str) -> list[str]:
    return [
        line for line in _section(note, "Ask for the next block").splitlines() if line[:2] == "- "
    ]


def test_proven_habit_opens_the_note_and_the_ask():
    note = alex_note(_planted(), SINCE)

    assert note.startswith("**Proven:** Squat reps per hard set")
    assert "- Squat: push reps per hard set up." in _asks(note)
    assert "| Squat | Reps per hard set |" in _section(note, "What the data says")


def test_leads_are_named_as_not_proven_and_asked_as_tests():
    note = alex_note(_noise(), SINCE)

    assert note.startswith(
        "No habit is proven yet; the strongest leads are Deadlift singles share of hard sets,"
    )
    assert [a.split(":")[0] for a in _asks(note)] == ["- Bench", "- Deadlift"]
    assert all(a.endswith("(a lead, not proven: test it).") for a in _asks(note))


def test_no_link_is_said_plainly():
    t = _noise() | {
        "ranking": _noise()["ranking"].with_columns(link=pl.lit(None, pl.String)),
        "where_now": _noise()["where_now"].clear(),
        "block_report": pl.DataFrame(),
    }
    note = alex_note(t, SINCE)

    assert note.startswith("No habit is proven yet, and none is a lead.")
    assert "Nothing is clear enough" in _section(note, "Ask for the next block")
    assert "- **Squat**: no clear link yet" in _section(note, "Where each lift is now")
    assert "No training blocks yet." in _section(note, "Last blocks")


def test_note_counts_only_its_own_history():
    t = _planted()
    squat = t["ranking"].filter(pl.col("lift") == "squat", pl.col("feature") == "days_pw_4w")
    n = dict(zip(squat["history"], squat["n"]))

    assert n[SINCE] != n[ALL]
    assert f"squat {n[SINCE]}," in _section(alex_note(t, SINCE), "How I counted")
    assert f"squat {n[ALL]}," in _section(alex_note(t, ALL), "How I counted")


def test_sleep_blocks_and_readiness_are_written_up():
    note = alex_note(_planted(), SINCE)

    sleep = _section(note, "Sleep and diet")
    assert "- Share of nights at sleep goal: 100% over the last 4 weeks" in sleep
    blocks = _section(note, "Last blocks")
    assert blocks.index("Block 1") < blocks.index("Block 2")
    assert "Too few training days with a full readiness score" in _section(note, "Readiness")
