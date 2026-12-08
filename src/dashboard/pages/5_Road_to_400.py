"""Road to 400 DOTS: set the goals, see the path to them, and check training is on it."""

from datetime import date, timedelta

import altair as alt
import polars as pl
import streamlit as st

st.set_page_config(page_title="🎯 Road to 400", page_icon="🎯", layout="wide")

from dashboard.config import POWERLIFTING_START, today_local
from dashboard.data import (
    load_lift_weekly_features,
    load_personal_bests,
    load_weight_rolling_averages,
    load_workout_sets,
)

TARGET_DOTS = 400
COMP_LIFTS = {
    "Squat (Barbell)": "Squat",
    "Low Bar Squat": "Squat",
    "Bench Press (Barbell)": "Bench",
    "Paused Bench Press (Barbell)": "Bench",
    "Sumo Deadlift": "Deadlift",
    "Deadlift (Barbell)": "Deadlift",
}
# Count as a day of that lift (frequency, heavy work) but not towards its e1RM.
VARIANTS = {
    "3 Count Spoto Bench Press (Barbell)": "Bench",
    "Bench Press - Close Grip (Barbell)": "Bench",
    "Tempo Bench (3-1-X)": "Bench",
    "Mid Grip Bench Press": "Bench",
}
LIFTS = ["Squat", "Bench", "Deadlift"]
WINDOW_WEEKS = 6
# Training e1RMs when the plan was set: the goal path starts here.
PLAN_START = date(2026, 12, 7)
BASELINE = {"Squat": 154.0, "Bench": 107.9, "Deadlift": 226.7}
GOAL_DEFAULTS = {
    "meet": date(2027, 12, 11),
    "bw": 72.5,
    "Squat": 182.5,
    "Bench": 120.0,
    "Deadlift": 245.0,
}
HEAVY_KG = {"Squat": 145, "Bench": 97.5, "Deadlift": 200}
MAX_WEEKS_WITHOUT_HEAVY = 2
REPS_PER_HARD_SET = 5
MAX_GAP_DAYS = 10
FIXED_LOADS = [("Bench", 100), ("Bench", 92.5), ("Squat", 140), ("Deadlift", 200)]


def dots_denominator(bw: float) -> float:
    return (
        -0.0000010930 * bw**4
        + 0.0007391293 * bw**3
        - 0.1918759221 * bw**2
        + 24.0900756 * bw
        - 307.75076
    )


def dots(total: float, bw: float) -> float:
    return total * 500 / dots_denominator(bw)


def total_for_dots(target: float, bw: float) -> float:
    return target * dots_denominator(bw) / 500


def plates(kg: float) -> float:
    return round(kg / 2.5) * 2.5


def goal_from_url(key: str, default: date | float) -> date | float:
    raw = st.query_params.get(key)
    try:
        if raw is None:
            return default
        return date.fromisoformat(raw) if isinstance(default, date) else float(raw)
    except ValueError:
        return default


# --- Goals (sidebar, mirrored into the URL so the link carries them) ---
for key, default in GOAL_DEFAULTS.items():
    st.session_state.setdefault(key, goal_from_url(key, default))
with st.sidebar:
    st.header("🎯 Goals")
    st.date_input("Meet date", key="meet")
    st.number_input("Meet bodyweight (kg)", key="bw", min_value=50.0, max_value=110.0, step=0.5)
    for lift in LIFTS:
        st.number_input(f"{lift} at the meet (kg)", key=lift, min_value=0.0, step=2.5)
st.query_params.update({key: str(st.session_state[key]) for key in GOAL_DEFAULTS})

meet: date = st.session_state["meet"]
goal_bw: float = st.session_state["bw"]
goal = {lift: float(st.session_state[lift]) for lift in LIFTS}
goal_total = sum(goal.values())
needed = total_for_dots(TARGET_DOTS, goal_bw)
st.sidebar.metric(
    "Goal DOTS",
    f"{dots(goal_total, goal_bw):.1f}",
    delta=f"{goal_total - needed:+.1f} kg vs {TARGET_DOTS}",
    help=f"{goal_total:g} kg at {goal_bw:g} kg. {TARGET_DOTS} DOTS needs {needed:.1f} kg.",
)
st.sidebar.caption("The page link carries these goals, so you can send it as is.")

span = max((meet - PLAN_START).days, 1)


def on_path(day: date) -> dict[str, float]:
    """Each lift on a straight line from its baseline to its goal."""
    f = min(max((day - PLAN_START).days / span, 0.0), 1.0)
    return {lift: BASELINE[lift] + (goal[lift] - BASELINE[lift]) * f for lift in LIFTS}


quarters = [PLAN_START + timedelta(days=span * f) for f in (0.25, 0.5, 0.75)]
checkpoints = [d - timedelta(days=d.weekday()) for d in quarters] + [meet]

st.title("🎯 Road to 400")
st.caption(
    f"Training total against a straight-line path from {PLAN_START:%d %b %Y} to the goals "
    f"in the sidebar, for a meet on {meet:%a %d %b %Y}."
)

# --- Data ---
today = today_local()
sets = load_workout_sets()
if sets.is_empty():
    st.info("No workout data available yet.")
    st.stop()

expo = sets.filter(
    pl.col("exercise_name").is_in(list(COMP_LIFTS | VARIANTS))
    & pl.col("set_type").is_in(["normal", "failure"])
    & (pl.col("weight_kg") > 0)
    & (pl.col("reps") > 0)
).with_columns(
    pl.col("exercise_name").replace_strict(COMP_LIFTS | VARIANTS).alias("lift"),
    pl.col("workout_date").cast(pl.Date).alias("day"),
    # Singles at face value: Epley would add 1/30 to a lift that was actually made.
    pl.when(pl.col("reps") == 1)
    .then(pl.col("weight_kg"))
    .otherwise(pl.col("weight_kg") * (1 + pl.col("reps") / 30))
    .alias("e1rm"),
)
work = expo.filter(pl.col("exercise_name").is_in(list(COMP_LIFTS)))

# Weekly best e1RM per lift (Epley drifts above 6 reps), then the best of the trailing 6 weeks.
weekly = (
    work.filter(pl.col("reps") <= 6)
    .group_by(pl.col("day").dt.truncate("1w").alias("week"), "lift")
    .agg(pl.col("e1rm").max())
)
if weekly.is_empty():
    st.info("No comp lifts logged yet.")
    st.stop()
first_week = weekly.select(pl.col("week").min()).item()
weeks = pl.DataFrame({"week": pl.date_range(first_week, today, "1w", eager=True)})
totals = (
    weeks.join(pl.DataFrame({"lift": LIFTS}), how="cross")
    .join(weekly, on=["week", "lift"], how="left")
    .sort("lift", "week")
    .with_columns(pl.col("e1rm").rolling_max(WINDOW_WEEKS, min_samples=1).over("lift"))
    .pivot(on="lift", index="week", values="e1rm")
    .with_columns((pl.col("Squat") + pl.col("Bench") + pl.col("Deadlift")).alias("total"))
    .sort("week")
)
now = totals.row(-1, named=True)
total = now["total"]

bw_df = load_weight_rolling_averages().drop_nulls("avg_7d").sort("date")
bw = bw_df["avg_7d"][-1] if bw_df.height else None
pb = load_personal_bests()
pb_row = pb.row(0, named=True) if pb.height else {}
meet_pr = pb_row.get("total_pr_kg")

# --- Where I am ---
if total is None or bw is None:
    st.warning("Needs all three comp lifts in the last 6 weeks and a bodyweight reading.")
else:
    path_today = sum(on_path(today).values())
    nxt = next((d for d in checkpoints if d >= today), meet)
    nxt_total = sum(plates(v) for v in on_path(nxt).values())
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric(
        "Training total",
        f"{total:.1f} kg",
        delta=f"{total - meet_pr:+.1f} vs meet PR" if meet_pr else None,
        help=f"Best e1RM per lift over the last {WINDOW_WEEKS} weeks, sets of 6 or fewer reps: "
        + " / ".join(f"{now[lift]:.1f}" for lift in LIFTS),
    )
    c2.metric("DOTS now", f"{dots(total, bw):.1f}", help=f"At {bw:.1f} kg, the 7-day average")
    c3.metric("Path today", f"{path_today:.1f} kg", delta=f"{total - path_today:+.1f} kg")
    c4.metric(
        "Next checkpoint",
        f"{nxt_total:g} kg",
        delta=f"{total - nxt_total:+.1f} kg",
        help=f"{nxt:%a %d %b %Y}",
    )
    c5.metric("Days to meet", (meet - today).days, help=f"{meet:%a %d %b %Y}")

# --- Path and checkpoints ---
st.header("Path to the goal")
hist = totals.filter(pl.col("week") >= today - timedelta(days=730)).drop_nulls("total")
path = pl.DataFrame(
    {
        "week": [PLAN_START, *checkpoints],
        "total": [sum(on_path(d).values()) for d in [PLAN_START, *checkpoints]],
    }
)
y = alt.Y("total:Q", title="Total (kg)", scale=alt.Scale(zero=False))
layers = [
    alt.Chart(hist)
    .mark_line(strokeWidth=3, color="#636EFA")
    .encode(
        x=alt.X("week:T", title=None),
        y=y,
        tooltip=[alt.Tooltip("week:T", title="Week of"), alt.Tooltip("total:Q", format=".1f")],
    ),
    alt.Chart(path)
    .mark_line(strokeDash=[6, 4], point=alt.OverlayMarkDef(color="#EF553B"), color="#EF553B")
    .encode(
        x="week:T",
        y=y,
        tooltip=[alt.Tooltip("week:T", title="Checkpoint"), alt.Tooltip("total:Q", format=".1f")],
    ),
    alt.Chart(pl.DataFrame({"week": [meet]})).mark_rule(color="gray").encode(x="week:T"),
]
if meet_pr:
    layers.append(
        alt.Chart(pl.DataFrame({"total": [meet_pr]}))
        .mark_rule(color="gray", strokeDash=[2, 2])
        .encode(y="total:Q")
    )
st.altair_chart(alt.layer(*layers), width="stretch")
st.caption(
    "Blue: best e1RM per lift over the trailing 6 weeks, summed. Red: the goal path. "
    "Dotted: meet PR. A rebuild usually runs ahead of the line early (getting back to old "
    "bests is faster than passing them), so being ahead in the first checkpoint is expected."
)

rows = [{"When": "Now", **{lift: now[lift] for lift in LIFTS}}]
for d in checkpoints:
    label = f"Meet {d:%d %b %Y}" if d == meet else f"{d:%a %d %b %Y}"
    rows.append({"When": label, **{lift: plates(v) for lift, v in on_path(d).items()}})
st.dataframe(
    pl.DataFrame(rows)
    .with_columns(pl.sum_horizontal(LIFTS).alias("Total"))
    .with_columns(pl.col(LIFTS + ["Total"]).round(1)),
    hide_index=True,
    width="stretch",
)
st.caption(
    "Test checkpoints the same way every time: top singles with commands in a planned week, "
    "same RPE cap. In the ESS block the same-week total swung 40 kg with RPE alone. "
    "Below the third checkpoint, make the meet a PR meet and plan 400 for the next one."
)

# --- How big an ask each lift is ---
st.header("How big an ask")
singles = (
    work.filter((pl.col("reps") == 1) & (pl.col("day") >= POWERLIFTING_START))
    .group_by("lift", pl.col("day").dt.year().alias("year"))
    .agg(pl.col("weight_kg").max().alias("best"))
    .sort("lift", "year")
    .with_columns((pl.col("best") - pl.col("best").shift(1)).over("lift").alias("jump"))
)
ask = []
for lift in LIFTS:
    lift_singles = singles.filter(pl.col("lift") == lift)
    best = max(
        lift_singles.select(pl.col("best").max()).item() or 0,
        pb_row.get(f"{lift.lower()}_pr_kg") or 0,
    )
    jump = lift_singles.select(pl.col("jump").max()).item()
    gain = goal[lift] - best
    if gain <= 0:
        verdict = "✅ Already done"
    elif jump is not None and gain <= jump:
        verdict = "🟡 Within your best year"
    else:
        verdict = "🔴 More than your best year"
    ask.append(
        {
            "Lift": lift,
            "Best single": best,
            "Goal": goal[lift],
            "Gain needed": gain,
            f"Best gain in a year (since {POWERLIFTING_START:%b %Y})": jump,
            "Verdict": verdict,
        }
    )
st.dataframe(pl.DataFrame(ask), hide_index=True, width="stretch")
st.caption(
    "Best single from Hevy or a meet. Best gain in a year compares each year's best single "
    "with the year before. The biggest jumps came in 2019–21: first-year gains and the rebound "
    "after the 2020 lockdowns."
)

# --- What the plan asks for, and whether training is doing it ---
st.header("What the plan asks for")
window = expo.filter(pl.col("day") > today - timedelta(days=84))
weekly = load_lift_weekly_features()
reps_now = (
    {}
    if weekly.is_empty()
    else dict(
        weekly.filter(pl.col("week") == pl.col("week").max().over("lift"))
        .select("lift", "hard_reps_avg_4w")
        .iter_rows()
    )
)
why_reps = {
    "Squat": "Months averaging more than 5 reps per hard set came before your best squat gains, "
    "about +6% over the next 8 weeks; at 4 or fewer it barely moved. Back-offs of 6–8 reps, "
    "singles saved for the peak.",
    "Deadlift": "Deadlift too: about +5% after months above 5 reps per hard set, flat after "
    "months of triples and singles. Once a week has carried the total.",
}
checks = []
for lift, why in why_reps.items():
    reps = reps_now.get(lift.lower())
    checks.append(
        {
            "Ask": f"{lift} above {REPS_PER_HARD_SET} reps per hard set",
            "Now": "no hard sets" if reps is None else f"{reps:.1f} (last 4 weeks)",
            "On track": "✅" if reps is not None and reps > REPS_PER_HARD_SET else "⚠️",
            "Why": why,
        }
    )
for lift in LIFTS:
    heavy = (pl.col("lift") == lift) & (pl.col("weight_kg") >= HEAVY_KG[lift])
    last_heavy = expo.filter(heavy).select(pl.col("day").max()).item()
    weeks_since = (today - last_heavy).days // 7 if last_heavy else None
    checks.append(
        {
            "Ask": f"Heavy {lift.lower()} (≥{HEAVY_KG[lift]:g} kg) at least every "
            f"{MAX_WEEKS_WITHOUT_HEAVY} weeks",
            "Now": "never logged" if weeks_since is None else f"{weeks_since} weeks since",
            "On track": "✅"
            if weeks_since is not None and weeks_since <= MAX_WEEKS_WITHOUT_HEAVY
            else "⚠️",
            "Why": "Each break that also stopped heavy work cost a 7–11 month bench rebuild. "
            "A heavy top set every week or two is the cheapest insurance.",
        }
    )
gaps = []
for lift in LIFTS:
    days = window.filter(pl.col("lift") == lift)["day"].unique().sort().to_list()
    edges = [today - timedelta(days=84), *days, today]
    gaps.append((max((b - a).days for a, b in zip(edges, edges[1:])), lift))
longest, gap_lift = max(gaps)
checks.append(
    {
        "Ask": f"No break longer than {MAX_GAP_DAYS} days from any comp lift",
        "Now": f"{longest} days ({gap_lift.lower()}, last 12 weeks)",
        "On track": "✅" if longest <= MAX_GAP_DAYS else "⚠️",
        "Why": "In travel and busy weeks, one top set per lift at about 85% keeps a gap "
        "from becoming a reset.",
    }
)
st.dataframe(pl.DataFrame(checks), hide_index=True, width="stretch")

# --- Fixed loads ---
st.header("Fixed loads by year")
by_year = (
    work.filter(pl.col("day") >= POWERLIFTING_START)
    .group_by(pl.col("day").dt.year().cast(pl.String).alias("Year"))
    .agg(
        [
            pl.col("weight_kg")
            .filter((pl.col("lift") == lift) & (pl.col("reps") == 1))
            .max()
            .alias(f"{lift} best single")
            for lift in LIFTS
        ]
        + [
            pl.col("reps")
            .filter((pl.col("lift") == lift) & (pl.col("weight_kg") >= load))
            .max()
            .alias(f"{lift} reps @{load:g}")
            for lift, load in FIXED_LOADS
        ]
    )
    .sort("Year", descending=True)
)
st.dataframe(by_year, hide_index=True, width="stretch")
st.caption(
    "Bench has been flat since 2021, not capped: the cost is the rebuild after each break. "
    "From Hevy, which missed some 2023–24 sessions and about half the May–Jul 2026 bench days."
)
