"""Look-first exploration (not a declared triage section): do placebo cards' STEPS at the
release cluster by archetype, and do they track exposure to the window's changed cards?

Reruns the idea of TRIAGE M (exposure) and P (archetypes) with the release step from
section AB (ab_fits.csv, LSS model: separate slopes before/after, jump d at week 0) as the
outcome instead of the weeks 0-3 average z. Committed tables only.

Run from the repo root:  python scripts/explore_step_spillover.py
Change the settings below to look at other outcomes, archetypes or windows.
"""
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

OUT = "triage/out_final"
STEP = "LSS"          # "LSS" (two slopes + step) or "LS" (one slope + step, AA's model)
N_PERM = 1000         # label shuffles for the archetype test
N_BOOT = 1000         # card resamples for the exposure correlations
MIN_MEMBERS = 3       # archetypes with fewer placebo cards in a window are left out
PLOT = ("first", "regent", "create")   # (patch, character, archetype) for the weekly plot
rng = np.random.default_rng(0)

# ---------------------------------------------------------------- load and join
f = pd.read_csv(f"{OUT}/ab_fits.csv")
f = f[f.fit_on == "all offers"].copy()   # upgraded-offer pairs repeat cards; leave them out
f["d"] = f[f"{STEP}_d"]
f["d_z"] = f[f"{STEP}_d"] / f[f"{STEP}_se_d_scaled"]   # step in units of its own error
print("patches in ab_fits:", sorted(f.patch.unique()))

arch = pd.read_csv(f"{OUT}/p_archetypes.csv")
# archetype labels per (window, card): the window's 'archetypes' column, space separated.
# The fake patch (v0.103.2 -> v0.103.3) has no row of its own: use the second window's
# before-text labels (v0.103.3), which is the build the fake's after block ran on.
lab = arch[["window", "color", "card_id", "archetypes"]].rename(
    columns={"window": "patch", "card_id": "pseudo_card"})
fake = arch[arch.window == "second"][["color", "card_id", "arch_before"]].rename(
    columns={"card_id": "pseudo_card", "arch_before": "archetypes"}).assign(patch="fake")
lab = pd.concat([lab, fake], ignore_index=True)
f = f.merge(lab, on=["patch", "color", "pseudo_card"], how="left")
f["labels"] = f.archetypes.fillna("").str.split()
print(f"pairs with at least one archetype: {(f.labels.str.len() > 0).sum()} of {len(f)}")


# ---------------------------------------------------------------- A. archetype clustering
def between_stat(df, col):
    """Sum over archetypes of n * (archetype mean - character mean)^2, one character-window.
    Cards in several archetypes count once in each. Large = archetype-mates move together."""
    rows = df[["labels", col]].explode("labels").dropna(subset=["labels"])
    keep = rows.labels.map(rows.labels.value_counts()) >= MIN_MEMBERS
    rows = rows[keep]
    if rows.empty:
        return 0.0
    g = rows.groupby("labels")[col].agg(["mean", "size"])
    return float((g["size"] * (g["mean"] - df[col].mean()) ** 2).sum())


def archetype_test(df, col):
    """Observed between-archetype stat vs shuffles of label sets among a character's cards."""
    groups = [g for _, g in df.groupby("color")]
    obs = sum(between_stat(g, col) for g in groups)
    null = np.empty(N_PERM)
    for i in range(N_PERM):
        tot = 0.0
        for g in groups:
            g = g.copy()
            g["labels"] = list(rng.permutation(g.labels.to_numpy()))
            tot += between_stat(g, col)
        null[i] = tot
    return obs / null.mean(), (null >= obs).mean()


print("\nA. Do archetype-mates move together?  ratio = observed / shuffled average "
      "(1 = no clustering); p = share of shuffles at least as clustered")
print(f"{'patch':8} {'outcome':28} {'ratio':>6} {'p':>7}")
for patch in ["first", "second", "fake"]:
    sub = f[f.patch == patch].dropna(subset=["d"])
    if sub.empty:
        continue
    for col, name in [("z", "weeks 0-3 z (as in P)"), ("d", f"step d, pp ({STEP})"),
                      ("d_z", "step d / its SE")]:
        r, p = archetype_test(sub, col)
        print(f"{patch:8} {name:28} {r:6.2f} {p:7.3f}")

# ---------------------------------------------------------------- B. exposure (as in M)
m = pd.read_csv(f"{OUT}/m_exposure_pairs.csv")
m = m[m.fit_on == "all offers"][["patch", "color", "pseudo_card", "signed_exposure_after",
                                  "screen_subst_after"]]
e = f.merge(m, on=["patch", "color", "pseudo_card"], how="inner")
for c in ["d", "d_z", "signed_exposure_after", "screen_subst_after"]:
    e[c + "_w"] = e[c] - e.groupby(["patch", "color"])[c].transform("mean")  # within window


def corr_ci(df, x, y):
    r = df[x].corr(df[y])
    cards = df.pseudo_card.unique()
    idx = {c: np.flatnonzero(df.pseudo_card.to_numpy() == c) for c in cards}
    bs = []
    for _ in range(N_BOOT):
        take = np.concatenate([idx[c] for c in rng.choice(cards, len(cards))])
        bs.append(df.iloc[take][x].corr(df.iloc[take][y]))
    lo, hi = np.nanpercentile(bs, [2.5, 97.5])
    return r, lo, hi


print("\nB. Does the step track exposure to changed cards? (within-window, Pearson, 95% "
      "card bootstrap)\n   spillover by substitution predicts step vs signed exposure < 0, "
      "and step^2 vs screen exposure > 0")
e["d2_w"] = e.d_w ** 2
for patch in ["first", "second"]:
    sub = e[e.patch == patch]
    for x, y, name in [("d_w", "signed_exposure_after_w", "step vs signed exposure"),
                       ("d2_w", "screen_subst_after_w", "step^2 vs screen exposure")]:
        r, lo, hi = corr_ci(sub, x, y)
        print(f"   {patch:7} {name:28} {r:+.2f} [{lo:+.2f}, {hi:+.2f}]  (n={len(sub)})")

# ---------------------------------------------------------------- C. one archetype, by week
patch, color, a = PLOT
w = pd.read_csv(f"{OUT}/aa_weekly.csv")
w = w[(w.fit_on == "all offers") & (w.color == color)]
pw = f[(f.patch == patch) & (f.color == color)]
members = pw[pw.labels.apply(lambda L: a in L)].pseudo_card
others = pw[~pw.labels.apply(lambda L: a in L)].pseudo_card
w = w[w.window == pw.window.iloc[0]]

fig, ax = plt.subplots(figsize=(9, 5))
for card, g in w[w.pseudo_card.isin(members)].groupby("pseudo_card"):
    g = g.sort_values("week")
    ax.plot(g.week, g.coef_pp, "-o", ms=3, lw=1, alpha=0.8,
            label=card.replace("_", " ").title())
rest = w[w.pseudo_card.isin(others)].groupby("week").coef_pp.median()
ax.plot(rest.index, rest.values, "k--", lw=2, label=f"median of other {color} cards")
ax.axvline(-0.5, color="grey", ls=":")
ax.axhline(0, color="black", lw=0.5)
ax.set_xlabel("week relative to release (week 0 = release week)")
ax.set_ylabel("gap to controls vs week -1 (pp)")
ax.set_title(f"{color.title()} '{a}' cards, {patch} window: {len(members)} placebo cards")
ax.legend(fontsize=7, ncol=2)
fig.tight_layout()
plt.show()
