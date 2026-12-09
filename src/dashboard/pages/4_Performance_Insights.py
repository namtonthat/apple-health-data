"""Performance Insights: which training habits came before each lift going up."""

from pathlib import Path

import altair as alt
import polars as pl
import polars.selectors as cs
import streamlit as st

st.set_page_config(page_title="📊 Performance Insights", page_icon="📊", layout="wide")

from dashboard.config import GOALS  # noqa: E402
from dashboard.data import load_insight  # noqa: E402
from dashboard.export_insights import HISTORIES, TABLES  # noqa: E402
from dashboard.insights_note import alex_note, for_history  # noqa: E402
from dashboard.lift_checks import ERAS  # noqa: E402
from dashboard.lift_features import (  # noqa: E402
    FEATURES,
    LIFTS,
    MIN_N,
    RECOVERY,
    eligible,
    now_text,
)
from dashboard.lift_models import TANGLED_VIF  # noqa: E402

GAIN = "gain_next_8w_pct"


def _named(df: pl.DataFrame) -> pl.DataFrame:
    out = df.with_columns(pl.col("lift").str.to_titlecase())
    if "feature" in df.columns:
        out = out.with_columns(pl.col("feature").replace_strict(FEATURES))
    return out.rename({"lift": "Lift", "feature": "Feature"}, strict=False)


def _spread(df: pl.DataFrame, on: str, cols) -> pl.DataFrame:
    wide = df.pivot(on=on, index=["Lift", "Feature"], values="cell")
    return wide.select("Lift", "Feature", cs.by_name(*map(str, cols), require_all=False))


def _ranking_table(ranked: pl.DataFrame) -> pl.DataFrame:
    return (
        ranked.with_columns(
            pl.col("feature").replace_strict(FEATURES),
            pl.when(pl.col("n") < MIN_N)
            .then(pl.lit("too few weeks"))
            .when(pl.col("rho").is_null())
            .then(pl.lit("no variation"))
            .when(pl.col("link") == "proven")
            .then(pl.lit("proven"))
            .when(pl.col("link") == "lead")
            .then(pl.lit("lead (not proven)"))
            .otherwise(pl.lit("could be noise"))
            .alias("note"),
            cs.float().exclude("p", "p_holm").round(2),
            pl.col("p", "p_holm").round(4),
        )
        .drop("link", "history")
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
                "n_eff": "effective weeks",
                "p_holm": "Holm p",
            }
        )
    )


def _best_text(best: float | None, change: float | None) -> str:
    if best is None:
        return "—"
    return f"{best:.1f}" + ("" if change is None else f" ({change:+.1f}%)")


st.title("📊 Performance Insights")
st.caption("Which training habits came before each lift going up, and where you are now.")
with st.expander("What the terms mean"):
    st.markdown((Path(__file__).parents[1] / "insights_terms.md").read_text())

tables = {name: load_insight(name) for name in TABLES}
if tables["ranking"].is_empty():
    st.info("Insights not built yet. They appear after the nightly model run.")
    st.stop()

history = st.radio("History", list(HISTORIES), horizontal=True, label_visibility="collapsed")
t = for_history(tables, history)
ranking, now = t["ranking"], t["where_now"]
filtered = t["weekly"].filter(pl.col("week") >= HISTORIES[history])

week, block = now["week"].max(), now["block"].max()
st.header(f"Where you are now (week of {week}" + (f", Block {block})" if block else ")"))
for lift in LIFTS:
    rows = now.filter(pl.col("lift") == lift).to_dicts()
    if not rows:
        continue
    lines = ["no clear link yet"] if rows[0]["feature"] is None else [now_text(r) for r in rows]
    st.markdown(f"**{lift.title()}**  \n" + "  \n".join(lines))

st.header("What preceded gains")
*lift_tabs, recovery_tab, notes_tab = st.tabs(
    [lift.title() for lift in LIFTS] + ["Sleep & diet", "Notes for Alex"]
)
for tab, lift in zip(lift_tabs, LIFTS):
    with tab:
        ranked = ranking.filter(pl.col("lift") == lift)
        st.dataframe(_ranking_table(ranked).drop("lift"), hide_index=True, width="stretch")

        feature = st.selectbox(
            "Feature",
            list(FEATURES),
            index=list(FEATURES).index(ranked["feature"][0]) if ranked.height else 0,
            format_func=FEATURES.__getitem__,
            key=f"feature_{lift}",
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

        st.caption(
            "Typical weeks: in each third, the 2 weeks whose next-8-week gain sits nearest that"
            " third's median, at least 14 weeks apart so they share no window. The habit is"
            " averaged over the 4 weeks to that week; best is the best heavy e1RM (6 reps or"
            " fewer) over the 6 weeks to it, then 8 weeks later."
        )
        typical = t["typical_weeks"].filter(pl.col("lift") == lift, pl.col("feature") == feature)
        typical = typical.drop("lift", "feature", "history").rename(
            {
                "third": "Third",
                "week": "4 weeks to",
                "value": FEATURES[feature],
                "best_6w": "Best then kg",
                "best_after": "Best 8 wk later kg",
                GAIN: "Gain %",
            }
        )
        st.dataframe(typical.with_columns(cs.float().round(2)), hide_index=True, width="stretch")

with recovery_tab:
    st.caption(
        f"Goals: sleep {GOALS['sleep_hours']:g} h a night and protein {GOALS['protein_g']:g} g "
        f"a day. All macros means protein and carbs no more than 10% under {GOALS['protein_g']:g}"
        f" and {GOALS['carbs_g']:g} g, and fat within 10% of {GOALS['fat_g']:g} g (the Nutrition"
        " page's green). Each share covers the 4 weeks to a week and needs 14 nights or logged"
        " days, so it starts when the logs do."
    )
    per_week = filtered.unique("week").sort("week")
    hits = [
        {
            "Goal": FEATURES[f],
            "From": per_week.drop_nulls(f)["week"].min(),
            "Average": per_week[f].mean(),
            "Last 4 weeks": per_week[f][-1],
        }
        for f in RECOVERY
    ]
    st.dataframe(pl.DataFrame(hits).with_columns(cs.float().round(2)), hide_index=True)
    st.caption(
        "How each share lined up with the next 8 weeks of each lift; the lift tabs have the "
        "thirds and the typical weeks. Read: with under two years of logs, a block or a month "
        "off can move sleep, diet and strength together, so a ρ here can reflect the phase "
        "rather than the habit."
    )
    st.dataframe(
        _ranking_table(ranking.filter(pl.col("feature").is_in(RECOVERY)))
        .with_columns(pl.col("lift").str.to_titlecase())
        .select(
            pl.col("lift").alias("Lift"), "Feature", "n", "ρ", "ρ 95% low", "ρ 95% high", "note"
        ),
        hide_index=True,
    )

with notes_tab:
    st.markdown(alex_note(tables, history))

st.header("Block report card")
blocks = t["block_report"]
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

st.header("Checks behind the ranking")
st.caption(
    "Each tab is one check on the weeks ranked above, rerun nightly with the ranking, so every"
    " verdict can be traced. Code: src/dashboard/lift_checks.py and lift_models.py; tests and"
    " simulations: tests/test_lift_checks.py and tests/test_lift_models.py."
)
rho = pl.col("rho").round(2)
tabs = st.tabs(
    ["Eras", "Confounds", "Shuffled time", "Previous gain", "Missing outcomes"]
    + ["Other habits fixed", "Readiness"]
)
with tabs[0]:
    st.caption(
        "ρ within the chosen history, split into three eras; n is eligible weeks. Read: a habit "
        "that matters keeps its sign in every era. If one era carries the whole ρ, it may not "
        "apply to how you train now."
    )
    eras = t["by_era"].with_columns(cell=pl.format("{} (n {})", rho, pl.col("n")))
    st.dataframe(_spread(_named(eras), "era", ERAS), hide_index=True)
with tabs[1]:
    st.caption(
        "ρ again with things taken out (partial Spearman): how far the lift sat below its "
        "26-week best, and the time trend. Read: if ρ falls toward 0, the habit was standing "
        "in for rebounding from below peak, or for the years passing. Without the cycle takes "
        "out where the week sat after a peak (weeks since a top set within 2.5% of the past "
        "year's best: 0–3, 4–7, 8–11, 12+) and how far below its 26-week best, both at once; "
        "its p says whether the link still stands once the peak-and-rebuild cycle is gone."
    )
    partial = _named(t["partial_rho"].drop("history")).with_columns(
        cs.float().exclude("p_cycle").round(2), pl.col("p_cycle").round(3)
    )
    names = {"rho_below_peak_pct": "ρ without below-peak", "rho_week": "ρ without time"}
    names |= {"rho_cycle": "ρ without the cycle", "p_cycle": "p without the cycle"}
    st.dataframe(partial.rename({"rho": "ρ"} | names), hide_index=True)
with tabs[2]:
    st.caption(
        "Shifts gain against the habit by every offset, wrapping round. That keeps each "
        "series' own runs but breaks their timing. p is the share of alignments with |ρ| at "
        "least as big as the real one; q adjusts p for testing every habit and lift at once "
        "(Benjamini–Hochberg). Both are approximate, since training drifts over the years. "
        "Read: the smaller q, the stronger the lead; p under 0.05 with a big q is one to watch."
    )
    shifts = _named(t["shift_test"].drop("history")).with_columns(rho, pl.col("p", "q").round(3))
    st.dataframe(shifts.rename({"rho": "ρ"}), hide_index=True)
with tabs[3]:
    st.caption(
        "The last 8 weeks' gain and the next 8 weeks' share this week's best with opposite "
        "signs, so pure noise already makes their ρ negative. The band comes from 200 "
        "simulated lifters with flat strength, your heavy-week pattern and your e1RM noise. "
        "Read: an observed ρ inside or above the band is no sign that a big gain is followed "
        "by a stall."
    )
    noise = _named(t["coupling"].drop("history")).with_columns(cs.float().round(2))
    names = {"rho": "ρ observed", "null_med": "noise ρ median", "null_lo": "noise 5%"}
    names |= {"null_hi": "noise 95%", "noise_sd_pct": "e1RM noise sd %"}
    st.dataframe(noise.rename(names), hide_index=True)
with tabs[4]:
    st.caption(
        "Of the weeks with 2+ days of the lift and a heavy best, the share that also has a "
        "gain 8 weeks later, by third of the habit. Read: shares that differ a lot between "
        "thirds mean weeks drop out unevenly (no heavy set later, time off), which can bias ρ."
    )
    share = (pl.col("with_outcome") * 100).round().cast(pl.Int64)
    rates = t["outcome_rate"].with_columns(cell=pl.format("{}% of {}", share, pl.col("weeks")))
    st.dataframe(_spread(_named(rates), "third", ("lo", "mid", "hi")), hide_index=True)
with tabs[5]:
    st.caption(
        "Each habit's ρ with the lift's other training habits held fixed at once, tested on "
        f"effective weeks. VIF is how much the habit moves with the others; over {TANGLED_VIF:g}"
        " it can't be told apart from them, so it's marked tangled and gets no p. Read: a habit"
        " that keeps its ρ here isn't just standing in for another habit."
    )
    joint = _named(t["joint_model"].drop("history")).with_columns(
        pl.when(pl.col("vif") > TANGLED_VIF).then(pl.lit("tangled")).alias("note"),
        cs.float().exclude("p").round(2),
        pl.col("p").round(4),
    )
    names = {"rho": "ρ", "lo": "ρ 95% low", "hi": "ρ 95% high", "n_eff": "effective weeks"}
    st.dataframe(joint.rename(names | {"vif": "VIF"}), hide_index=True)
with tabs[6]:
    st.caption(
        "Each training day's readiness score against how close that day's top sets came to the"
        " recent best (mean % of best across lifts). Low and high: the median % of best on days"
        " below and at or above the median score. Read: a ρ near 0 means the score didn't tell"
        " you how the session would go."
    )
    ready = t["readiness"].drop("history").with_columns(cs.float().round(2))
    names = {"n_dates": "training days", "n_eff": "effective days", "rho": "ρ"}
    names |= {"lo": "ρ 95% low", "hi": "ρ 95% high", "low_med": "low %", "high_med": "high %"}
    st.dataframe(ready.rename(names), hide_index=True)

st.caption(
    "Gain = change in the best heavy (≤6 reps) comp e1RM over 6 weeks, 8 weeks ahead. "
    "Only weeks with a heavy best over the 6 weeks to them and over the 6 weeks to 8 weeks "
    "later count, and ≥ 2 days of the lift "
    "in the last 4 weeks. Consecutive weeks overlap, so each ρ is tested on effective weeks "
    f"(fewer than calendar weeks), then Holm adjusts for all {ranking['p'].count()} habit and lift"
    " pairs: proven means Holm p under 0.05, a lead means p under 0.05 on its own. Only Since"
    " Aug 2019 can prove: All history is exploratory, so its links are leads. These are"
    " associations, not causes. After a peak the heavy best dips and climbs back, which"
    " flatters whatever comes in the rebuild; Confounds tests every link with that cycle"
    " taken out."
)
