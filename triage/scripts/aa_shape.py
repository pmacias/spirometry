"""Section AA (EXPLORATORY): jumps or trends? The shape of the placebo spread across a release.

Proposed by Phil on 2026-12-03 after plotting section O's top 25 placebo misses week by week.
Changes no factor, number, guide or headline. Rules (written and confirmed before running) are
in TRIAGE.md section AA.

    python triage/scripts/aa_shape.py --check        # gates: pairs, saved z refit, vcov
    python triage/scripts/aa_shape.py --time         # one character window, a few pairs
    python triage/scripts/aa_shape.py --part 1       # weekly cells, 463 placebo pairs
    python triage/scripts/aa_shape.py --part 4       # fake patch v0.103.2 -> v0.103.3: pairs,
                                                     # beta, weekly cells
    python triage/scripts/aa_shape.py --benchmark    # known-answer check (no real coefficient):
                                                     # the post-check pass test (bands on each
                                                     # simulated dataset) -> aa_benchmark_bands,
                                                     # aa_benchmark_readings. The first, failed
                                                     # version's table aa_benchmark.csv is kept
                                                     # (see TRIAGE AA); this code no longer
                                                     # writes it.
    python triage/scripts/aa_shape.py --part 2       # broken-line fits (placebo and fake)
    python triage/scripts/aa_shape.py --part 3       # J and T (Phil's post-check statistic),
                                                     # intervals, readings, fake ratio
    python triage/scripts/aa_shape.py --part 5       # shape counts (descriptive)
    python triage/scripts/aa_shape.py --privacy      # check every aa_*.csv

Event study per pair: did._subset(pseudo=...) and did._fixed_effects, as did.fit_event_study
builds it (week^block^group fixed effects, one dummy per treated (week, block) cell, week -1
before the reference), on each build's own current-stable weeks only, -6..8, nothing binned.
did.fit_event_study has no pseudo-card option, so it is rebuilt here; src/ is not edited (G3).
Each pair is fit with its first tweak's window row (did.placebo_pairs), as O and N did.

Run from the repository root. Reads runs.duckdb read-only, data/analysis/placebo_h3.parquet,
triage/out_final/{s_placebo_z,o_top_weekly}.csv and reference/*.csv (not reference/raw/:
colors from db.use_derived_colors()). Writes triage/out_final/aa_*.csv (TRIAGE_OUT
overrides): card-level and aggregate rows only, no run IDs, tokens or hashes. Per-window
results are cached under AA_CACHE (default $TMPDIR/aa_cache) so an interrupted part resumes.
"""
import argparse
import glob
import os
import pickle
import resource
import sys
import time
import zlib

import numpy as np
import pandas as pd

sys.path.insert(0, "triage/scripts")
import db  # noqa: E402
from spirometry import did  # noqa: E402
from spirometry.export import check_output  # noqa: E402

OUT = os.environ.get("TRIAGE_OUT", "triage/out_final")
CACHE = os.environ.get("AA_CACHE", os.path.join(os.environ.get("TMPDIR", "/tmp"), "aa_cache"))
PLACEBO = "data/analysis/placebo_h3.parquet"
H = 3                                    # weeks 0-3, as placebo_h3
LO, HI, REF_WEEK = -6, 8, -1             # event-study weeks
FIT_LO, FIT_HI = -6, 3                   # broken-line horizon
NEXT_STABLE = {"v0.99.1": "v0.103.2", "v0.103.2": "v0.103.3", "v0.103.3": "v0.107.1",
               "v0.107.1": None}
FAKE = ("v0.103.2", "v0.103.3")
FAKE_DROP = ["STARDUST", "SUMMON_FORTH"]  # bug-fix behavior differs (section I)
MIN_OFFERS, N_PSEUDO, PSEUDO_SEED = 51, 20, 0
N_BOOT, BOOT_SEED, N_SIM, SIM_SEED = 2000, 20261203, 200, 20261204
BANDS = (0.35, 0.65)                     # Phil's symmetric bands (TRIAGE AA rules)
FAKE_CUT = (0.30, 0.70)
KEY = ["patch", "color", "window", "fit_on", "pseudo_card"]

db.use_derived_colors()

# ---------------------------------------------------------------- fake window host (as N)
FAKE_ROWS, FAKE_COLORS = {}, {}
_window, _colors = did.window, did.card_colors
did.window = lambda cpid, ref=did.REF: FAKE_ROWS[cpid] if cpid in FAKE_ROWS else _window(cpid, ref)
did.card_colors = lambda ref=did.REF: {**_colors(ref), **FAKE_COLORS}


def fake_host(color):
    key = f"FAKE:{color}:{FAKE[0]}->{FAKE[1]}"
    card = f"__FAKE_{color}"
    FAKE_ROWS[key] = dict(card_id=card, control_exclusions=" ".join(FAKE_DROP),
                          control_behavior_flags="", before_builds=FAKE[0], after_builds=FAKE[1])
    FAKE_COLORS[card] = color
    return key


# ------------------------------------------------------------------------------ helpers

def save(name, df):
    check_output(name, df)
    df.to_csv(f"{OUT}/{name}.csv", index=False)
    print(f"  saved {OUT}/{name}.csv ({len(df)} rows)")
    return df


def stop(msg):
    raise SystemExit(f"GATE FAILED: {msg}")


def peak_gb():
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 2 ** 30


def load_pairs():
    """s_placebo_z.csv's 463 pairs, each with its first tweak's card_patch_id (placebo_pairs on
    placebo_h3) and that tweak's own saved z."""
    s = pd.read_csv(f"{OUT}/s_placebo_z.csv", keep_default_na=False, na_values=[""])
    if s.groupby("patch").size().to_dict() != {"first": 217, "second": 246}:
        stop("s_placebo_z is not 217 / 246 pairs")
    raw = pd.read_parquet(PLACEBO)
    pp = did.placebo_pairs(raw)
    m = s.merge(pp[["patch", "color", "fit_on", "pseudo_card", "card_patch_id", "window",
                    "before_builds", "after_builds", "z"]].rename(columns={"z": "z_pp"}),
                on=["patch", "color", "fit_on", "pseudo_card"], how="left", validate="1:1")
    if m.card_patch_id.isna().any() or (m.z - m.z_pp).abs().max() > 1e-9:
        stop("s_placebo_z does not match placebo_pairs(placebo_h3)")
    first = raw.set_index(["card_patch_id", "pseudo_card"]).z
    m["z_first_tweak"] = [first[(c, p)] for c, p in zip(m.card_patch_id, m.pseudo_card)]
    return m.drop(columns="z_pp")


def fit_kw(fit_on):
    return {"upgraded": True} if fit_on == "upgraded offers" else {}


def weeks_t(df, after):
    """Continuous weeks from the after build's release."""
    t0 = did.release_date(after.split()[0])
    return (df.start_time - t0).dt.total_seconds().to_numpy() / did.WEEK


def own_weeks(df, before, after):
    """Each build's own current-stable weeks within LO..HI: before builds with week < 0 and
    started on or after their own release, after builds with week >= 0 and started before the
    next stable's release. Treated and control offers alike."""
    b, a = before.split()[0], after.split()[0]
    keep_b = ((df.block == "before") & (df.week < 0) & (df.week >= LO)
              & (df.start_time >= did.release_date(b)))
    keep_a = (df.block == "after") & (df.week >= 0) & (df.week <= HI)
    nxt = NEXT_STABLE.get(a)
    if nxt:
        keep_a &= df.start_time < did.release_date(nxt)
    return df[(keep_b | keep_a).to_numpy()]


def event_study(dfo, cpid, pseudo, after, **kw):
    """Gap of the pseudo card to its controls per (week, block) cell, week -1 before the
    reference. Returns (cells, V): cells with coef, se (clustered by run_key), counts and
    rates (the reference cell included, coef 0); V the clustered covariance of the
    coefficients in cells' non-reference order."""
    d, treated = did._subset(dfo, cpid, pseudo=pseudo, **kw)
    d["wk"] = d.week.astype("int16")
    d["wkblock"] = (d.wk.astype(str) + "_" + d.block.astype(str)).astype("category")
    d["t"] = weeks_t(d, after)
    g = d.groupby(["wk", "block", "card_id"], observed=True).agg(
        n=("picked", "size"), k=("picked", "sum"), t=("t", "sum")).reset_index()
    g["treated"] = g.card_id.astype(object) == treated
    rows = []
    for (w, blk), c in g.groupby(["wk", "block"], observed=True):
        t, ctl = c[c.treated], c[~c.treated]
        if t.n.sum() == 0:
            continue
        rows.append(dict(week=int(w), block=blk, n_offers=int(t.n.sum()), card_picks=int(t.k.sum()),
                         card_rate=t.k.sum() / t.n.sum(), t_mean=t.t.sum() / t.n.sum(),
                         control_offers=int(ctl.n.sum()),
                         control_rate_pooled=ctl.k.sum() / ctl.n.sum() if len(ctl) else np.nan,
                         control_rate_card_mean=(ctl.k / ctl.n).mean(),
                         n_control_cards=len(ctl)))
    cells = pd.DataFrame(rows).sort_values(["block", "week"], ascending=[False, True])
    is_ref = (cells.week == REF_WEEK) & (cells.block == "before")
    if not is_ref.any():
        raise ValueError(f"{pseudo}: no offers in the reference cell")
    est = cells[~is_ref]
    names = []
    for w, b in zip(est.week, est.block):
        name = f"es_{b}_{'m' if w < 0 else 'p'}{abs(w)}"
        d[name] = (d.is_treated & (d.wk == w) & (d.block == b)).astype("int8")
        names.append(name)
    fe = did._fixed_effects(d, None, False, block_term="wkblock")
    fit = did._feols("picked ~ " + " + ".join(names) + " | " + " + ".join(fe), d)
    coef, se = fit.coef(), fit.se()
    idx = list(coef.index)
    V = np.full((len(names), len(names)), np.nan)
    pos = [idx.index(n) if n in idx else -1 for n in names]
    full = np.asarray(fit._vcov, float)
    if not np.allclose(np.sqrt(np.diag(full)), se.to_numpy(float), rtol=1e-8, atol=0):
        stop("fit._vcov is not the clustered covariance")
    for i, pi in enumerate(pos):
        for j, pj in enumerate(pos):
            if pi >= 0 and pj >= 0:
                V[i, j] = full[pi, pj]
    cells["coef"] = 0.0
    cells["se"] = np.nan
    cells.loc[~is_ref, "coef"] = [float(coef.get(n, np.nan)) for n in names]
    cells.loc[~is_ref, "se"] = [float(se.get(n, np.nan)) for n in names]
    cells["is_ref"] = is_ref.to_numpy()
    return cells.reset_index(drop=True), V, d


def deltas(df_full, d_own, cpid, pseudo, after, **kw):
    """Δ on the saved fit's blocks (stragglers in, after weeks 0-3) and on own-build weeks."""
    d, _ = did._subset(df_full, cpid, pseudo=pseudo, max_week_after=H, **kw)
    tr = d[d.is_treated]
    t = weeks_t(tr, after)
    delta = t[tr.after.to_numpy()].mean() - t[~tr.after.to_numpy()].mean()
    o = d_own[d_own.is_treated & (d_own.week <= H)]
    delta_own = o.t[o.after].mean() - o.t[~o.after].mean()
    return dict(delta_weeks=delta, delta_weeks_own=delta_own,
                n_offers_before=int((~tr.after).sum()), n_offers_after=int(tr.after.sum()))


def run_pair(df_full, dfo, key, cpid, pseudo, after, fit_on):
    kw = fit_kw(fit_on)
    cells, V, d = event_study(dfo, cpid, pseudo, after, **kw)
    info = deltas(df_full, d, cpid, pseudo, after, **kw)
    est = cells[~cells.is_ref].reset_index(drop=True)
    cov = []
    for i in range(len(est)):
        for j in range(i, len(est)):
            wi, wj = est.week[i], est.week[j]
            if FIT_LO <= wi <= FIT_HI and FIT_LO <= wj <= FIT_HI:
                cov.append(dict(key, week_i=int(wi), week_j=int(wj), cov_pp2=1e4 * V[i, j]))
    return cells.assign(**key), pd.DataFrame(cov), dict(key, card_patch_id=cpid, **info)


def cached(name, fn):
    os.makedirs(CACHE, exist_ok=True)
    path = os.path.join(CACHE, name.replace("/", "_").replace(" ", "_") + ".pkl")
    if os.path.exists(path):
        with open(path, "rb") as f:
            return pickle.load(f)
    out = fn()
    with open(path, "wb") as f:
        pickle.dump(out, f)
    return out


# ------------------------------------------------------------------------------ part 1

def part1(limit=None, colors=None, use_cache=True):
    t0 = time.time()
    con = db.connect()
    P = load_pairs()
    W, C, I = [], [], []
    for (patch, color, before, after), g in P.groupby(["patch", "color", "before_builds",
                                                       "after_builds"], sort=True):
        if colors and color not in colors:
            continue
        if limit:
            g = g.head(limit)

        def work():
            tl = time.time()
            df = did.load_block_data(con, color, before, after)
            dfo = own_weeks(df, before, after)
            tl = time.time() - tl
            w, c, i = [], [], []
            for r in g.itertuples():
                ts = time.time()
                key = dict(patch=patch, color=color, window=r.window, fit_on=r.fit_on,
                           pseudo_card=r.pseudo_card)
                cw, cc, ci = run_pair(df, dfo, key, r.card_patch_id, r.pseudo_card, after,
                                      r.fit_on)
                ci.update(beta_pp=r.beta_pp, se_pp=r.se_pp, z=r.z, z_first_tweak=r.z_first_tweak,
                          fit_s=time.time() - ts)
                w.append(cw), c.append(cc), i.append(ci)
            print(f"  {patch} {color}: load {tl:.1f} s, {len(g)} pairs, mean pair "
                  f"{np.mean([x['fit_s'] for x in i]):.1f} s; peak RSS {peak_gb():.1f} GB",
                  flush=True)
            return w, c, i
        name = f"p1_{patch}_{color}" + (f"_l{limit}" if limit else "")
        w, c, i = cached(name, work) if use_cache else work()
        W += w; C += c; I += i
    print(f"  part 1: {time.time() - t0:.0f} s")
    return pd.concat(W, ignore_index=True), pd.concat(C, ignore_index=True), pd.DataFrame(I)


def check_o_top(W):
    """The 25 pairs of o_top_weekly.csv: card offers and rates per cell equal the table's."""
    o = pd.read_csv(f"{OUT}/o_top_weekly.csv")
    o = o[((o.block == "before") & (o.week < 0)) | ((o.block == "after") & (o.week >= 0))]
    o = o[(o.week >= LO) & (o.week <= H)]
    m = o.merge(W, on=["patch", "color", "window", "fit_on", "pseudo_card", "block", "week"],
                how="left", suffixes=("_o", ""))
    miss = int(m.n_offers.isna().sum())
    out = dict(pairs=o.groupby(["patch", "color", "pseudo_card"]).ngroups, cells=len(m),
               cells_missing=miss,
               max_abs_d_offers=float((m.card_offers - m.n_offers).abs().max()),
               max_abs_d_card_rate=float((m.card_rate_o - m.card_rate).abs().max()),
               max_abs_d_control_pooled=float((m.control_rate_pooled_o - m.control_rate_pooled)
                                              .abs().max()),
               max_abs_d_control_card_mean=float((m.control_rate_card_mean_o
                                                  - m.control_rate_card_mean).abs().max()),
               cells_n_controls_differ=int((m.n_control_cards_o != m.n_control_cards).sum()))
    print("  o_top_weekly check:", out)
    if miss or out["max_abs_d_offers"] > 0 or out["max_abs_d_card_rate"] > 1e-12:
        stop("weekly cells do not reproduce o_top_weekly.csv's card offers and rates")
    return out


def write_part1(W, C, I, tag=""):
    W = W.assign(coef_pp=100 * W.coef, se_pp=100 * W.se,
                 gap_raw_pp=100 * (W.card_rate - W.control_rate_card_mean))
    cols = KEY + ["week", "block", "is_ref", "coef_pp", "se_pp", "n_offers", "card_picks",
                  "card_rate", "control_rate_card_mean", "control_rate_pooled", "control_offers",
                  "n_control_cards", "gap_raw_pp", "t_mean"]
    return W[cols], C, I


# ------------------------------------------------------------------------------ part 4

def fake_pairs(con, color, df):
    key = fake_host(color)
    n = df[df.ascension.notna() & ((df.block == "before") | (df.week <= H))]
    cnt = n.groupby(["card_id", "block"], observed=True).size().unstack("block")
    cnt = cnt.reindex(columns=["before", "after"]).fillna(0)
    pool = did.control_cards(key, df=df)
    elig = sorted(c for c in pool if c in cnt.index and cnt.loc[c].min() >= MIN_OFFERS)
    rng = np.random.default_rng([PSEUDO_SEED, zlib.crc32(key.encode())])
    return key, sorted(rng.choice(elig, min(N_PSEUDO, len(elig)), replace=False)), len(elig)


def part4(limit=None, colors=None, use_cache=True):
    t0 = time.time()
    con = db.connect()
    before, after = FAKE
    window = f"{before} -> {after}"
    W, C, I = [], [], []
    for color in did.CHARACTER_COLORS:
        if colors and color not in colors:
            continue

        def work():
            df = did.load_block_data(con, color, before, after)
            df = df[~df.card_id.isin(FAKE_DROP)]
            dfo = own_weeks(df, before, after)
            key, picks, n_elig = fake_pairs(con, color, df)
            if limit:
                picks = picks[:limit]
            w, c, i = [], [], []
            for p in picks:
                ts = time.time()
                k = dict(patch="fake", color=color, window=window, fit_on="all offers",
                         pseudo_card=p)
                res = did.placebo_fit(df, key, p, max_week_after=H)
                cw, cc, ci = run_pair(df, dfo, k, key, p, after, "all offers")
                ci.update(beta_pp=100 * res["beta"], se_pp=100 * res["se"],
                          z=res["beta"] / res["se"], z_first_tweak=res["beta"] / res["se"],
                          n_eligible=n_elig, fit_s=time.time() - ts)
                w.append(cw), c.append(cc), i.append(ci)
            print(f"  fake {color}: {len(picks)} of {n_elig} eligible, mean pair "
                  f"{np.mean([x['fit_s'] for x in i]):.1f} s; peak RSS {peak_gb():.1f} GB",
                  flush=True)
            return w, c, i
        name = f"p4_{color}" + (f"_l{limit}" if limit else "")
        w, c, i = cached(name, work) if use_cache else work()
        W += w; C += c; I += i
    print(f"  part 4: {time.time() - t0:.0f} s")
    return pd.concat(W, ignore_index=True), pd.concat(C, ignore_index=True), pd.DataFrame(I)


# ------------------------------------------------------------------------------ part 2

def cov_matrix(cv, weeks):
    pos = {w: i for i, w in enumerate(weeks)}
    V = np.full((len(weeks), len(weeks)), np.nan)
    for r in cv.itertuples():
        if r.week_i in pos and r.week_j in pos:
            V[pos[r.week_i], pos[r.week_j]] = V[pos[r.week_j], pos[r.week_i]] = r.cov_pp2
    return V


def broken_line(w, y, V):
    """coef_w = a + s w + d 1[w >= 0] with weights 1/se^2 (se^2 = diag V). Returns estimates,
    sandwich covariance (full V), naive covariance, and GLS chi^2 / df."""
    X = np.column_stack([np.ones(len(w)), w, (w >= 0).astype(float)])
    Wt = 1 / np.diag(V)
    A = np.linalg.inv((X.T * Wt) @ X)
    b = A @ (X.T * Wt) @ y
    B = (X.T * Wt)
    sand = A @ B @ V @ B.T @ A
    Vi = np.linalg.inv(V)
    bg = np.linalg.solve(X.T @ Vi @ X, X.T @ Vi @ y)
    r = y - X @ bg
    chi2, dof = float(r @ Vi @ r), len(w) - 3
    return b, sand, A, chi2, dof


def fit_pair(cells, cv, drop0=False):
    c = cells[~cells.is_ref & cells.week.between(FIT_LO, FIT_HI) & np.isfinite(cells.coef_pp)
              & np.isfinite(cells.se_pp)]
    if drop0:
        c = c[c.week != 0]
    c = c.sort_values("week")
    w = c.week.to_numpy(float)
    nb, na = int((w < 0).sum()), int((w >= 0).sum())
    if nb < 1 or na < 1 or len(w) < 4 or len(np.unique(w)) < 3:
        return dict(n_weeks_before=nb, n_weeks_after=na, error="too few weeks")
    V = cov_matrix(cv, list(c.week))
    if not np.isfinite(V).all():
        return dict(n_weeks_before=nb, n_weeks_after=na, error="covariance incomplete")
    b, S, N, chi2, dof = broken_line(w, c.coef_pp.to_numpy(float), V)
    return dict(a=b[0], s=b[1], d=b[2], se_s=np.sqrt(S[1, 1]), se_d=np.sqrt(S[2, 2]),
                cov_sd=S[1, 2], se_s_naive=np.sqrt(N[1, 1]), se_d_naive=np.sqrt(N[2, 2]),
                cov_sd_naive=N[1, 2], chi2=chi2, dof=dof, chi2_df=chi2 / dof if dof else np.nan,
                n_weeks_before=nb, n_weeks_after=na, weeks_used=" ".join(str(int(x)) for x in w),
                error="")


def part2():
    W = pd.read_csv(f"{OUT}/aa_weekly.csv", keep_default_na=False, na_values=[""])
    C = pd.read_csv(f"{OUT}/aa_cov.csv", keep_default_na=False, na_values=[""])
    I = pd.read_csv(f"{OUT}/aa_pairs.csv", keep_default_na=False, na_values=[""])
    W["is_ref"] = W.is_ref.astype(str).str.lower() == "true"
    cg = {k: g for k, g in C.groupby(KEY, sort=False)}
    rows, ii = [], I.set_index(KEY)
    for k, cells in W.groupby(KEY, sort=False):
        info = ii.loc[k]
        for spec, drop0 in (("weeks -6..3", False), ("week 0 dropped", True)):
            f = fit_pair(cells, cg[k], drop0)
            r = dict(zip(KEY, k), spec=spec, beta_pp=info.beta_pp, se_pp=info.se_pp, z=info.z,
                     delta_weeks=info.delta_weeks, delta_weeks_own=info.delta_weeks_own, **f)
            if not f.get("error"):
                r.update(trend_pp=f["s"] * info.delta_weeks,
                         se_trend_pp=abs(info.delta_weeks) * f["se_s"],
                         trend_own_pp=f["s"] * info.delta_weeks_own,
                         step_plus_trend_pp=f["d"] + f["s"] * info.delta_weeks)
            rows.append(r)
    F = pd.DataFrame(rows)
    order = KEY + ["spec", "beta_pp", "se_pp", "z", "a", "s", "se_s", "se_s_naive", "d", "se_d",
                   "se_d_naive", "cov_sd", "cov_sd_naive", "chi2", "dof", "chi2_df",
                   "n_weeks_before", "n_weeks_after", "weeks_used", "delta_weeks",
                   "delta_weeks_own", "trend_pp", "se_trend_pp", "trend_own_pp",
                   "step_plus_trend_pp", "error"]
    F = F.reindex(columns=order)
    print(F.groupby(["patch", "spec"]).error.apply(lambda e: (e != "").sum()).rename("errors"))
    return save("aa_fits", F)


# ------------------------------------------------------------------------------ part 3
# Phil's post-check statistic (TRIAGE AA): J = ExcVar(d) / ExcVar(beta), T = ExcVar(s Delta) /
# ExcVar(beta), bands on J then T, intervals from 2,000 resamples of pseudo cards. The same
# function serves the real pairs and every simulated dataset of the benchmark.

STATS = ["excvar_d", "excvar_trend", "exccov_d_trend", "excvar_beta", "J", "T", "cov_frac",
         "step_share"]


def cluster_weights(cards, n_boot, rng):
    """Frequency weights (n_boot x pairs) for resampling pseudo cards with replacement (a card
    with an all-offers and an upgraded-offers pair is one cluster). Row 0 is not special."""
    ids, uniq = pd.factorize(pd.Series(cards))
    k = len(uniq)
    counts = rng.multinomial(k, np.full(k, 1 / k), size=n_boot)
    return counts[:, ids].astype(float)


def wstats(Wt, d, se_d, T, se_T, dl_cov, b, se_b):
    """The statistics under frequency weights Wt (rows = resamples). Arrays are per pair:
    d, its SE; trend s Delta, its SE; Delta x cov(s, d); beta, its SE (all pp)."""
    n = Wt.sum(1)
    m = lambda x: (Wt @ x) / n
    var = lambda x: (Wt @ (x * x) - n * m(x) ** 2) / (n - 1)
    cov = (Wt @ (d * T) - n * m(d) * m(T)) / (n - 1)
    ev_d = var(d) - m(se_d ** 2)
    ev_t = var(T) - m(se_T ** 2)
    ec = cov - m(dl_cov)
    ev_b = var(b) - m(se_b ** 2)
    with np.errstate(divide="ignore", invalid="ignore"):
        ok_b = ev_b > 0
        J = np.where(ok_b, ev_d / ev_b, np.nan)
        Tf = np.where(ok_b, ev_t / ev_b, np.nan)
        cf = np.where(ok_b, 2 * ec / ev_b, np.nan)
        den = ev_d + ev_t
        sh = np.where(den > 0, ev_d / den, np.nan)
    return dict(excvar_d=ev_d, excvar_trend=ev_t, exccov_d_trend=ec, excvar_beta=ev_b, J=J,
                T=Tf, cov_frac=cf, step_share=sh)


def arrays(g):
    return (g.d.to_numpy(float), g.se_d.to_numpy(float), g.trend_pp.to_numpy(float),
            g.se_trend_pp.to_numpy(float), (g.delta_weeks * g.cov_sd).to_numpy(float),
            g.beta_pp.to_numpy(float), g.se_pp.to_numpy(float))


def band(x):
    if not np.isfinite(x):
        return "undefined"
    return "high" if x >= BANDS[1] else "low" if x <= BANDS[0] else "mid"


def read_jt(J, Jlo, Jhi, T, Tlo, Thi):
    """The declared reading: bands on J; if J is low, bands on T. An interval spanning two
    bands is unresolved."""
    bj, bl, bh = band(J), band(Jlo), band(Jhi)
    if "undefined" in (bj, bl, bh):
        return "undefined"
    if bl != bh:
        return "unresolved (J interval spans two bands)"
    if bj == "high":
        return "mostly jumps"
    if bj == "mid":
        return "mixed"
    bt, tl, th = band(T), band(Tlo), band(Thi)
    if "undefined" in (bt, tl, th) or tl != th:
        return "not mostly jumps; T unresolved"
    return {"high": "not mostly jumps; mostly trends", "mid": "not mostly jumps; T mixed",
            "low": "not mostly jumps; T low"}[bt]


def summarize(arr, Wb):
    """Point statistics, intervals and the reading for one set of pairs."""
    one = np.ones((1, len(arr[0])))
    pt = {k: float(v[0]) for k, v in wstats(one, *arr).items()}
    bs = wstats(Wb, *arr)
    r = dict(pt)
    for k in STATS:
        v = bs[k]
        r[f"{k}_lo"], r[f"{k}_hi"] = (np.nanpercentile(v, [2.5, 97.5]) if np.isfinite(v).any()
                                      else (np.nan, np.nan))
    r["boot_undefined_J"] = int(np.isnan(bs["J"]).sum())
    r["reading"] = read_jt(r["J"], r["J_lo"], r["J_hi"], r["T"], r["T_lo"], r["T_hi"])
    return r, bs


def part3():
    F = pd.read_csv(f"{OUT}/aa_fits.csv", keep_default_na=False, na_values=[""])
    F = F[F.error.fillna("") == ""]
    B = pd.read_csv(f"{OUT}/aa_benchmark_bands.csv")
    passed = {(r.patch, r.spec): bool(r.passes) for r in B.drop_duplicates(["patch", "spec"])
              .itertuples()}
    rows, boots = [], {}
    for spec, fs in F.groupby("spec", sort=False):
        for patch, gp in fs.groupby("patch", sort=False):
            for sub, g in (("all pairs", gp), ("all-offers pairs", gp[gp.fit_on == "all offers"]),
                           ("|z| >= 4", gp[gp.z.abs() >= 4])):
                base = dict(spec=spec, patch=patch, subset=sub, n_pairs=len(g),
                            n_cards=g.pseudo_card.nunique(),
                            benchmark_passes=passed.get((patch, spec)))
                if len(g) < 5:
                    rows.append(base)
                    continue
                rng = np.random.default_rng(BOOT_SEED)
                Wb = cluster_weights(g.pseudo_card, N_BOOT, rng)
                r, bs = summarize(arrays(g), Wb)
                boots[(spec, patch, sub)] = bs
                r = dict(base, mean_delta_weeks=g.delta_weeks.mean(), **r)
                if not passed.get((patch, spec), False):
                    r["reading"] = "descriptive only (benchmark failed): " + r["reading"]
                rows.append(r)
    S = pd.DataFrame(rows)
    # week 0 dropped against the primary: a different band -> unresolved, for passing variants
    S["primary_reading"] = ""
    S["week0_rule"] = ""
    for i, r in S[S.spec == "week 0 dropped"].iterrows():
        p = S[(S.spec == "weeks -6..3") & (S.patch == r.patch) & (S.subset == r.subset)]
        if not len(p):
            continue
        S.at[i, "primary_reading"] = p.reading.iloc[0]
        if not r.benchmark_passes:
            S.at[i, "week0_rule"] = ("not applied: week-0-dropped variant fails the benchmark"
                                     + (" (not identifiable: two pre-release weeks)"
                                        if r.patch == "second" else ""))
        elif str(r.reading) != str(p.reading.iloc[0]):
            S.at[i, "week0_rule"] = "different reading from the primary: unresolved"
        else:
            S.at[i, "week0_rule"] = "same reading as the primary"
    # fake against MP2: ratio of ExcVar(d), independent resamples
    fr = []
    for spec in F.spec.unique():
        bf, b2 = boots.get((spec, "fake", "all pairs")), boots.get((spec, "second", "all pairs"))
        if bf is None or b2 is None:
            continue
        pf = S[(S.spec == spec) & (S.patch == "fake") & (S.subset == "all pairs")].iloc[0]
        p2 = S[(S.spec == spec) & (S.patch == "second") & (S.subset == "all pairs")].iloc[0]
        ratio = pf.excvar_d / p2.excvar_d
        with np.errstate(divide="ignore", invalid="ignore"):
            rb = bf["excvar_d"] / b2["excvar_d"]
        lo, hi = np.nanpercentile(rb, [2.5, 97.5])
        out = ("releases produce jumps whether or not cards change" if lo >= FAKE_CUT[1] else
               "jumps come with card changes" if hi <= FAKE_CUT[0] else "unresolved")
        fr.append(dict(spec=spec, patch="fake / second", subset="all pairs",
                       excvar_d=pf.excvar_d, excvar_d_lo=pf.excvar_d_lo, excvar_d_hi=pf.excvar_d_hi,
                       ratio_excvar_d_fake_mp2=ratio, ratio_lo=lo, ratio_hi=hi, reading=out))
    S = pd.concat([S, pd.DataFrame(fr)], ignore_index=True)
    pd.set_option("display.width", 260)
    show = ["spec", "patch", "subset", "n_pairs", "excvar_beta", "excvar_d", "excvar_trend",
            "exccov_d_trend", "J", "J_lo", "J_hi", "T", "T_lo", "T_hi", "reading", "week0_rule",
            "ratio_excvar_d_fake_mp2", "ratio_lo", "ratio_hi"]
    print(S.reindex(columns=show).round(3).to_string(index=False))
    return save("aa_share", S)


# ---------------------------------------------------------------------------- benchmark

def bench_prep():
    W = pd.read_csv(f"{OUT}/aa_weekly.csv", keep_default_na=False, na_values=[""])
    C = pd.read_csv(f"{OUT}/aa_cov.csv", keep_default_na=False, na_values=[""])
    I = pd.read_csv(f"{OUT}/aa_pairs.csv", keep_default_na=False, na_values=[""])
    W["is_ref"] = W.is_ref.astype(str).str.lower() == "true"
    cg = {k: g for k, g in C.groupby(KEY, sort=False)}
    ii = I.set_index(KEY)
    prep = {}
    for k, cells in W.groupby(KEY, sort=False):
        tref = cells.t_mean[cells.is_ref].iloc[0]
        c = cells[~cells.is_ref & cells.week.between(FIT_LO, FIT_HI) & np.isfinite(cells.se_pp)]
        c = c.sort_values("week")
        for drop0 in (False, True):
            cc = c[c.week != 0] if drop0 else c
            w = cc.week.to_numpy(float)
            if (w < 0).sum() < 1 or (w >= 0).sum() < 1 or len(w) < 4 or len(np.unique(w)) < 3:
                continue
            V = cov_matrix(cg[k], list(cc.week))
            if not np.isfinite(V).all():
                continue
            prep[(k, drop0)] = (w, cc.t_mean.to_numpy(float) - tref, V, np.linalg.cholesky(V),
                                float(ii.loc[k].delta_weeks), float(ii.loc[k].se_pp))
    return I, prep


def simulate(ks, prep, drop0, scen, ev_b, rng):
    """One simulated dataset: per pair the arrays wstats takes (only coefficients and beta are
    simulated; cells, covariance, Delta and SEs are the real pair's)."""
    out = []
    for k in ks:
        w, tt, V, L, dl, se_b = prep[(k, drop0)]
        s = rng.normal(0, np.sqrt(ev_b) / abs(dl)) if scen == "pure trend" else 0.0
        d = rng.normal(0, np.sqrt(ev_b)) if scen == "pure step" else 0.0
        y = s * tt + d * (w >= 0) + L @ rng.standard_normal(len(w))
        b, S, _, _, _ = broken_line(w, y, V)
        beta = s * dl + d + rng.normal(0, se_b)
        out.append((b[2], np.sqrt(S[2, 2]), b[1] * dl, abs(dl) * np.sqrt(S[1, 1]),
                    dl * S[1, 2], beta, se_b))
    a = np.array(out)
    return tuple(a[:, i] for i in range(7))


def benchmark():
    """Known-answer check, both the failed declared version (mean step share, kept) and
    Phil's post-check pass test (full procedure with intervals and bands on each simulated
    dataset; passes if the wrong band comes up in <= 5% of simulations)."""
    I, prep = bench_prep()
    rng = np.random.default_rng(SIM_SEED)
    rows, reads = [], []
    for patch, gi in I.groupby("patch", sort=False):
        ev_b = gi.beta_pp.var(ddof=1) - (gi.se_pp ** 2).mean()
        keys = [tuple(r) for r in gi[KEY].itertuples(index=False)]
        for drop0 in (False, True):
            spec = "week 0 dropped" if drop0 else "weeks -6..3"
            ks = [k for k in keys if (k, drop0) in prep]
            cards = [k[KEY.index("pseudo_card")] for k in ks]
            Wb = cluster_weights(cards, N_BOOT, np.random.default_rng(BOOT_SEED))
            for scen in ("pure trend", "pure step", "noise only"):
                sims, rd = [], []
                for _ in range(N_SIM):
                    arr = simulate(ks, prep, drop0, scen, ev_b, rng)
                    r, _ = summarize(arr, Wb)
                    sims.append(r)
                    rd.append(r["reading"])
                s = pd.DataFrame(sims)
                rd = pd.Series(rd)
                for reading, n in rd.value_counts().items():
                    reads.append(dict(patch=patch, spec=spec, scenario=scen, reading=reading,
                                      n=int(n), share=n / N_SIM))
                wrong = (rd.str.startswith("not mostly jumps").mean() if scen == "pure step" else
                         (rd == "mostly jumps").mean() if scen == "pure trend" else np.nan)
                correct = ((rd == "mostly jumps").mean() if scen == "pure step" else
                           rd.str.startswith("not mostly jumps").mean() if scen == "pure trend"
                           else np.nan)
                sh = s.step_share.to_numpy(float)
                rows.append(dict(
                    patch=patch, spec=spec, scenario=scen, n_pairs=len(ks), n_sims=N_SIM,
                    placebo_excvar_beta=ev_b,
                    mean_J=s.J.mean(), median_J=s.J.median(), mean_T=s["T"].mean(),
                    median_T=s["T"].median(), mean_excvar_d=s.excvar_d.mean(),
                    mean_excvar_trend=s.excvar_trend.mean(), mean_excvar_beta=s.excvar_beta.mean(),
                    mean_exccov=s.exccov_d_trend.mean(),
                    wrong_band_rate=wrong, correct_band_rate=correct,
                    mostly_trends_rate=((rd == "not mostly jumps; mostly trends").mean()
                                        if scen == "pure trend" else np.nan),
                    unresolved_rate=rd.str.contains("unresolved").mean(),
                    # the failed declared check, kept: mean per-simulation step share
                    old_mean_step_share=np.nanmean(sh) if np.isfinite(sh).any() else np.nan,
                    old_step_share_undefined=int(np.isnan(sh).sum())))
                r = rows[-1]
                print(f"  {patch} {spec} {scen}: J {r['median_J']:.2f}, T {r['median_T']:.2f}; "
                      f"wrong {r['wrong_band_rate']}, correct {r['correct_band_rate']}, "
                      f"unresolved {r['unresolved_rate']:.2f}", flush=True)
    Bt = pd.DataFrame(rows)
    pt = Bt[Bt.scenario != "noise only"].groupby(["patch", "spec"]).wrong_band_rate.max()
    Bt["passes"] = [bool(pt.get((p, sp), np.nan) <= 0.05) for p, sp in zip(Bt.patch, Bt.spec)]
    save("aa_benchmark_bands", Bt)
    save("aa_benchmark_readings", pd.DataFrame(reads))
    return Bt


# ------------------------------------------------------------------------------ part 5

def part5():
    W = pd.read_csv(f"{OUT}/aa_weekly.csv", keep_default_na=False, na_values=[""])
    F = pd.read_csv(f"{OUT}/aa_fits.csv", keep_default_na=False, na_values=[""])
    F = F[(F.spec == "weeks -6..3") & (F.error.fillna("") == "")].set_index(KEY)
    rows = []
    for k, c in W[W.block == "after"].groupby(KEY, sort=False):
        g = c.set_index("week").coef_pp
        if k not in F.index or not {0, 2, 3} <= set(g.index):
            rows.append(dict(zip(KEY, k), spike_fade=np.nan, reason="weeks 0, 2, 3 not all present"))
            continue
        g0, g23, d = g[0], (g[2] + g[3]) / 2, F.loc[k].d
        rows.append(dict(zip(KEY, k), gap_w0=g0, gap_w23=g23, d=d, z=F.loc[k].z,
                         spike_fade=bool(abs(g23) < 0.5 * abs(g0) and np.sign(g0) == np.sign(d)),
                         reason=""))
    P = pd.DataFrame(rows)
    out = []
    for patch, g in P.groupby("patch", sort=False):
        for sub, s in (("all pairs", g), ("|z| >= 4", g[g.z.abs() >= 4])):
            ok = s[s.spike_fade.notna()]
            out.append(dict(table="spike and fade", patch=patch, color="all", subset=sub,
                            n_pairs=len(s), n_defined=len(ok),
                            n_spike_fade=int(ok.spike_fade.astype(bool).sum()),
                            share_spike_fade=ok.spike_fade.astype(bool).mean() if len(ok) else np.nan))
    Fd = F.reset_index()
    for keys, g in [((p, "all"), g) for p, g in Fd.groupby("patch", sort=False)] + \
            [(k, g) for k, g in Fd.groupby(["patch", "color"], sort=False)]:
        out.append(dict(table="sign of d", patch=keys[0], color=keys[1], subset="all pairs",
                        n_pairs=len(g), n_up=int((g.d > 0).sum()), n_down=int((g.d < 0).sum()),
                        share_up=(g.d > 0).mean(), mean_d=g.d.mean()))
    O = pd.DataFrame(out)
    print(O.round(3).to_string(index=False))
    return save("aa_shape_counts", O)


# ------------------------------------------------------------------------ gates and timing

def check():
    con = db.connect()
    P = load_pairs()
    print(f"  pairs: {P.groupby('patch').size().to_dict()}; first-tweak z equals the saved "
          f"first-tweak row by construction; pair z vs first-tweak z max |dz| "
          f"{(P.z - P.z_first_tweak).abs().max():.3f}")
    pick = pd.concat([P[P.patch == pt].iloc[[0, -1]] for pt in ("first", "second")])
    for r in pick.itertuples():
        df = did.load_block_data(con, r.color, r.before_builds, r.after_builds)
        res = did.placebo_fit(df, r.card_patch_id, r.pseudo_card, max_week_after=H,
                              **fit_kw(r.fit_on))
        dz = abs(res["beta"] / res["se"] - r.z_first_tweak)
        print(f"  refit {r.patch} {r.color} {r.pseudo_card} ({r.fit_on}): |dz| {dz:.1e}")
        if dz > 1e-4:
            stop(f"{r.pseudo_card}: refit z differs from the saved z by {dz}")
        dfo = own_weeks(df, r.before_builds, r.after_builds)
        cells, V, _ = event_study(dfo, r.card_patch_id, r.pseudo_card, r.after_builds,
                                  **fit_kw(r.fit_on))
        print(f"    event study: {len(cells)} cells, weeks {sorted(cells.week.unique())}, "
              f"vcov {V.shape}, symmetric {np.allclose(V, V.T)}")
    print("  gates pass")


def time_test():
    t0 = time.time()
    W, C, I = part1(limit=3, colors=["silent"], use_cache=False)
    print(f"  {len(I)} pairs in {time.time() - t0:.0f} s; mean pair {I.fit_s.mean():.1f} s")
    t1 = time.time()
    W4, C4, I4 = part4(limit=2, colors=["silent"], use_cache=False)
    print(f"  fake: {len(I4)} pairs in {time.time() - t1:.0f} s; mean pair {I4.fit_s.mean():.1f} s")
    P = load_pairs()
    nwin = P.groupby(["patch", "color"]).ngroups
    est = (463 * I.fit_s.mean() + 100 * I4.fit_s.mean()) / 60 + (nwin + 5) * 0.3
    print(f"  estimate: part 1 ~ {463 * I.fit_s.mean() / 60:.0f} min, part 4 ~ "
          f"{100 * I4.fit_s.mean() / 60:.0f} min, plus {nwin + 5} loads; total ~ {est:.0f} min")


def privacy():
    for f in sorted(glob.glob(f"{OUT}/aa_*.csv")):
        d = pd.read_csv(f)
        check_output(os.path.basename(f)[:-4], d)
        bad = [c for c in d.columns if any(k in c.lower() for k in ("run", "token", "hash",
                                                                     "uploader"))]
        if bad:
            stop(f"{f}: columns {bad}")
        print(f"  ok {f} ({len(d)} rows, {d.shape[1]} columns)")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--time", action="store_true")
    ap.add_argument("--part", type=int, choices=(1, 2, 3, 4, 5))
    ap.add_argument("--benchmark", action="store_true")
    ap.add_argument("--privacy", action="store_true")
    a = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)
    if a.check:
        check()
    if a.time:
        time_test()
    if a.part == 1:
        W, C, I = part1()
        check_o_top(W)
        W, C, I = write_part1(W, C, I)
        save("aa_weekly", W), save("aa_cov", C), save("aa_pairs", I.drop(columns="fit_s"))
    if a.part == 4:
        W4, C4, I4 = part4()
        W4, C4, I4 = write_part1(W4, C4, I4)
        for name, new in (("aa_weekly", W4), ("aa_cov", C4), ("aa_pairs", I4.drop(columns="fit_s"))):
            old = pd.read_csv(f"{OUT}/{name}.csv", keep_default_na=False, na_values=[""])
            save(name, pd.concat([old[old.patch != "fake"], new], ignore_index=True))
    if a.benchmark:
        benchmark()
    if a.part == 2:
        part2()
    if a.part == 3:
        part3()
    if a.part == 5:
        part5()
    if a.privacy:
        privacy()
