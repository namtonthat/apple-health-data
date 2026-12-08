"""Performance Insights: which training habits came before each lift going up."""

from datetime import date

import altair as alt
import polars as pl
import polars.selectors as cs
import streamlit as st

st.set_page_config(page_title="📊 Performance Insights", page_icon="📊", layout="wide")

from dashboard.data import load_lift_weekly_features  # noqa: E402
from dashboard.lift_features import (  # noqa: E402
    FEATURES,
    LIFTS,
    MIN_N,
    block_report,
    eligible,
    now_text,
    rank_features,
    where_now,
)

ERA_START = date(2021, 1, 1)
GAIN = "gain_next_8w_pct"


def _best_text(best: float | None, change: float | None) -> str:
    if best is None:
        return "—"
    return f"{best:.1f}" + ("" if change is None else f" ({change:+.1f}%)")


st.title("📊 Performance Insights")
st.caption("Which training habits came before each lift going up, and where you are now.")

weekly = load_lift_weekly_features()
if weekly.is_empty():
    st.info("No weekly lift features yet. They appear after the nightly transform runs.")
    st.stop()

era = st.radio(
    "History", ["Since 2021", "All history"], horizontal=True, label_visibility="collapsed"
)
filtered = weekly.filter(pl.col("week") >= ERA_START) if era == "Since 2021" else weekly
# Streamlit's default DataFrame hash skips middle rows, so a refresh could reuse stale ranks.
ranking = st.cache_data(
    show_spinner="Ranking habits...",
    hash_funcs={pl.DataFrame: lambda df: df.hash_rows().to_numpy().tobytes()},
)(rank_features)(filtered)
now = where_now(filtered, ranking)

week, block = now["week"].max(), now["block"].max()
st.header(f"Where you are now (week of {week}" + (f", Block {block})" if block else ")"))
for lift in LIFTS:
    rows = now.filter(pl.col("lift") == lift).to_dicts()
    if not rows:
        continue
    lines = ["nothing ranked yet"] if rows[0]["feature"] is None else [now_text(r) for r in rows]
    st.markdown(f"**{lift.title()}**  \n" + "  \n".join(lines))

st.header("What preceded gains")
for tab, lift in zip(st.tabs([lift.title() for lift in LIFTS]), LIFTS):
    with tab:
        table = (
            ranking.filter(pl.col("lift") == lift)
            .with_columns(
                pl.col("feature").replace_strict(FEATURES),
                pl.when(pl.col("n") < MIN_N)
                .then(pl.lit("too few weeks"))
                .when(pl.col("rho").is_null())
                .then(pl.lit("no variation"))
                .when((pl.col("rho_lo") <= 0) & (pl.col("rho_hi") >= 0))
                .then(pl.lit("could be noise"))
                .alias("note"),
                cs.float().round(2),
            )
            .drop("lift")
            .rename(
                {
                    "feature": "Feature",
                    "lo_ub": "lo ≤",
                    "lo_med": "lo med %",
                    "mid_ub": "mid ≤",
                    "mid_med": "mid med %",
                    "hi_med": "hi med %",
                    "spread": "spread %",
                    "rho": "ρ",
                    "rho_lo": "ρ 95% low",
                    "rho_hi": "ρ 95% high",
                }
            )
        )
        st.dataframe(table, hide_index=True, width="stretch")

        feature = st.selectbox(
            "Feature", list(FEATURES), format_func=FEATURES.__getitem__, key=f"feature_{lift}"
        )
        points = (
            eligible(filtered)
            .filter(pl.col("lift") == lift)
            .select("week", feature, GAIN)
            .drop_nulls()
        )
        chart = (
            alt.Chart(points)
            .mark_circle(opacity=0.5)
            .encode(
                x=alt.X(f"{feature}:Q", title=FEATURES[feature]),
                y=alt.Y(f"{GAIN}:Q", title="Gain over the next 8 weeks (%)"),
                tooltip=["week:T", f"{feature}:Q", alt.Tooltip(f"{GAIN}:Q", format=".1f")],
            )
        )
        st.altair_chart(chart, width="stretch")

st.header("Block report card")
blocks = block_report(weekly)
if blocks.is_empty():
    st.info("No training blocks yet. Workouts named 'Block N …' define them.")
else:
    blocks = blocks.with_columns(cs.float().round(1))
    card = []
    for r in blocks.to_dicts():
        row = {"Block": r["block"], "Weeks": r["weeks"], "Workout days/wk": r["sessions_pw"]}
        for lift in LIFTS:
            name = lift.title()
            row[f"{name} best (Δ%)"] = _best_text(r[f"{lift}_best"], r[f"{lift}_change_pct"])
            row[f"{name} days/wk"] = r[f"{lift}_days_pw"]
            row[f"{name} hard/wk"] = r[f"{lift}_hard_pw"]
            row[f"{name} reps/hard"] = r[f"{lift}_reps_hard"]
        row |= {
            "Sleep h": r["sleep_h"],
            "HRV": r["hrv_ms"],
            "kcal": r["kcal"],
            "Protein g": r["protein_g"],
            "Bodyweight Δ kg": r["bw_change_kg"],
        }
        card.append(row)
    st.dataframe(pl.DataFrame(card), hide_index=True, width="stretch")

st.caption(
    "Gain = change in the best heavy (≤6 reps) comp e1RM over 6 weeks, 8 weeks ahead. "
    "Only weeks with a heavy comp set now and 8 weeks later count, and ≥ 2 days of the lift "
    "in the last 4 weeks. Consecutive weeks overlap, so the ρ interval resamples 12-week runs "
    "of weeks (stationary block bootstrap); with 18 rows, about one interval can miss 0 by "
    "chance. These are associations, not causes. A high-rep phase holds the heavy best down, "
    "which flatters the phase after it."
)
