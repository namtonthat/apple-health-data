"""Notes for Alex: the nightly insight tables written up as a brief for my coach."""

from __future__ import annotations

import polars as pl

from dashboard.export_insights import HISTORIES
from dashboard.lift_features import ALPHA, FEATURES, LIFTS, RECOVERY, now_text
from dashboard.lift_models import TANGLED_VIF

ENDS = ("lo", "hi")


def for_history(t: dict[str, pl.DataFrame], history: str) -> dict[str, pl.DataFrame]:
    return {
        name: df.filter(pl.col("history") == history) if "history" in df.columns else df
        for name, df in t.items()
    }


def _f(x: float | None, spec: str) -> str:
    return "—" if x is None else format(x, spec)


def _cycle_cell(r: dict) -> str:
    if r["p_cycle"] is None:
        return "—"
    verdict = "holds" if r["cycle_holds"] else "may be the cycle"
    return f"{verdict} (ρ {r['rho_cycle']:+.2f}, p {r['p_cycle']:.3f})"


def _habit(r: dict) -> str:
    return f"{r['lift'].title()} {FEATURES[r['feature']].lower()}"


def _names(rows: list[dict]) -> str:
    names = [_habit(r) for r in rows]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _lead(linked: pl.DataFrame) -> str:
    proven = linked.filter(pl.col("link") == "proven").to_dicts()
    leads = linked.filter(pl.col("link") == "lead").head(3).to_dicts()
    if proven:
        found = "; ".join(
            f"{_habit(r)} (ρ {r['rho']:+.2f}, Holm p {r['p_holm']:.3f})" for r in proven
        )
        return f"**Proven:** {found}." + (f" Leads, not proven: {_names(leads)}." if leads else "")
    if leads:
        are = "lead is" if len(leads) == 1 else "leads are"
        return f"No habit is proven yet; the strongest {are} {_names(leads)}."
    return "No habit is proven yet, and none is a lead."


def _now(now: pl.DataFrame) -> str:
    head = "#### Where each lift is now"
    if now.height:
        week, block = now["week"].max(), now["block"].max()
        head += f" (week of {week:%-d %b %Y}" + (f", Block {block})" if block else ")")
    lines = []
    for lift in LIFTS:
        rows = now.filter(pl.col("lift") == lift, pl.col("feature").is_not_null()).to_dicts()
        text = "; ".join(now_text(r) for r in rows) if rows else "no clear link yet"
        lines.append(f"- **{lift.title()}**: {text}")
    return "\n".join([head, "", *lines])


def _era(eras: pl.DataFrame, r: dict) -> str:
    rhos = eras.filter(pl.col("lift") == r["lift"], pl.col("feature") == r["feature"])["rho"]
    rhos = rhos.drop_nulls().to_list()
    return f"{sum(x * r['rho'] > 0 for x in rhos)} of {len(rhos)}" if rhos else "—"


def _joint(joint: pl.DataFrame, r: dict) -> str:
    rows = joint.filter(pl.col("lift") == r["lift"], pl.col("feature") == r["feature"])
    if rows.is_empty():
        return "—"
    j = rows.row(0, named=True)
    if j["vif"] is not None and j["vif"] > TANGLED_VIF:
        return "tangled"
    return "—" if j["p"] is None else f"ρ {j['rho']:+.2f}, p {j['p']:.3f}"


def _data(t: dict[str, pl.DataFrame], linked: pl.DataFrame) -> str:
    out = ["#### What the data says", ""]
    if linked.is_empty():
        out.append("Nothing lined up with the next 8 weeks clearly enough to show here.")
    else:
        out += [
            "Median gain over the next 8 weeks, by third of the habit:",
            "",
            "| Lift | Habit | Bottom third | Middle third | Top third | ρ (95% range) | Verdict"
            " | Cycle taken out | Eras with the same sign | Other habits fixed |",
            "|---|---|---|---|---|---|---|---|---|---|",
        ]
        for r in linked.to_dicts():
            verdict = "proven" if r["link"] == "proven" else "lead (not proven)"
            out.append(
                f"| {r['lift'].title()} | {FEATURES[r['feature']]}"
                f" | {_f(r['lo_med'], '+.1f')}% (≤ {_f(r['lo_ub'], '.2f')})"
                f" | {_f(r['mid_med'], '+.1f')}% (≤ {_f(r['mid_ub'], '.2f')})"
                f" | {_f(r['hi_med'], '+.1f')}%"
                f" | {r['rho']:+.2f} ({_f(r['rho_lo'], '+.2f')} to {_f(r['rho_hi'], '+.2f')})"
                f" | {verdict} | {_cycle_cell(r)} | {_era(t['by_era'], r)}"
                f" | {_joint(t['joint_model'], r)} |"
            )
        out += [
            "",
            "Typical weeks from each end (the lift tabs list more):",
            "",
            "| Lift | Habit | Third | 4 weeks to | Habit value | Best heavy e1RM then"
            " | 8 weeks later |",
            "|---|---|---|---|---|---|---|",
        ]
        for r in linked.to_dicts():
            for third in ENDS:
                weeks = t["typical_weeks"].filter(
                    pl.col("lift") == r["lift"],
                    pl.col("feature") == r["feature"],
                    pl.col("third") == third,
                )
                for w in weeks.head(1).to_dicts():
                    out.append(
                        f"| {r['lift'].title()} | {FEATURES[r['feature']]} | {third}"
                        f" | {w['week']:%-d %b %Y} | {w['value']:.2f} | {w['best_6w']:.1f} kg"
                        f" | {_f(w['best_after'], '.1f')} kg"
                        f" ({_f(w['gain_next_8w_pct'], '+.1f')}%) |"
                    )
    tested = t["ranking"].filter(pl.col("p").is_not_null())["feature"].to_list()
    quiet = [f for f in FEATURES if f in tested and f not in linked["feature"].to_list()]
    if quiet:
        out += ["", "No link on any lift: " + ", ".join(FEATURES[f] for f in quiet) + "."]
    return "\n".join(out)


def _recovery(weekly: pl.DataFrame, history: str) -> str:
    per_week = weekly.filter(pl.col("week") >= HISTORIES[history]).unique("week").sort("week")
    lines = []
    for f in RECOVERY:
        hits = per_week.drop_nulls(f) if f in per_week.columns else per_week.clear()
        if hits.height:
            lines.append(
                f"- {FEATURES[f]}: {hits[f][-1]:.0%} over the last 4 weeks, "
                f"{hits[f].mean():.0%} on average since {hits['week'][0]:%b %Y}."
            )
    return "\n".join(["#### Sleep and diet", "", *(lines or ["No sleep or diet logs yet."])])


def _readiness(r: pl.DataFrame) -> str:
    if r.is_empty() or r["p"][0] is None:
        body = "Too few training days with a full readiness score to test it."
    else:
        x = r.row(0, named=True)
        verdict = "lined up with" if x["p"] < 0.05 else "didn't predict"
        body = (
            f"The morning readiness score {verdict} my top sets. Across {x['n_dates']} training"
            f" days, sets came in at {_f(x['low_med'], '.0f')}% of my recent best on"
            f" lower-readiness days and {_f(x['high_med'], '.0f')}% on higher ones"
            f" (ρ {x['rho']:+.2f}, p {x['p']:.2f})."
        )
    return f"#### Readiness\n\n{body}"


def _blocks(blocks: pl.DataFrame) -> str:
    lines = []
    for b in blocks.sort("start").tail(3).to_dicts() if blocks.height else []:
        best = ", ".join(
            f"{lift} {_f(b[f'{lift}_best'], '.1f')} kg"
            + ("" if b[f"{lift}_change_pct"] is None else f" ({b[f'{lift}_change_pct']:+.1f}%)")
            for lift in LIFTS
        )
        lines.append(
            f"- Block {b['block']} ({b['weeks']} weeks, {_f(b['sessions_pw'], '.1f')} workout"
            f" days/wk): best heavy {best}."
        )
    return "\n".join(["#### Last blocks", "", *(lines or ["No training blocks yet."])])


def _ask(linked: pl.DataFrame) -> str:
    best = linked.unique("lift", keep="first", maintain_order=True)
    lines = []
    for r in best.sort(pl.col("lift").replace_strict(LIFTS, range(len(LIFTS)))).to_dicts():
        way = "up" if r["rho"] > 0 else "down"
        if r["cycle_holds"] is False:
            end = " (it may be the peak-and-rebuild cycle, not the habit: test it)."
        elif r["link"] == "proven":
            end = "."
        else:
            end = " (a lead, not proven: test it)."
        lines.append(f"- {r['lift'].title()}: push {FEATURES[r['feature']].lower()} {way}{end}")
    tail = (
        "Anything not listed is your call: my data shows no clear link either way."
        if lines
        else "Nothing is clear enough to ask for yet, so set the block by how I'm recovering."
    )
    return "\n".join(["#### Ask for the next block", "", *lines, *([""] if lines else []), tail])


def _counted(ranking: pl.DataFrame, history: str) -> str:
    weeks = ", ".join(
        f"{lift} {ranking.filter(pl.col('lift') == lift)['n'].max() or 0}" for lift in LIFTS
    )
    pairs = ranking.filter(pl.col("p").is_not_null()).height
    return (
        "#### How I counted\n\n"
        f"History: {history}. Eligible weeks (2+ days of the lift in the 4 weeks before, and a"
        " heavy best over the 6 weeks to it and over the 6 weeks to 8 weeks later):"
        f" {weeks}.\n\n"
        "Each habit's Spearman ρ with the next 8 weeks' gain is tested on effective weeks:"
        " neighbouring weeks share most of their windows, so together they count for less than"
        f" separate weeks would. Holm then adjusts for testing {pairs} habit and lift pairs at"
        " once. Proven means Holm's p is under 0.05; a lead is under 0.05 only on its own, so"
        " some leads are luck. Simulations in tests/test_lift_models.py check that a planted habit"
        " is found and that steady noise is called proven under 5% of the time. It runs higher"
        " (about 8% in a review simulation) when habit and gain swing together, as after time"
        " off, and small effects are easy to miss.\n\n"
        "Caveats: this is my own log, so it shows what went together, not what caused what."
        " After a peak my heavy best dips and climbs back, which flatters whatever I do in the"
        " rebuild. So each link is tested again with the cycle taken out (weeks since a top set"
        " within 2.5% of my best over the past year, and how far below my 26-week best I was);"
        ' "may be the cycle" means it no longer has p under 0.05 once that\'s done. Habits'
        " that move together (VIF over 10) can't be told apart, so the other-habits check marks"
        " them tangled."
    )


def alex_note(t: dict[str, pl.DataFrame], history: str) -> str:
    """The note for one history, from the tables `export_insights.build` makes."""
    h = for_history(t, history)
    cycle = h["partial_rho"].select("lift", "feature", "rho_cycle", "p_cycle")
    linked = (
        h["ranking"]
        .filter(pl.col("link").is_not_null())
        .join(cycle, on=["lift", "feature"], how="left")
        .with_columns(
            cycle_holds=pl.when(pl.col("p_cycle").is_not_null()).then(
                (pl.col("p_cycle") < ALPHA) & (pl.col("rho_cycle").sign() == pl.col("rho").sign())
            )
        )
        .sort("p")
    )
    return "\n\n".join(
        [
            _lead(linked),
            _now(h["where_now"]),
            _data(h, linked),
            _recovery(h["weekly"], history),
            _readiness(h["readiness"]),
            _blocks(h["block_report"]),
            _ask(linked),
            _counted(h["ranking"], history),
        ]
    )
