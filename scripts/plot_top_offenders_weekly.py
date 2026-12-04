"""Weekly shape of the 25 biggest placebo misses (TRIAGE section O's top 25).

For each unchanged card: its pick rate minus the mean of its controls' pick rates, week by
week, shifted so the before-block weeks average 0. A step at the release shows as a flat
line that jumps at week 0; a steady trend shows as a line already sloping before week 0.

Only the before build's own weeks (-5..-1) and the after build's weeks (0..3) are drawn;
old-build stragglers played after the release are left out (they're thin).

Run from the repo root:  python scripts/plot_top_offenders_weekly.py
"""
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

MIN_OFFERS = 100  # skip week cells with fewer offers of the card than this

o = pd.read_csv("triage/out_final/o_top_weekly.csv")
o = o[((o.block == "before") & (o.week < 0)) | (o.block == "after")]
o = o[o.card_offers >= MIN_OFFERS].copy()

o["gap_pp"] = 100 * (o.card_rate - o.control_rate_card_mean)
o["err_pp"] = 100 * np.sqrt(o.card_rate * (1 - o.card_rate) / o.card_offers)  # binomial only

pairs = (o[["rank", "patch", "pseudo_card"]].drop_duplicates().sort_values("rank"))
fig, axes = plt.subplots(5, 5, figsize=(16, 14), sharex=True)

for ax, (_, p) in zip(axes.flat, pairs.iterrows()):
    d = o[(o["rank"] == p["rank"])].sort_values("week")
    base = d.loc[d.block == "before", "gap_pp"].mean()
    y = d.gap_pp - base
    ax.errorbar(d.week, y, yerr=d.err_pp, fmt="o-", ms=3, lw=1, capsize=0)
    ax.axvline(-0.5, color="grey", ls="--", lw=0.8)  # release falls between week -1 and 0
    ax.axhline(0, color="black", lw=0.6)
    after = y[d.block == "after"].mean()
    ax.axhline(after, color="tab:red", lw=0.8, ls=":")  # rough after-block level
    mp = "MP1" if p.patch == "first" else "MP2"
    ax.set_title(f"#{p['rank']} {p.pseudo_card.replace('_', ' ').title()} ({mp})", fontsize=9)

for ax in axes.flat[len(pairs):]:
    ax.set_visible(False)
fig.supxlabel("week relative to release (week 0 = release week)")
fig.supylabel("gap to controls, pp, relative to the before-block mean")
fig.suptitle("Top 25 placebo misses: step or slope?  (red dotted = after-block mean; "
             "bars = binomial error only)")
fig.tight_layout()
plt.show()
