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


def test_only_the_primary_history_can_prove():
    ranking = _planted()["ranking"]

    assert "proven" in ranking.filter(pl.col("history") == SINCE)["link"].to_list()
    assert "proven" not in ranking.filter(pl.col("history") == ALL)["link"].to_list()
    assert alex_note(_planted(), ALL).startswith("No habit is proven yet")


def test_readiness_with_an_empty_group_still_renders():
    t = _planted() | {
        "readiness": _planted()["readiness"].with_columns(
            n_dates=pl.lit(40), rho=pl.lit(0.1), p=pl.lit(0.5), low_med=pl.lit(None, pl.Float64)
        )
    }

    assert "at —% of my recent best" in _section(alex_note(t, SINCE), "Readiness")


def _joint_cell(vif: float) -> str:
    squat = (pl.col("lift") == "squat") & (pl.col("feature") == "hard_reps_avg_4w")
    joint = _planted()["joint_model"].with_columns(
        p=pl.when(squat).then(None).otherwise(pl.col("p")),
        vif=pl.when(squat).then(vif).otherwise(pl.col("vif")),
    )
    note = alex_note(_planted() | {"joint_model": joint}, SINCE)
    row = next(
        line
        for line in _section(note, "What the data says").splitlines()
        if line.startswith("| Squat | Reps per hard set |")
    )
    return row.split(" | ")[-1]


def test_tangled_means_vif_over_ten():
    assert _joint_cell(20.0) == "tangled |"
    assert _joint_cell(2.0) == "— |"


def _cycle_note(rho: float, p: float) -> str:
    squat = (pl.col("lift") == "squat") & (pl.col("feature") == "hard_reps_avg_4w")
    partial = _planted()["partial_rho"].with_columns(
        rho_cycle=pl.when(squat).then(rho).otherwise(pl.col("rho_cycle")),
        p_cycle=pl.when(squat).then(p).otherwise(pl.col("p_cycle")),
    )
    return alex_note(_planted() | {"partial_rho": partial}, SINCE)


def test_a_link_the_cycle_explains_is_marked_and_asked_as_a_test():
    note = _cycle_note(0.05, 0.4)

    assert "| proven | may be the cycle (ρ +0.05, p 0.400) |" in _section(
        note, "What the data says"
    )
    assert (
        "- Squat: push reps per hard set up (it may be the peak-and-rebuild cycle, not the"
        " habit: test it)."
    ) in _asks(note)


def test_a_link_that_survives_the_cycle_holds():
    assert "| proven | holds (ρ +" in _section(alex_note(_planted(), SINCE), "What the data says")
    assert "| proven | may be the cycle (ρ -0.30, p 0.010) |" in _section(
        _cycle_note(-0.3, 0.01), "What the data says"
    )


def test_last_blocks_are_the_latest_to_start():
    new = _planted()["block_report"]
    old = new.with_columns(block=pl.col("block") + 14, start=pl.col("start") - timedelta(weeks=52))
    blocks = _section(
        alex_note(_planted() | {"block_report": pl.concat([old, new])}, SINCE), "Last blocks"
    )

    assert "Block 15 (" not in blocks
    assert blocks.index("Block 16 (") < blocks.index("Block 1 (") < blocks.index("Block 2 (")


def test_counted_states_the_eligibility_rule_and_the_noise_limit():
    counted = _section(alex_note(_planted(), SINCE), "How I counted")

    assert "a heavy best over the 6 weeks to it and over the 6 weeks to 8 weeks later" in counted
    assert "when habit and gain swing together" in counted
    assert "with the cycle taken out" in counted


def test_a_cycle_check_without_a_p_blames_nothing():
    note = _cycle_note(-0.3, None)

    assert "| proven | — |" in _section(note, "What the data says")
    assert "- Squat: push reps per hard set up." in _asks(note)


def test_eras_count_how_many_agree_and_zero_is_not_agreement():
    squat = (pl.col("lift") == "squat") & (pl.col("feature") == "hard_reps_avg_4w")
    era = pl.col("era").cast(pl.String)
    eras = _planted()["by_era"].with_columns(
        rho=pl.when(squat & (era == "before 2021"))
        .then(0.0)
        .when(squat & (era == "2021–23"))
        .then(0.3)
        .when(squat)
        .then(None)
        .otherwise(pl.col("rho"))
    )

    note = alex_note(_planted() | {"by_era": eras}, SINCE)

    assert "Eras with the same sign" in note
    squat_row = next(x for x in note.splitlines() if x.startswith("| Squat | Reps per hard set"))
    assert " | 1 of 2 | " in squat_row
