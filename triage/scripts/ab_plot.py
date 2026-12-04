"""Section AB plots (Phil runs this; nothing is saved). Per patch, a histogram of the scaled
chi^2 drops for each test (T_step, T_trend, T_fade) with the chi^2 (1 df) density overlaid,
scaled to the number of pairs, on a log y axis so the tail shows. Dotted line at 3.84.

    python triage/scripts/ab_plot.py

Reads triage/out_final/ab_tests.csv and ab_summary.csv (TRIAGE_OUT overrides).
"""
import os

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from scipy import stats

OUT = os.environ.get("TRIAGE_OUT", "triage/out_final")
TESTS = ["T_step", "T_trend", "T_fade"]
PATCHES = [("first", "MP1"), ("second", "MP2"), ("fake", "fake v0.103.2 → v0.103.3")]
XMAX, BIN = 30.0, 1.0                    # clipped x range; drops above XMAX go in the last bin

T = pd.read_csv(f"{OUT}/ab_tests.csv")
S = pd.read_csv(f"{OUT}/ab_summary.csv", keep_default_na=False, na_values=[""])
S = S[S.subset == "all pairs"].set_index(["patch", "test"])

fig, axes = plt.subplots(len(PATCHES), len(TESTS), figsize=(13, 9), sharex=True,
                         squeeze=False)
edges = np.arange(0, XMAX + BIN, BIN)
grid = np.linspace(0.02, XMAX, 600)
for i, (patch, label) in enumerate(PATCHES):
    g = T[T.patch == patch]
    for j, test in enumerate(TESTS):
        ax = axes[i, j]
        x = g[f"{test}_scaled"].to_numpy(float)
        n_over = int((x > XMAX).sum())
        ax.hist(np.clip(x, 0, XMAX - 1e-9), bins=edges, color="#0072B2", alpha=0.75,
                label=f"pairs (n = {len(x)})")
        ax.plot(grid, len(x) * BIN * stats.chi2.pdf(grid, 1), color="#D55E00", lw=1.5,
                label="χ² (1 df) × n")
        ax.axvline(stats.chi2.ppf(0.95, 1), color="#333333", ls=":", lw=1)
        ax.set_yscale("log")
        ax.set_ylim(0.5, max(len(x), 1))
        r = S.loc[(patch, test)] if (patch, test) in S.index else None
        note = ""
        if r is not None and np.isfinite(r.get("share_384", np.nan)):
            note = (f"> 3.84: {r.share_384:.0%} [{r.share_384_lo:.0%}, {r.share_384_hi:.0%}]"
                    f"\nφ = {r.phi:.2f}")
        if n_over:
            note += f"\n{n_over} above {XMAX:g} (last bin)"
        ax.text(0.97, 0.95, note, transform=ax.transAxes, ha="right", va="top", fontsize=8)
        ax.set_title(f"{label}: {test}", fontsize=10)
        if i == len(PATCHES) - 1:
            ax.set_xlabel("scaled χ² drop (drop ÷ φ)")
        if j == 0:
            ax.set_ylabel("pairs (log)")
axes[0, 0].legend(fontsize=8, loc="lower left")
fig.suptitle("Triage AB: scaled χ² drops per placebo pair against χ² with 1 df "
             "(dotted: 3.84)", fontsize=11)
fig.tight_layout()
plt.show()
