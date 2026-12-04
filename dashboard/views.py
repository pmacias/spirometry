"""The dashboard's pages, one function each (app.py puts them in the navigation; tests run
each one on its own with Streamlit's AppTest).

Diagnostic pages (TRIAGE.md section W): every number comes from a committed table in
results/ or triage/out_final/, or is simple arithmetic on one; each page says which. No
fits, no resampling. Readings from TRIAGE.md appear only in labelled quote boxes, verbatim,
with their section and tag (tests check each quote is in the doc). Interpretation is Phil's.
"""
import numpy as np
import pandas as pd
import streamlit as st

from spirometry import meta

import charts
import data
import diag_data as dd

PN = dd.patch_name

# ------------------------------------------------------------------------ shared words

GLOSSARY = {
    "pick rate": "**pick rate**: picked ÷ offered for one card, in percent. "
                 "**pp** = percentage points of pick rate.",
    "DiD": "**DiD** (difference-in-differences): the card's change in pick rate from before "
           "to after the release, minus the same change for its controls.",
    "control": "**control**: an unchanged card of the same character; the controls carry "
               "everything else that moved between the builds.",
    "placebo": "**placebo**: an unchanged card run through the same DiD as if it had been "
               "changed. Its true effect is zero, so it shows what \"nothing happened\" "
               "looks like.",
    "SE": "**SE** (standard error): the expected size of an estimate's error.",
    "clustered SE": "**clustered SE**: the SE from the fit, allowing offers in one run to be "
                    "related. It counts sampling error only.",
    "z": "**z**: an effect divided by its SE. With honest SEs and no real effect, z has "
         "sd 1 and lands within ±2 about 95% of the time.",
    "robust sd": "**robust sd**: 1.4826 × the median distance from the median. An sd that a "
                 "few extreme values can't inflate; honest z's have robust sd 1.",
    "calibration factor": "**calibration factor**: the robust sd of a patch's placebo z, "
                          "weeks 0-3: 4.10 for MP1, 2.67 for MP2. SE × factor is the "
                          "calibrated multiplicative SE.",
    "tau": "**τ** (tau): the spread, in pp, that unchanged cards show at a boundary beyond "
           "their sampling error. The calibrated additive SE is √(SE² + τ²).",
    "clear": "**clear**: |z| > 2 with the interval chosen on the page.",
    "weeks 0-3": "**weeks 0-3 (release week = week 0)**: the release week and the three "
                 "weeks after it; the primary horizon.",
    "toward": "**toward the change**: the effect signed so that positive = the way the change "
              "should push (a buff picked more, a nerf picked less).",
    "log-odds": "**log-odds**: effect ÷ (p(1 − p)), p the card's pick rate before; puts cards "
                "picked 5% and 50% of the time on one scale.",
    "meta-regression": "**dose-response line**: a weighted straight-line fit of effect on "
                       "size of change across tweaks (results/dose_response.csv).",
    "York slope": "**York slope**: a straight-line fit that allows for error in both x and "
                  "y, weighting each point by both SEs.",
    "band": "**ascension band**: A0-1, A2-6, A7-10 (the split of offers closest to thirds).",
    "broken line": "**broken line**: a straight line through a card's weekly gaps (weeks −6 to "
                   "3, weighted by 1/SE²) that may jump at week 0: gap = a + s × week + d "
                   "after the release. **d** is the jump (step) at the release, in pp; "
                   "**s** the slope through it, in pp per week.",
    "trend part": "**trend part s × Δ**: the slope times Δ, the distance in weeks between "
                  "the mean offer times of the card's before and after blocks: what a steady "
                  "trend alone would give the DiD. d is the step part.",
    "two slopes + step": "**two slopes + step** (triage AB): gap = a + s × week before the "
                         "release and a + d + (s + c) × week from week 0, fitted by GLS on the "
                         "weekly cells' full clustered covariance: a step d and a slope that "
                         "may change by c after the release (a spike that fades).",
    "scaled drop": "**T_step, T_trend, T_fade** (triage AB): how much the fit improves (drop in "
                   "χ², divided by the patch's weekly-shock factor φ) when one term is added: "
                   "a step to a line, a slope to a step, a change of slope to line + step. Pure "
                   "noise gives about 1 on average; above 3.84 happens 5% of the time by chance.",
    "interval": "**interval** on charts: the effect ± 2 of the chosen SE, so a bar clears 0 "
                "exactly when the tweak is clear.",
}

# Readings quoted from the docs: key -> (doc, section, tag, verbatim text).
QUOTES = {
    "S_counts": ("TRIAGE.md", "S", "[computed; the reading is inferred]",
                 "Taken as they are, the additive rules would count 8 of 26 and 0 of 17 "
                 "against the headline's 13 of 26 and 2 of 17. All seven tweaks that change "
                 "verdict lose it, six of them Commons with many offers, which is the region "
                 "where the additive error is too wide and the multiplicative one too narrow."),
    "S_neither": ("TRIAGE.md", "S", "[computed; the reading is inferred]",
                  "The multiplicative rule fails the other way, as expected: its z widens "
                  "with offers (Spearman +0.29 in both patches), and in the first patch's top "
                  "sixth a quarter of unchanged cards pass |z| > 2. So neither rule is honest "
                  "across the range of offers."),
    "V_shake": ("TRIAGE.md", "V", "[inferred]",
                "So V adds to R: the card changes do move the changed cards on beta, by at "
                "least as much as on stable. But they do not make the release shake. The "
                "shake goes with the release and with who is playing."),
    "R_gap": ("TRIAGE.md", "R", "[inferred]",
              "The boundary with no card change and a 44-day gap is at 2.69 pp; Q measured "
              "the same boundary with v0.103.2's last three weeks as the before block and "
              "got 1.2. The difference is where the before block sits: R's is the three weeks "
              "right after a major update."),
    "C_meta": ("TRIAGE.md", "C", "[computed numbers; inferred mechanism]",
               "The placebo miscalibration matters a lot for per-tweak \"clearly nonzero\" "
               "counts and hardly at all for the meta-regression."),
    "V_pooled": ("TRIAGE.md", "V (Review of PR #10)", "POST HOC",
                 "The pooled 0.58 is carried by the four patch-1 windows, which hold the "
                 "largest beta effects and fall below R's 3,000-run rule. Patch 2 alone gives "
                 "0.17 [−0.24, 1.12], not informative."),
    "V_population": ("TRIAGE.md", "V", "[inferred]",
                     "With the stable effects reweighted to beta's ascension mix (two-thirds "
                     "A7–10), the slope is 0.81 and its interval holds 1. That uses part 1's "
                     "band effects and is descriptive."),
    "V_floor": ("TRIAGE.md", "V (Review of PR #10)", "POST HOC",
                "Clear counts across branches mix effect size with the noise floor. The "
                "slope, which carries both branches' errors, is the like-for-like "
                "comparison."),
    "V_ascension": ("TRIAGE.md", "V", "[computed]",
                    "First, beta players play high ascensions: two thirds of patch-2 beta "
                    "offers are at A7–10, against a third on stable. Second, at both stable "
                    "releases the offers shift toward high ascension in the after block."),
    "S_add_fails": ("TRIAGE.md", "S (Part 1, reading)", "[inferred]",
                    "How it fails: the top bin, low, in both patches. The most-offered sixth "
                    "has a robust sd of 0.67 and 0.60, and none of its 77 pairs reaches "
                    "|z_add| > 2. Those bins are entirely Commons, and R found Commons have "
                    "the smallest τ in pp (2.84 and 1.91 against 3.35 and 2.44). So one τ per "
                    "patch is too large for exactly the cards with the smallest SEs."),
    "S_mult_fails": ("TRIAGE.md", "S (Part 1, reading)", "[inferred]",
                     "The multiplicative rule fails the trend, as expected. Its z widens with "
                     "offers in both patches, from 0.57 and 0.51 in the thinnest bin to 1.35 "
                     "(first, top bin) and 1.58 (second, bin 5). The factor is right on "
                     "average and wrong at both ends: too wide an error for thin cards, too "
                     "narrow for well-measured ones."),
    "C_drift": ("TRIAGE.md", "C (hypotheses table, same pseudo card in both patches, 95 "
                "cards, corr +0.45)", "[computed]",
                "Card-level drift persists across windows months apart: cards trend."),
    "I_reading": ("TRIAGE.md", "I (1,873-page run)", "[inferred]",
                  "The number of large fake effects is exactly what unchanged cards show in "
                  "that period."),
}


def header(title, question, look_first):
    st.title(title)
    st.markdown(f"**The question:** {question}  \n**Look first at:** {look_first}")


def terms(*keys):
    st.caption("Terms on this page.  \n" + "  \n".join(GLOSSARY[k] for k in keys))


def how_to_read(mark, nothing, example, analogy=None, extra=None):
    with st.expander("How to read this"):
        st.markdown(f"- **One mark:** {mark}\n- **If nothing happened:** {nothing}\n"
                    f"- **Example from the data:** {example}"
                    + (f"\n- **Analogy:** {analogy}" if analogy else "")
                    + (f"\n- {extra}" if extra else ""))


def triage_box(key):
    doc, section, tag, text = QUOTES[key]
    where = f"section {section}" if doc == "TRIAGE.md" else doc
    st.info(f"**What the triage said, {where}, {tag}**\n\n> {text}\n\n"
            "*Quoted from TRIAGE.md; not the dashboard's own reading.*")


def source(text):
    st.caption(f"**Numbers from:** {text}")


def rel(path):
    """A table's path relative to the repo, or as given when it is outside it."""
    try:
        return str(path.relative_to(dd.ROOT))
    except ValueError:
        return str(path)


def missing(*names):
    """Show a message and return True if any of the named diag tables is missing."""
    gone = dd.require(*names)
    if gone:
        st.warning("This page needs " + ", ".join(f"`{rel(dd.TABLES[n])}`"
                                                  for n in gone)
                   + ", which is missing; the page is disabled.")
    return bool(gone)


def interval_choice(key):
    return st.radio("Interval", dd.INTERVALS, horizontal=True, key=key,
                    help="  \n".join(f"{k}: {v}" for k, v in dd.INTERVAL_HELP.items()))


def results():
    """data.load()'s tables (results/, else results_sample/), checked for sealed builds."""
    D = data.load()
    for k, v in D.items():
        if isinstance(v, pd.DataFrame):
            dd.assert_open_frame(v, k)
    return D


def sample_banner(D, also_triage=False):
    if D["is_sample"]:
        st.warning("**SAMPLE DATA.** The results/ tables here are synthetic "
                   "(`scripts/make_sample_results.py`), not results. Run "
                   "`python -m spirometry.export` to show the real tables."
                   + (" The triage tables on this page are the real committed ones, so "
                      "sample tweaks won't match them." if also_triage else ""), icon="⚠️")


def patch_title(D, patch):
    prd = D["pick_rate_did"]
    w = prd.loc[prd.patch == patch, "window"]
    w = w.iloc[0].replace("->", "→") if len(w) else ""
    return f"{PN(patch)} ({w})" if w else PN(patch)


def pick(df, col, value):
    """The first row where df[col] == value, else the first row (sample data), else None."""
    if df is None or df.empty:
        return None
    r = df[df[col] == value]
    return (r if len(r) else df).iloc[0]


# ------------------------------------------------------------- 1. patch scorecard

def scorecard():
    D = results()
    header("Patch scorecard",
           "for each major update, which card changes moved their card's pick rate, and "
           "how many of them are clear once the errors are calibrated?",
           "the count line under each chart, then switch the interval and watch it move.")
    sample_banner(D)
    terms("pick rate", "DiD", "control", "weeks 0-3", "toward", "clustered SE",
          "calibration factor", "tau", "z", "clear", "interval")
    interval = interval_choice("score_interval")
    eff = dd.weeks03(D["pick_rate_did"], interval)
    lim = charts.robust_limit(eff.toward_lo, eff.toward_hi, eff.toward_pp) if len(eff) else 1
    for patch, g in eff.groupby("patch", sort=False):
        st.altair_chart(charts.forest_signed(
            g, f"{patch_title(D, patch)}: weeks 0-3 effects, toward the change", [-lim, lim],
            ["effect on pick rate, toward the change (pp)",
             "positive = moved the way the change pushes: a buff that raised the pick rate "
             "or a nerf that lowered it shows as positive"]), width="stretch")
        d = g[g.toward_change.notna()]
        st.markdown(f"**{PN(patch)}, {interval}:** {int(g.clear.sum())} of {len(g)} tweaks "
                    f"clear (|z| > 2); {int((d.clear & (d.toward_pp > 0)).sum())} of the "
                    f"{int(d.clear.sum())} clear ones with a single direction point toward "
                    "the change.")
    ex = pick(eff, "card_id", "PARRY")
    how_to_read(
        "a dot is one card change (tweak); the bar is the effect ± 2 of the chosen SE. "
        "Filled dot = clear, open dot = not. Blue = buff, orange = nerf, grey = mixed "
        "direction (one number up, another down), drawn with its raw sign. Signed toward "
        "the change: a nerf that lowered the pick rate shows as positive. A bar too wide "
        "for the axis is cut at its end and marked off-scale with its true end.",
        "dots scattered around 0, about 1 in 20 bars missing 0 by chance, and as many "
        "clear dots left of 0 as right of it.",
        (f"{ex.label} ({PN(ex.patch)}): {ex.toward_pp:+.1f} pp toward the change, chosen SE "
         f"{ex.se_pp:.2f} pp, z {ex.z:+.1f}." if ex is not None else "—"),
        extra="Raw clustered bars are narrow because they count sampling error only; the "
              "placebos show the real spread is larger (see What nothing looks like).")
    st.subheader("Summary")
    st.dataframe(dd.scorecard_table(eff), hide_index=True, width="stretch")
    st.caption("Clear = |z| > 2 under the chosen interval. \"With a single direction\" and "
               "the median leave out mixed-direction and upgrade-only tweaks (the export's "
               "toward_change rule). The median is a plain median of the signed effects.")
    source("results/pick_rate_did.csv (beta_h, se_h, change, toward_change); factors from "
           "export.PLACEBO_FACTORS_H3; τ from triage/out_final/q_tau.csv. Arithmetic: z, "
           "counts, median.")
    triage_box("S_counts")
    with st.expander("Table"):
        st.dataframe(eff[["label", "patch", "character", "kind", "beta_pp", "toward_pp",
                          "se_pp", "z", "clear", "clearly_nonzero_h_cal"]].assign(
            patch=eff.patch.map(PN)), hide_index=True, width="stretch")


# ------------------------------------------------------- 2. what nothing looks like

Z_KINDS = {"raw z (clustered SE)": "z", "z ÷ calibration factor": "z_mult",
           "additive z, √(SE² + τ²)": "z_add_all"}


def nothing():
    D = results()
    header("What nothing looks like",
           "how spread out are the z's of unchanged cards (placebos), and where do the real "
           "card changes sit against that spread?",
           "the grey histogram against the black sd-1 curve; then the blue ticks below.")
    sample_banner(D, also_triage=True)
    terms("placebo", "pick rate", "DiD", "weeks 0-3", "clustered SE", "z", "robust sd",
          "calibration factor", "tau")
    if missing("s_placebo_z", "q_tau"):
        return
    kind = st.radio("z shown", list(Z_KINDS), horizontal=True, key="nothing_z")
    col = Z_KINDS[kind]
    s = dd.load("s_placebo_z")
    tz = dd.treated_z(D["pick_rate_did"])
    lim = 12.0 if col == "z" else 6.0
    cols = st.columns(2)
    for c, patch in zip(cols, ["first", "second"]):
        p, t = s[s.patch == patch], tz[tz.patch == patch]
        with c:
            st.altair_chart(charts.placebo_hist(
                p, t, col, 0.5 if col == "z" else 0.25, (-lim, lim),
                f"{PN(patch)}: {len(p)} placebo pairs, weeks 0-3"), width="stretch")
            st.markdown(f"Robust sd of placebo z: **{dd.robust_sd(p[col]):.2f}** "
                        f"(honest: 1.00). Treated tweaks: {len(t)}, robust sd "
                        f"{dd.robust_sd(t[col]):.2f}; |z| > 2 for {int((t[col].abs() > 2).sum())}"
                        f" treated and {(p[col].abs() > 2).mean():.0%} of placebos.")
    ex = s[(s.patch == "first")]
    big = ex.iloc[ex.z.abs().argmax()] if len(ex) else None
    how_to_read(
        "a grey bar counts placebo pairs (an unchanged card in one patch window) whose z falls "
        "in that bin; the black curve is what honest z's would give (sd 1), scaled to the "
        "same number of pairs; each blue tick below is one real card change.",
        "the grey bars would sit under the black curve, with robust sd near 1. Real card "
        "changes that did something would show as ticks far outside the grey.",
        (f"the widest MP1 placebo is {dd.display_name(big.pseudo_card)} ({big.color}), raw z "
         f"{big.z:+.1f}: an unchanged card that 'moved' {big.beta_pp:+.1f} pp. Divided by "
         f"4.10 it is {big.z_mult:+.1f}." if big is not None else "—"),
        analogy="the placebos are a thermometer in a glass of water at a known temperature. "
                "If it reads 4 degrees off, every reading from that thermometer needs the "
                "same correction; the calibration factor is that correction.",
        extra="The ÷ factor view has robust sd exactly 1 by construction (the factor is the "
              "placebos' own robust sd). Values beyond the axis are piled at its ends.")
    source("triage/out_final/s_placebo_z.csv (z, z_mult, z_add_all: 463 pairs, one per "
           "window and pseudo card); treated z from results/pick_rate_did.csv (beta_h / "
           "se_h, ÷ factor, additive with q_tau.csv's τ). Arithmetic: robust sd, shares.")
    triage_box("S_neither")


# --------------------------------------------------- 2b. unchanged cards that moved

X_AXIS = "effect on pick rate (pp), after minus before, net of controls"
CALIBRATED_NOTE = ("the calibration factor and τ were set from these same placebos, so few or "
                   "none are expected to pass; read which cards come closest, not how many "
                   "pass.")


def offenders():
    header("Unchanged cards that moved",
           "Which unchanged cards show the largest effects against their error bars, and do "
           "they have something in common?",
           "the raw view, then which characters and rarities the rows come from.")
    terms("placebo", "pick rate", "DiD", "control", "weeks 0-3", "clustered SE", "z",
          "clear", "robust sd", "calibration factor", "tau")
    if missing("s_placebo_z", "q_tau"):
        return
    c1, c2, c3 = st.columns([4, 2, 2])
    with c1:
        interval = interval_choice("off_interval")
    with c2:
        cut_label = st.radio("Show pairs with", list(dd.OFFENDER_CUTS), horizontal=True,
                             key="off_cut", help="Phil asked for the worst offenders "
                             "(|z| ≥ 4); the lower cuts are for context.")
    with c3:
        show_all = st.checkbox("show all unchanged cards", key="off_all",
                               help="Adds the pairs below the cut, in grey.")
    cut = dd.OFFENDER_CUTS[cut_label]
    s = dd.placebo_offenders(interval, cut)
    dd.check_privacy(s, "placebo offenders")
    dd.assert_open_frame(s, "placebo offenders")
    st.caption(f"This page's cut is {cut_label} under the chosen interval; \"clear\" "
               "elsewhere is |z| > 2. Raw sign: there is no change to point toward.")
    shown = s if show_all else s[s.passes]
    lim = charts.robust_limit(shown.lo, shown.hi, shown.beta_pp) if len(shown) else 1.0
    calibrated = interval != "raw clustered"
    for patch in ["first", "second"]:
        p, d = s[s.patch == patch], shown[shown.patch == patch]
        st.subheader(f"{PN(patch)}: {len(p)} unchanged cards, weeks 0-3")
        k = int(p.passes.sum())
        if k == 0:
            big = p.loc[p.z_sel.abs().idxmax()]
            st.markdown(f"**{PN(patch)}:** no unchanged card reaches {cut_label} under this "
                        f"interval; the largest |z| is {big.z_sel:+.2f} ({big.card}, "
                        f"{big.character}).")
        if len(d):
            st.altair_chart(charts.forest_placebo(
                d, f"{PN(patch)}: unchanged cards, effect ± 2 × {interval} SE", lim, X_AXIS,
                cut_label), width="content")
        st.markdown(f"**{PN(patch)}, {interval}:** {k} of {len(p)} unchanged cards with "
                    f"{cut_label}.")
        st.caption("Per character window: " + "; ".join(
            f"{ch} {int(g.passes.sum())} of {len(g)}"
            for ch, g in p.groupby("character")) + ".")
        if calibrated:
            st.caption("Under the calibrated intervals: " + CALIBRATED_NOTE)
    big = s.loc[s.z.abs().idxmax()]
    how_to_read(
        "one row is one unchanged card in one character's window, run through the DiD as if "
        "it had been changed (weeks 0-3). The dot is its effect in pp, the bar ± 2 of the "
        "chosen SE. Colour and shape give the rarity; grey rows (with the checkbox) are "
        "below the cut. \"(upgraded)\": the card is fitted on upgraded offers only. A bar "
        "too wide for the axis is cut at its end and marked off-scale with its true end.",
        "bars crossing zero. If the SEs were honest and the shake were normal, about 1 pair "
        "in 16,000 would pass |z| = 4, so none of these 463 would be expected to.",
        f"{big.card} ({big.character}, {PN(big.patch)}, {big.rarity}, "
        f"{int(big.n_treated_offers):,} offers): effect {big.beta_pp:+.2f} pp, raw clustered "
        f"SE {big.se_raw:.2f} pp, so raw z {big.z:+.2f}. With the calibrated multiplicative "
        f"SE ({big.se_mult:.2f} pp) z is {big.z_mult:+.2f}; with the additive SE "
        f"({big.se_add:.2f} pp, τ {big.tau_all:.2f}) z is {big.z_add_all:+.2f}. It has the "
        "largest raw |z| in the table.")

    st.subheader("Where the passing pairs are")
    st.markdown(f"**By character window** ({cut_label}, {interval}): positive and negative "
                "count the passing pairs by the sign of their effect.")
    st.dataframe(dd.offenders_by_character(s), hide_index=True, width="stretch")
    c1, c2 = st.columns(2)
    with c1:
        st.markdown("**By rarity**")
        st.dataframe(dd.offenders_by_cell(s, "rarity"), hide_index=True, width="stretch")
    with c2:
        st.markdown("**By offer bin** (1 = fewest offers, 6 = most; s_placebo_z.csv's "
                    "bin_offers, the sixths of triage S)")
        st.dataframe(dd.offenders_by_cell(s, "bin_offers"), hide_index=True, width="stretch")
    st.caption("Share passing = passing ÷ pairs in the cell, so cells of different sizes can "
               "be compared.")

    st.subheader("Repeat offenders")
    rep = dd.repeat_offenders(s)
    n, r = dd.cross_patch_corr(s)
    if len(rep):
        st.markdown(f"Unchanged cards with {cut_label} ({interval}) in **both** MP1 and MP2 "
                    f"(same character, same fit): **{len(rep)}**.")
        st.dataframe(rep, hide_index=True, width="stretch")
    else:
        st.markdown(f"No unchanged card has {cut_label} ({interval}) in both MP1 and MP2.")
    st.markdown(f"Correlation of a card's raw z between MP1 and MP2: **{r:+.2f}** over the "
                f"**{n}** cards with an all-offers fit in both (arithmetic on "
                "s_placebo_z.csv: a plain Pearson correlation, matched by pseudo card as "
                "TRIAGE.md section C does; C reported +0.45 for 95 cards on older tables). "
                "The multiplicative z gives the same value, since it is the raw z ÷ one "
                "factor per patch.")
    source("triage/out_final/s_placebo_z.csv (beta_pp, se_pp, z, z_mult, z_add_all, tau_all, "
           "rarity, fit_on, n_treated_offers, bin_offers: 463 pairs, one per window and "
           "pseudo card); factors from export.PLACEBO_FACTORS_H3; τ from q_tau.csv (equal to "
           "tau_all on every row). Arithmetic: SE × factor, √(SE² + τ²), z, counts, shares, "
           "one correlation.")
    triage_box("S_add_fails")
    triage_box("S_mult_fails")
    triage_box("C_drift")
    with st.expander("Gate (s_placebo_z.csv against the counts checked by hand)"):
        g = pd.DataFrame(dd.offenders_gate())
        if not g.ok.all():
            st.error("A gate check fails: the table doesn't reproduce a hand-checked count.")
        st.dataframe(g, hide_index=True, width="stretch")
    with st.expander("Table"):
        st.dataframe(s[["patch_name", "character", "card", "rarity", "fit_on",
                        "n_treated_offers", "bin_offers", "beta_pp", "se_raw", "se_mult",
                        "se_add", "z", "z_mult", "z_add_all", "tau_all", "z_sel", "passes"]]
                     .sort_values("z_sel", key=abs, ascending=False),
                     hide_index=True, width="stretch")


# ------------------------------------------------------- 2c. jump or trend (triage AA)

def jump_trend():
    header("Jump or trend",
           "for each unchanged card run as a placebo, does its gap to the controls jump at "
           "the release, or drift steadily through it?",
           "the strip of all placebo pairs; click a dot to see that card's weeks below.")
    terms("placebo", "pick rate", "control", "weeks 0-3", "clustered SE", "z", "broken line",
          "trend part", "two slopes + step", "scaled drop")
    if missing("aa_weekly", "aa_fits"):
        return
    has_ab = dd.available("ab_fits") and dd.available("ab_tests")
    fake = st.checkbox("add the fake patch (v0.103.2 → v0.103.3, no card changes)",
                       key="jt_fake", help="Unchanged cards across a release that changed "
                       "no card (triage I and AA part 4). Not a placebo of a real window.")
    pairs = dd.jump_trend_pairs(include_fake=fake)
    dd.check_privacy(pairs, "jump or trend pairs")
    dd.assert_open_frame(pairs, "jump or trend pairs")
    default = dd.default_pair(pairs)
    counts = "; ".join(f"{p} {len(g)}" for p, g in pairs.groupby("patch_name", sort=False))
    ev = st.altair_chart(charts.jump_trend_strip(
        pairs, default, f"Placebo pairs by patch and character ({counts})"),
        on_select="rerun", selection_mode="pair", key="jt_strip", width="stretch")
    chosen = default
    try:
        picked = ev.selection.get("pair", []) if ev else []
        if picked and picked[0].get("pair_id") in set(pairs.pair_id):
            chosen = picked[0]["pair_id"]
    except AttributeError:
        pass
    r = pairs.set_index("pair_id").loc[chosen]
    lss = st.checkbox("also draw two slopes + step (triage AB, dashed)", key="jt_lss",
                      disabled=not has_ab,
                      help="Adds the fit with a step at the release and a slope that may "
                      "change after it (a spike that fades). Needs triage/out_final/"
                      "ab_fits.csv and ab_tests.csv.")
    cells, line, fit = dd.jump_trend_weekly(chosen, lss=lss and has_ab)
    dd.check_privacy(cells, "jump or trend weekly")
    dd.assert_open_frame(cells, "jump or trend weekly")
    st.subheader(f"{r.card} ({r.character}, {r.patch_name})")
    st.altair_chart(charts.jump_trend_weekly(
        cells, line, f"{r.card}: gap to controls by week, 95% clustered intervals"),
        width="stretch")
    if fit is not None and np.isfinite(fit.d):
        st.markdown(
            f"Placebo DiD (weeks 0-3): **{r.beta_pp:+.2f} pp**, raw z **{r.z:+.2f}**. "
            f"Broken line (weeks {fit.weeks_used.replace(' ', ', ')}): step d "
            f"**{fit.d:+.2f} pp** (SE {fit.se_d:.2f}), slope s **{fit.s:+.2f} pp/week** "
            f"(SE {fit.se_s:.2f}), Δ {fit.delta_weeks:.2f} weeks, so trend part s × Δ "
            f"**{fit.trend_pp:+.2f} pp**; d + s × Δ = {fit.step_plus_trend_pp:+.2f} pp. "
            f"Lack of fit χ²/df {fit.chi2_df:.2f} on {int(fit.dof)} df.")
    else:
        st.markdown("No broken line for this pair (too few weeks on a side).")
    if has_ab and np.isfinite(r.T_step_scaled):
        st.markdown(
            f"Nested tests (triage AB, χ² drop ÷ φ, 1 df each; chance gives about 1, and "
            f"above 3.84 one time in 20): needs a step beyond a line, T_step "
            f"**{r.T_step_scaled:.1f}**; a trend beyond a step, T_trend "
            f"**{r.T_trend_scaled:.1f}**; a change of slope after the release, T_fade "
            f"**{r.T_fade_scaled:.1f}**.")
    st.caption("Default selection: the largest |z| in MP1. SEs of d and s use the weekly "
               "cells' full clustered covariance (aa_fits.csv also has the naive ones). "
               "TRIAGE AB: T_trend failed its known-answer check in MP1 and MP2 (a fade "
               "can pass as a trend), so it gets no reading there.")
    how_to_read(
        "a dot is one unchanged card in one character's window, at its placebo z (weeks "
        "0-3). Below, a dot is that card's gap to its controls in one week, relative to the "
        "week before the release (week −1, the open square at 0); the bar is its 95% "
        "clustered interval; the black segments are the fitted broken line, one before and "
        "one from week 0.",
        "the weekly dots would scatter around 0 within their bars on both sides of the "
        "dashed line, and the strip's dots would sit mostly within ±2.",
        f"{r.card}: d {fit.d:+.2f} pp against a trend part of {fit.trend_pp:+.2f} pp."
        if fit is not None and np.isfinite(fit.d) else "—",
        extra="Each build's own weeks only: offers of an old build played after the "
              "release are left out, so week 0 onward is the new build. The broken line is "
              "fitted on weeks −6 to 3; later weeks are shown, not fitted.")
    source("triage/out_final/aa_fits.csv (z, beta_pp, d, s, a, se_d, se_s, delta_weeks, "
           "trend_pp, weeks_used; spec weeks -6..3) and triage/out_final/aa_weekly.csv "
           "(coef_pp, se_pp, n_offers by week). Arithmetic: ± 1.96 SE, the line a + s × week "
           "+ d at the fitted weeks. Card names: reference/patch_notes_cards.csv where it "
           "names the card. Triage AB: triage/out_final/ab_fits.csv (LSS_a, LSS_s, LSS_d, "
           "LSS_c; the dashed line a + s × week, plus d + c × week from week 0) and "
           "triage/out_final/ab_tests.csv (T_step_scaled, T_trend_scaled, T_fade_scaled).")


# ------------------------------------------------------------ 3. where the shake lives

def shake():
    header("Where the shake lives",
           "at which kinds of boundary do unchanged cards shift their pick rate, and by how "
           "much?",
           "the purple and gold rows (stable releases) against the blue (within beta) and "
           "orange (stable players vs beta players).")
    terms("placebo", "control", "pick rate", "tau", "weeks 0-3", "z", "calibration factor")
    if missing("v_beta_placebo_boundaries", "q_tau", "r_posthoc_boundary"):
        return
    units = st.checkbox("Also show each character's within-beta unit (r_unit_tau.csv)",
                        key="shake_units")
    rows = dd.shake_rows(with_units=units)
    st.altair_chart(charts.shake(rows, "Placebo τ by kind of boundary (pp, 95% interval)"),
                    width="stretch")
    fc = dd.fake_patch_counts()
    if fc is not None:
        st.markdown(
            f"**Fake patch v0.103.2 → v0.103.3** (no card changed; the 14 MP2 line tweaks "
            f"fit with v0.103.2 as before and v0.103.3 as after, weeks 0-3): "
            f"**{fc['raw']} of {fc['n']}** clear with raw SEs and **{fc['cal']} of "
            f"{fc['n']}** at factor {fc['factor']:.2f}; MP2's placebo spread predicts "
            f"{fc['pred_raw']:.1f} and {fc['pred_cal']:.1f} of {fc['n']}. Slope of the fake "
            "effects on the eventual dose: **−0.01 ± 0.18** (final tables; quoted from "
            "SPIROMETRY.md, open question 10, not recomputed here).")
    how_to_read(
        "a dot is one boundary's τ (or, with the checkbox, one character's), with its 95% "
        "interval; hover for the design, units, placebo pairs and runs per block.",
        "every τ near 0: unchanged cards keep their pick rate relative to their character "
        "across the boundary, apart from sampling error.",
        _shake_example(rows),
        extra="Two designs for the stable releases. **Q design**: the placebos the "
              "calibration uses (whole before build against the after build's weeks 0-3). "
              "**R design**: 21-day blocks, the first three weeks of each build, as the beta "
              "windows use; the fake patch has only this one, so compare it with the R rows. "
              "**Earlier run (1,873-page tables, TRIAGE.md section I):** fake slope +0.05 ± "
              "0.18, 6 of 14 clear raw and 2 of 14 at factor 2.09 (the all-weeks MP2 factor "
              "of that run), against a placebo prediction of 6.1 and 2.0. Superseded by the "
              "final-table numbers above.")
    source("v_beta_placebo_boundaries.csv (designs beta and cross-branch), r_unit_tau.csv "
           "(open beta units, sealed builds dropped), q_tau.csv (all pairs, pp), "
           "r_posthoc_boundary.csv (R design), i_fake_patch.csv and s_placebo_z.csv (fake "
           "patch counts and predictions: share × 14). Runs per block are sums over the "
           "row's characters (v_counts.csv; r_unit_tau.csv for R rows).")
    triage_box("V_shake")
    triage_box("R_gap")
    triage_box("I_reading")
    with st.expander("Table"):
        st.dataframe(rows, hide_index=True, width="stretch")


def _shake_example(rows):
    def get(sub):
        r = rows[rows.row.str.contains(sub, regex=False)]
        return r.iloc[0] if len(r) else None
    a, b = get("BP6 → BP7"), get("v0.99.1 → BP1")
    if a is None or b is None:
        return "—"
    return (f"within beta, BP6 → BP7 has τ {a.tau:.2f} pp over {int(a.n_units)} characters; "
            f"the switch from stable v0.99.1 to BP1 has τ {b.tau:.2f} pp.")


# ---------------------------------------------------------------- 4. dose-response

def dose_response():
    D = results()
    header("Dose-response, calibrated",
           "do bigger changes move pick rates more, and how much do the calibrated errors "
           "change what each point says?",
           "the fitted line of each patch against its points, then switch the interval.")
    sample_banner(D)
    terms("pick rate", "weeks 0-3", "log-odds", "meta-regression", "clustered SE",
          "calibration factor", "tau", "interval")
    dr = D["dose_response"]
    dr = dr[dr.horizon == "weeks 0-3"]
    c1, c2 = st.columns(2)
    with c1:
        interval = interval_choice("dose_interval")
    with c2:
        models = list(dict.fromkeys(dr.model))
        model = st.selectbox("Fitted line (results/dose_response.csv, weeks 0-3)", models,
                             index=models.index("slope per patch") if "slope per patch"
                             in models else 0)
    prd = D["pick_rate_did"]
    upg = prd.upgrade_only == "yes"
    pts = prd.assign(x=np.where(upg, prd.dose_x_upgraded, prd.dose_x), y=prd.beta_lo_h)
    pts = pts[pts.x.notna() & pts.y.notna()].copy()
    pts["se"] = dd.calibrated_se(pts.se_lo_h, pts.patch, interval, scale="log-odds")
    tau2 = float(dr[dr.model == model].tau2.iloc[0]) if len(dr[dr.model == model]) else 0.0
    pts = pts.assign(y_lo=pts.y - 2 * pts.se, y_hi=pts.y + 2 * pts.se,
                     weight=1 / (pts.se ** 2 + tau2),
                     on_line=(pts.mixed_direction != "yes") & (pts.upgrade_only != "yes"),
                     kind=np.where(pts.upgrade_only == "yes", "upgrade only (x = upgrade)",
                                   np.where(pts.mixed_direction == "yes",
                                            "mixed direction (x = main number)",
                                            "on the line")))
    coefs = dr[dr.model == model].set_index("term").coef.to_dict()
    xs = np.linspace(min(pts.x.min(), 0) - 0.05, max(pts.x.max(), 0) + 0.05, 50)
    if model == "one slope":
        lines = pd.DataFrame(dict(x=xs, y=meta.predict(coefs, model, xs, 0),
                                  patch="all tweaks"))
    else:
        lines = pd.concat([pd.DataFrame(dict(x=xs, y=meta.predict(coefs, model, xs, sec),
                                             patch=p)) for p, sec in [("first", 0),
                                                                      ("second", 1)]],
                          ignore_index=True)
    st.altair_chart(charts.dose_cal(pts, lines, f"Dose-response, weeks 0-3, {interval} "
                                                f"error bars"), width="stretch")
    st.caption(f"Lines: the committed fit ({model}), weighted by clustered SEs and its own "
               f"τ² ({tau2:.3f} log-odds²); not refitted here. Bars: ± 2 of the chosen SE. "
               "Point size: weight 1/(chosen SE² + that τ²). Open points are off the line: "
               "mixed-direction tweaks (no single size) at their main number's x, "
               "upgrade-only tweaks at the upgraded card's change.")
    ex = pick(pts, "card_id", "PARRY")
    how_to_read(
        "a point is one tweak: x = how big the change was (direction × ln(new ÷ old)), "
        "y = its weeks 0-3 effect in log-odds; the line is the patch's fitted "
        "dose-response.",
        "a flat line at 0, points scattered around it with no tilt.",
        (f"{ex.label} ({PN(ex.patch)}): x {ex.x:+.2f}, effect {ex.y:+.2f} log-odds, chosen SE "
         f"{ex.se:.3f}." if ex is not None else "—"),
        extra="Calibrated refits of the line itself are in TRIAGE.md section C (not shown "
              "here: this page draws only committed fits).")
    st.subheader("Fitted coefficients (weeks 0-3)")
    st.dataframe(dr.drop(columns=["horizon", "term"]), hide_index=True, width="stretch")
    source("results/pick_rate_did.csv (beta_lo_h, se_lo_h, dose_x), results/dose_response.csv "
           "(lines, τ²), q_tau.csv (log-odds τ for the additive SE). Arithmetic: SE × factor, "
           "√(SE² + τ²), weights.")
    triage_box("C_meta")


# ----------------------------------------------------------------- 5. beta vs stable

def beta_vs_stable():
    header("Beta vs stable",
           "does the same card change move the card as much on the beta branch as it later "
           "did on stable?",
           "the points against the dotted y = x line, then the solid York line.")
    terms("pick rate", "DiD", "placebo", "weeks 0-3", "clustered SE", "calibration factor",
          "tau", "York slope", "toward", "clear", "interval")
    st.caption("**Beta window**: the same DiD on the beta branch, 21-day blocks either side of "
               "the beta build where the change first appeared, calibrated with that "
               "window's own placebos. **Cross-branch**: a stable block against the first "
               "beta block; players and build both change, so descriptive only.")
    if missing("v_beta_estimates", "v_slope", "v_inventory", "v_beta_placebo_boundaries"):
        return
    c1, c2, c3 = st.columns([3, 3, 2])
    with c1:
        interval = interval_choice("bvs_interval")
    with c2:
        set_label = st.selectbox("York line", list(dd.SLOPE_SETS), key="bvs_set")
    with c3:
        cross = st.checkbox("Show CROSS-BRANCH rows", key="bvs_cross")
    v = dd.beta_vs_stable(interval, include_cross=cross)
    raw = interval == "raw clustered"
    reweighted = set_label.startswith("stable reweighted")
    # Raw clustered SEs have no York fit in v_slope.csv, so no line is drawn for them.
    y = None if raw else dd.york_line(dd.SLOPE_SETS[set_label], interval)
    line = None
    if y is not None:
        lim = float(np.nanmax(np.abs(np.r_[v.x, v.y]))) * 3
        line = pd.DataFrame({"x": [-lim, lim], "y": [y[3] + y[0] * -lim, y[3] + y[0] * lim]})
    title = ("Stable weeks 0-3 effect against beta-window effect (pp, ± 2 SE)" if not
             reweighted else "York line for stable reweighted to beta's ascension mix (pp)")
    st.altair_chart(charts.beta_stable(v, line, title, show_points=not reweighted),
                    width="content")
    if y is not None:
        st.markdown(f"**York slope, {set_label}, {y[4]} calibration:** {y[0]:.2f} "
                    f"[{y[1]:.2f}, {y[2]:.2f}], intercept {y[3]:+.2f} pp.")
    if raw:
        st.caption("No York line with raw clustered SEs: v_slope.csv has York fits only with "
                   "the calibrated (multiplicative, additive) SEs. Pick a calibrated interval "
                   "to see one.")
    if reweighted:
        st.caption("Points hidden: this line is fitted to the stable effects reweighted to "
                   "beta's ascension mix, and those reweighted points are not in a committed "
                   "table. Drawing the plain stable effects under it would compare the line "
                   "with points it was not fitted to. The dotted line is y = x.")
    else:
        st.caption("Labels are drawn where they don't overlap; hover a point for its card.")
    kept = v[v.design == "beta"]
    st.markdown(f"Clear (|z| > 2, {interval}): **{int(kept.clear_beta.sum())} of {len(kept)}** "
                f"on beta, **{int(kept.clear_stable.sum())} of {len(kept)}** on stable.")
    f = pick(v, "card", "Furnace")
    how_to_read(
        "a point is one card change: x = its effect on beta, y = its effect on stable weeks "
        "0-3, both in pp, with ± 2 SE bars on each axis.",
        "if beta and stable agreed, points would scatter along the dotted y = x line; if "
        "neither branch moved anything, they would cluster at the origin.",
        (f"{f.card}: {f.x:+.1f} pp on beta, {f.y:+.1f} on stable." if f is not None else "—"),
        extra="Cross-branch rows (grey, labelled) mix a change of players with the card "
              "change; unchanged cards shift by 3.5-5.3 pp across a branch switch, so these "
              "are not estimates of the card change.")
    st.subheader("Per beta build")
    st.dataframe(dd.bp_table(), hide_index=True, width="stretch")
    st.caption("One row per BP (the beta build where a change first appeared). Clean beta "
               "fits: tweaks with a beta window ending at this BP. Clear uses the calibrated "
               "multiplicative SEs on both branches. Medians are plain medians of the effects "
               "signed toward the change. Window τ: the placebo τ of the boundary into this "
               "BP (cross-branch where there is no beta-only before block).")
    source("v_beta_estimates.csv (design beta: 18 kept tweaks; cross-branch rows on request), "
           "v_slope.csv (York fits), v_inventory.csv (first beta build, direction), "
           "v_beta_placebo_boundaries.csv (window τ), reference/builds.csv (dates). "
           "Arithmetic: counts, medians.")
    triage_box("V_pooled")
    triage_box("V_floor")
    triage_box("V_population")


# --------------------------------------------------------------- 6. who's playing

def players():
    header("Who's playing",
           "how is each block's play spread over ascension levels, on stable and on beta?",
           "the green A7-10 share: beta blocks against stable ones, and stable before "
           "against after.")
    terms("band", "weeks 0-3")
    if missing("v_ascension"):
        return
    levels = st.toggle("All eleven ascension levels", key="asc_levels")
    g = dd.ascension_shares(levels=levels)
    st.altair_chart(charts.ascension(g, levels, "Share of offers by ascension, per block"),
                    width="stretch")
    st.caption("A6 changed at v0.103.2 (MP1: Gloom → Inflation), so A6 before and after MP1 "
               "is not the same game; it sits in the A2-6 band.")
    s = g[g.what.isin(["A7-10"])] if not levels else None
    ex = ""
    if s is not None and len(s):
        a = s[s.bar.str.startswith("stable v0.99.1 → MP1") & (s.block == "after")]
        b = s[s.bar.str.startswith("beta BP5 → BP6") & (s.block == "after")]
        if len(a) and len(b):
            ex = (f"A7-10 is {a.share.iloc[0]:.0%} of offers in MP1's after block (weeks 0-3) "
                  f"and {b.share.iloc[0]:.0%} in the BP6 block.")
    how_to_read(
        "one bar is one block of one window (stable windows: before = the whole old build, "
        "after = weeks 0-3 of the new; beta windows: 21-day blocks); colours split its "
        "offers by ascension.",
        "every bar would look alike: the same mix of players before and after, and on both "
        "branches.",
        ex or "switch back to bands for the A7-10 example.")
    source("triage/out_final/v_ascension.csv (offers and shares by ascension per block). "
           "Arithmetic: shares summed within a band.")
    triage_box("V_ascension")


# ------------------------------------------------------------------ 7. weekly effects

def weekly():
    D = results()
    header("Weekly effects",
           "is a tweak's effect still growing at week 3, or has it settled?",
           "the per-patch medians across weeks 0-3, then the shaded weeks beyond.")
    sample_banner(D)
    terms("pick rate", "DiD", "control", "weeks 0-3", "toward", "clustered SE")
    wk, prd = D["weekly"], D["pick_rate_did"]
    min_offers = st.slider("Leave out week cells with fewer offers of the card than", 0, 500,
                           100, step=10, key="weekly_min")
    w = dd.weekly_signed(prd, wk[wk.n_offers >= min_offers])
    summ = dd.weekly_summary(w)
    if len(summ):
        st.altair_chart(charts.weekly_summary(summ, "Median gap to controls by week, toward "
                                                    "the change"), width="stretch")
        early = summ[summ.week <= 3].pivot(index="week", columns="patch_name",
                                           values="median_toward_pp").round(2)
        st.markdown("Median toward-change gap (pp), weeks 0-3:")
        st.dataframe(early, width="content")
    how_to_read(
        "a point is the median, over a patch's tweaks with one direction, of the card's gap "
        "to its controls in that week, relative to the last week before the release "
        "(week −1), signed toward the change. Hover shows how many tweaks are in each week.",
        "points at 0 every week. A settled effect is a flat line above 0; a growing one "
        "keeps rising past week 3.",
        _weekly_example(summ),
        extra="Weekly gaps carry clustered SEs only (sampling error, not placebo-tested). "
              "Weeks beyond 3 have fewer tweaks as each patch's after period ends.")
    st.subheader("One tweak")
    opts = prd.sort_values(["patch", "label"])
    lab = opts.set_index("card_patch_id")
    cpid = st.selectbox("Tweak", opts.card_patch_id, key="weekly_tweak",
                        format_func=lambda c: f"{lab.label[c]} ({PN(lab.patch[c])})")
    one = wk[(wk.card_patch_id == cpid) & (wk.n_offers >= min_offers)]
    if one.empty:
        st.info("No weekly cells for this tweak at this threshold.")
    else:
        one = one.assign(coef_pp=100 * one.coef, lo_pp=100 * (one.coef - 1.96 * one.se),
                         hi_pp=100 * (one.coef + 1.96 * one.se))
        st.altair_chart(charts.weekly(one, "Gap to controls, week by week (raw, 95% "
                                           "clustered interval)"), width="stretch")
        st.caption("Old build at weeks ≥ 0: people still playing the old build after the "
                   "release. Weeks beyond 3 are outside the primary horizon.")
    source("results/weekly.csv (event-study coefficients by week and block), "
           "results/pick_rate_did.csv (change, toward_change). Arithmetic: sign, medians.")


def _weekly_example(summ):
    r = summ[(summ.patch == "first") & summ.week.isin([0, 3])]
    if len(r) < 2:
        return "—"
    a, b = r[r.week == 0].iloc[0], r[r.week == 3].iloc[0]
    return (f"MP1's median is {a.median_toward_pp:+.1f} pp in week 0 and "
            f"{b.median_toward_pp:+.1f} pp in week 3 ({int(b.tweaks)} tweaks).")


# ------------------------------------------------------------------------ 8. one card

def card():
    D = results()
    PRD = D["pick_rate_did"]
    st.title("One card change")
    st.markdown("**The question:** what did this one card change do, under every "
                "calibration and on every branch we have?  \n**Look first at:** the weeks "
                "0-3 effect with both calibrated bands.")
    sample_banner(D, also_triage=True)
    terms("pick rate", "DiD", "control", "weeks 0-3", "clustered SE", "calibration factor",
          "tau", "band", "interval")
    opts = PRD.sort_values(["patch", "label"])
    lab = opts.set_index("card_patch_id")
    cpid = st.selectbox("Tweak", opts.card_patch_id, key="card_tweak",
                        format_func=lambda c: f"{lab.label[c]} ({patch_title(D, lab.patch[c])})")
    r = lab.loc[cpid]
    change = (f"{r.main_field} {r['old']} → {r['new']}" if r.upgrade_only != "yes"
              else f"{r.upgrade_field} {r.upgrade_old} → {r.upgrade_new} (upgrade only)")
    st.markdown(f"**{r.label}** · {r.character.title()} · {change} · fitted on {r.fit_on}")
    m1, m2, m3 = st.columns(3)
    m1.metric("All after weeks (raw)", f"{100 * r.beta:+.1f} pp",
              help=f"95% clustered interval {100 * r.ci_lo:+.1f} to {100 * r.ci_hi:+.1f}")
    m3.metric("Offers of the card in the fit", f"{int(r.n_treated_offers):,}")
    if pd.notna(r.beta_h):
        b, se = 100 * r.beta_h, 100 * r.se_h
        m2.metric("Weeks 0-3 (raw)", f"{b:+.1f} pp",
                  help=f"95% clustered interval {100 * r.ci_lo_h:+.1f} to "
                       f"{100 * r.ci_hi_h:+.1f}")
        fac, tau = dd.FACTORS.get(r.patch), dd.tau_pp().get(r.patch) \
            if dd.available("q_tau") else None
        rows = [("raw clustered", se)]
        if fac:
            rows.append(("calibrated multiplicative", se * fac))
        if tau:
            rows.append(("calibrated additive", float(np.sqrt(se ** 2 + tau ** 2))))
        st.dataframe(pd.DataFrame([{"interval": k, "SE (pp)": round(s, 2),
                                    "band (± 2 SE, pp)": f"{b - 2 * s:+.1f} to {b + 2 * s:+.1f}",
                                    "z": round(b / s, 2), "clear": abs(b / s) > 2}
                                   for k, s in rows]), hide_index=True, width="stretch")
        st.caption("Weeks 0-3 effect under each interval. Arithmetic on results/"
                   "pick_rate_did.csv (beta_h, se_h), export.PLACEBO_FACTORS_H3 and "
                   "q_tau.csv's τ.")

    c1, c2 = st.columns([1, 2])
    with c1:
        ba = pd.DataFrame(dict(
            who=["this card"] * 2 + ["unchanged"] * 2, block=["before", "after"] * 2,
            rate_pp=100 * np.array([r.treated_rate_before, r.treated_rate_after,
                                    r.control_rate_before, r.control_rate_after])))
        st.altair_chart(charts.before_after(ba, "Pick rate before and after (%)"),
                        width="stretch")
    with c2:
        wk = D["weekly"][D["weekly"].card_patch_id == cpid]
        min_offers = st.slider("Hide weeks with fewer offers of the card than", 0, 500, 100,
                               step=10, key="card_min")
        wk = wk[wk.n_offers >= min_offers]
        if wk.empty:
            st.info("No weekly cells for this tweak at this threshold.")
        else:
            wk = wk.assign(coef_pp=100 * wk.coef, lo_pp=100 * (wk.coef - 1.96 * wk.se),
                           hi_pp=100 * (wk.coef + 1.96 * wk.se))
            st.altair_chart(charts.weekly(wk, "Gap to unchanged cards, week by week"),
                            width="stretch")
    how_to_read(
        "left, the card's pick rate and its controls' before and after; right, the card's "
        "weekly gap to its controls relative to week −1 (95% clustered intervals).",
        "the two lines on the left parallel; the weekly points at 0 after the release.",
        f"{r.label}: pick rate {100 * r.treated_rate_before:.1f}% → "
        f"{100 * r.treated_rate_after:.1f}%, controls {100 * r.control_rate_before:.1f}% → "
        f"{100 * r.control_rate_after:.1f}%.")

    st.subheader("On the beta branch")
    est = dd.load("v_beta_estimates")
    if est is None:
        st.warning("Needs `triage/out_final/v_beta_estimates.csv` (missing).")
    else:
        e = est[est.card_patch_id == cpid]
        if e.empty:
            st.caption("No beta estimate for this tweak in v_beta_estimates.csv.")
        else:
            st.dataframe(pd.DataFrame({
                "design": e.design.map({"beta": "beta window", "cross-branch": "CROSS-BRANCH "
                                        "(descriptive)", "revision": "revision step"}),
                "window": e.boundary.map(dd.boundary_name), "beta (pp)": e.beta.round(2),
                "SE raw / mult / add (pp)": [f"{a:.2f} / {b:.2f} / {c:.2f}" for a, b, c in
                                             zip(e.se, e.se_mult, e.se_add)],
                "window τ (pp)": e.tau_pp.round(2),
                "stable weeks 0-3 (pp)": e.stable_beta_pp.round(2)}),
                hide_index=True, width="stretch")
            st.caption("From v_beta_estimates.csv. Cross-branch rows mix a change of players "
                       "with the card change (unchanged cards shift 3.5-5.3 pp there).")

    st.subheader("By ascension band (stable, weeks 0-3)")
    be = dd.load("v_band_effects")
    if be is None:
        st.warning("Needs `triage/out_final/v_band_effects.csv` (missing).")
    else:
        e = be[be.card_patch_id == cpid]
        if e.empty:
            st.caption("No band effects for this tweak in v_band_effects.csv.")
        else:
            e = e.iloc[0]
            rows = []
            for band, k in [("A0-1", "low"), ("A2-6", "mid"), ("A7-10", "high")]:
                for which, s in [("clustered", e[f"se_{k}"]),
                                 ("calibrated (band placebos)", e[f"se_{k}_mult"])]:
                    rows.append(dict(band=band, which=which, beta=e[f"beta_{k}"],
                                     lo=e[f"beta_{k}"] - 2 * s, hi=e[f"beta_{k}"] + 2 * s))
            st.altair_chart(charts.bands(pd.DataFrame(rows), "Effect by ascension band "
                                                             "(pp, ± 2 SE)"), width="stretch")
            st.caption(f"A7-10 minus A0-1: {e['diff']:+.2f} pp, SE {e.se_diff:.2f} clustered "
                       f"/ {e.se_diff_mult:.2f} multiplicative / {e.se_diff_add:.2f} additive "
                       "(v_band_effects.csv; calibrated by the band-difference placebos). "
                       "For MP1 the A2-6 band holds A6, which changed at v0.103.2.")

    fp = dd.load("i_fake_patch")
    if fp is not None:
        f = fp[(fp.card_patch_id == cpid) & (fp.horizon == "weeks 0-3")]
        if len(f):
            f = f.iloc[0]
            z = f.beta / f.se
            st.subheader("Fake patch v0.103.2 → v0.103.3")
            st.markdown(f"No card changed between these builds. This card's 'effect' there: "
                        f"**{100 * f.beta:+.2f} pp** (clustered SE {100 * f.se:.2f}), z "
                        f"{z:+.2f}, z ÷ 2.67 = {z / 2.67:+.2f}. From i_fake_patch.csv "
                        "(weeks 0-3).")

    st.subheader("Checks")
    st.dataframe(flag_rows(D, cpid), hide_index=True, width="stretch")
    rb = D.get("robustness")
    if rb is not None and (rb.card_patch_id == cpid).any():
        st.subheader("Robustness fits")
        rr = rb[rb.card_patch_id == cpid]
        st.dataframe(pd.DataFrame({"check": rr.check, "change (pp)": (100 * rr.beta).round(2),
                                   "se (pp)": (100 * rr.se).round(2),
                                   "shift in main se": ((rr.beta - r.beta) / r.se).round(2)}),
                     hide_index=True, width="stretch")


def flag_rows(D, cpid):
    """The card's rows of flags.csv as (check, value, meaning)."""
    f = D["flags"].set_index("card_patch_id").loc[cpid]

    def pm(b, s):
        return "" if pd.isna(b) else f"{100 * b:+.2f} ± {100 * s:.2f} pp"

    def yn(v):
        return "not in this export" if pd.isna(v) or v == "" else v

    rows = [
        ("Offer-rate flag, all controls", yn(f.offer_rate_flag),
         "The card's share of offers moved unusually next to unchanged cards (both |z| > 3)."),
        ("Offer-rate flag, same rarity", yn(f.offer_rate_flag_rarity),
         "The same, against unchanged cards of the card's rarity."),
        ("Pre-trend slope", "" if pd.isna(f.pretrend_slope) else
         f"{100 * f.pretrend_slope:+.2f} ± {100 * f.pretrend_slope_se:.2f} pp a week "
         f"({int(f.pretrend_n_weeks)} weeks)",
         "Weekly drift of the gap before the release (blank with fewer than 2 weeks)."),
    ]
    if pd.notna(f.placebo_beta):
        rows.append(("Upgrade-only placebo (un-upgraded offers)",
                     pm(f.placebo_beta, f.placebo_se),
                     "Only the upgraded card changed, so this should be about zero."))
    if pd.notna(f.pooled_before_beta):
        rows.append(("Before block v0.103.2 + v0.103.3", pm(f.pooled_before_beta,
                                                             f.pooled_before_se), ""))
        rows.append(("No MP1 cards in the controls",
                     pm(f.no_first_patch_controls_beta, f.no_first_patch_controls_se), ""))
    return pd.DataFrame(rows, columns=["check", "value", "meaning"])


# --------------------------------------------------------------------- anticipation

def anticipation():
    D = results()
    st.title("Did picks move before the stable release?")
    sample_banner(D)
    st.caption("On stable builds where players still had the old card: the change in the "
               "gap between the card and its controls at the date the change first appeared "
               "on a beta. Only tweaks with enough data on both sides of that date "
               "(informative) are plotted.")
    a = D["anticipation"]
    inf = a[(a.status == "informative") & a.beta_postbeta.notna() & a.beta_main.notna()]
    inf = inf.assign(main_pp=100 * inf.beta_main, post_pp=100 * inf.beta_postbeta,
                     lo_pp=100 * (inf.beta_postbeta - 1.96 * inf.se),
                     hi_pp=100 * (inf.beta_postbeta + 1.96 * inf.se))
    st.markdown(f"{len(inf)} of {len(a)} tweaks informative.")
    if len(inf):
        st.altair_chart(charts.anticipation(inf, "Change at the first-beta date against the "
                                                 "main effect"))
        st.caption("Dotted line: y = x, a landmark, not a target. Bars: 95% clustered "
                   "intervals. Patch colours: gold MP1, purple MP2.")
        with st.expander("Informative tweaks"):
            st.dataframe(inf[["label", "patch", "lead_days", "main_pp", "post_pp",
                              "ratio_to_main", "share_before_release", "first_beta_date"]]
                         .assign(patch=inf.patch.map(PN)), hide_index=True, width="stretch")
    st.subheader("Not informative")
    st.dataframe(a[a.status != "informative"][["label", "patch", "lead_days", "status",
                                               "reason"]], hide_index=True, width="stretch")


# --------------------------------------------------------------------------- about

PAGE_TABLES = {
    "Patch scorecard": ["results/pick_rate_did.csv", "triage/out_final/q_tau.csv",
                        "export.PLACEBO_FACTORS_H3"],
    "What nothing looks like": ["triage/out_final/s_placebo_z.csv", "results/pick_rate_did.csv",
                                "triage/out_final/q_tau.csv"],
    "Unchanged cards that moved": ["triage/out_final/s_placebo_z.csv",
                                   "triage/out_final/q_tau.csv", "export.PLACEBO_FACTORS_H3"],
    "Jump or trend": ["triage/out_final/aa_fits.csv", "triage/out_final/aa_weekly.csv",
                      "triage/out_final/ab_fits.csv", "triage/out_final/ab_tests.csv",
                      "reference/patch_notes_cards.csv"],
    "Where the shake lives": ["triage/out_final/v_beta_placebo_boundaries.csv",
                              "triage/out_final/v_beta_placebo_units.csv",
                              "triage/out_final/r_unit_tau.csv", "triage/out_final/q_tau.csv",
                              "triage/out_final/r_posthoc_boundary.csv",
                              "triage/out_final/i_fake_patch.csv",
                              "triage/out_final/s_placebo_z.csv",
                              "triage/out_final/v_counts.csv"],
    "Dose-response": ["results/pick_rate_did.csv", "results/dose_response.csv",
                      "triage/out_final/q_tau.csv"],
    "Beta vs stable": ["triage/out_final/v_beta_estimates.csv", "triage/out_final/v_slope.csv",
                       "triage/out_final/v_inventory.csv",
                       "triage/out_final/v_beta_placebo_boundaries.csv",
                       "reference/builds.csv"],
    "Who's playing": ["triage/out_final/v_ascension.csv"],
    "Weekly effects": ["results/weekly.csv", "results/pick_rate_did.csv"],
    "One card": ["results/pick_rate_did.csv", "results/weekly.csv", "results/flags.csv",
                 "results/robustness.csv", "triage/out_final/q_tau.csv",
                 "triage/out_final/v_beta_estimates.csv", "triage/out_final/v_band_effects.csv",
                 "triage/out_final/i_fake_patch.csv"],
    "Anticipation": ["results/anticipation.csv"],
    "About": ["results/meta.json", "reference/builds.csv", "every table above (gate, seal)"],
}


def about():
    D = results()
    st.title("About these numbers")
    st.markdown("**The question:** where does each number on this dashboard come from, and "
                "what do the words mean?  \n**Look first at:** the gate (every quoted "
                "number reproduced) and the naming table.")
    sample_banner(D)
    m = D["meta"]
    why = m.get("blank_reasons", {})

    def val(key):
        return m.get(key) or f"not recorded ({why.get(key, 'unknown')})"

    st.subheader("Data provenance (results/meta.json)")
    st.table(pd.DataFrame(
        [("Snapshot pages", val("snapshot_pages")), ("Last page", val("snapshot_last_page")),
         ("Snapshot start date", val("snapshot_start_date")),
         ("Snapshot end date", val("snapshot_end_date")),
         ("Run tables: parser version", val("parser_version")),
         ("Run tables built", val("tables_built_at_utc")),
         ("Exported", m.get("exported_at_utc", ""))], columns=["", "value"]).set_index(""))
    st.caption("The triage tables in triage/out_final/ come from the same final tables "
               "(2,071 pages), per TRIAGE.md. Builds after v0.107.1 are sealed and never "
               "shown.")

    st.subheader("Naming")
    st.dataframe(dd.naming_table(), hide_index=True, width="stretch")
    st.caption("MP = major update (stable). BP = beta build with card changes; hotfixes "
               "released within 3 days are merged into the build before them (triage R part "
               "1). The tables' own labels (first / second, boundary strings) are mapped to "
               "these names in dashboard/diag_data.py. Dates: reference/builds.csv.")

    st.subheader("Gate")
    g = pd.DataFrame(dd.gate())
    if len(g) and not g.ok.all():
        st.error("A gate check fails: the tables don't reproduce a number the docs quote.")
    st.dataframe(g, hide_index=True, width="stretch")
    st.caption("Each check compares a committed table with the number the docs print, as "
               "printed. The fake-patch slopes are random-effects fits, so they are quoted "
               "from the docs, not recomputed.")

    st.subheader("Definitions")
    st.markdown("\n".join(f"- {v}" for v in GLOSSARY.values()))
    st.markdown(DEFINITIONS)

    st.subheader("Tables each page reads")
    st.dataframe(pd.DataFrame([{"page": k, "tables": ", ".join(v)}
                               for k, v in PAGE_TABLES.items()]),
                 hide_index=True, width="stretch")
    seal = [{"table": rel(dd.TABLES[n]),
             "sealed rows dropped": dd.sealed_dropped(n)} for n in dd.TABLES
            if dd.available(n)]
    with st.expander("Sealed rows dropped on load"):
        st.dataframe(pd.DataFrame(seal), hide_index=True, width="stretch")
    if m.get("notes") or m.get("skipped"):
        st.subheader("Export notes")
        for n in m.get("notes", []):
            st.markdown(f"- {n}")
        for s in m.get("skipped", []):
            st.markdown(f"- skipped in {s['table']}: {', '.join(s['card_patch_ids'])}")


DEFINITIONS = """
- **Offer rate and pick rate.** Each card-reward screen offers a few cards. A card's offer
  share is its share of its character's offers; its pick rate is picked ÷ offered.
- **The DiD model.** A linear probability model with fixed effects for card × upgraded,
  card × uploader group, block × uploader group, act and ascension; errors clustered by run.
  Effects in percentage points of pick rate.
- **Calibrated multiplicative / additive.** Two ways to widen the clustered SE so that
  placebo z's come out honest: × the patch's factor (the declared headline), or
  √(SE² + τ²). Neither is honest across the whole range of offers (triage S).
- **Beta window / cross-branch.** A beta window compares two beta builds (21-day blocks),
  calibrated with its own placebos (factor floored at 1). Cross-branch compares a stable
  block with the first beta block: players change too, so it is descriptive only.
- **Population.** Solo runs from the Spire Codex export; no modifiers or mods; builds with a
  known release; card-reward offers after combat, elite, boss and event fights; the
  character's own cards. Upgrade-only tweaks are fitted on upgraded offers.
- Interpretation lives in SPIROMETRY.md, TRIAGE.md and the notebooks; this dashboard shows
  committed tables.
"""

# (function, title, url_path) in navigation order; the first is the landing page.
PAGES = [
    (scorecard, "Patch scorecard", "scorecard"),
    (nothing, "What nothing looks like", "placebo"),
    (offenders, "Unchanged cards that moved", "offenders"),
    (jump_trend, "Jump or trend", "jump-or-trend"),
    (shake, "Where the shake lives", "shake"),
    (dose_response, "Dose-response", "dose-response"),
    (beta_vs_stable, "Beta vs stable", "beta-vs-stable"),
    (players, "Who's playing", "ascension"),
    (weekly, "Weekly effects", "weekly"),
    (card, "One card", "card"),
    (anticipation, "Anticipation", "anticipation"),
    (about, "About", "about"),
]
