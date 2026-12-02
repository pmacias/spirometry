"""Section Z (POST HOC, EXPLORATORY): carryover from the previous stable release.

Proposed by Phil on 2026-12-02 after reading the "Unchanged cards that moved" page (section X).
Do cards changed at the previous stable release inflate the next window's placebo spread, and
do they move that window's tweak estimates as controls? Changes no factor, number, guide,
dashboard or headline. Rules, written before running, are in TRIAGE.md section Z.

    python triage/scripts/z_carryover.py --sets      # carryover sets -> z_carryover_set.csv
    python triage/scripts/z_carryover.py --part 1    # saved placebos without carryover cards
    python triage/scripts/z_carryover.py --time      # gate + a few refits, runtime estimate
    python triage/scripts/z_carryover.py --part 2    # placebos refit, carryover out of controls
    python triage/scripts/z_carryover.py --part 3    # the 17 MP2 tweaks, carryover out of controls
    python triage/scripts/z_carryover.py --privacy   # check every z_*.csv

Carryover set (main): for each window, did.window_changes(previous stable, the window's before
block)[0], i.e. cards changed between the previous stable build and the window's start, by the
rule windows.csv uses. MP2 (v0.103.3 -> v0.107.1): previous stable v0.99.1. MP1 (v0.99.1 ->
v0.103.2): previous stable v0.98.3. Variant (MP2 only): card_changes.csv rows with
stable_build v0.103.2 whose change_kind contains "tweak" or "rework".

Dropping a card from the controls = dropping its rows from the window's frame before
did.placebo_fit / did.fit_did (control_cards(df=...) keeps only cards seen in the frame). The
pseudo card and the real treated card are never dropped. src/ is not edited (as G3).

Run from the repository root. Reads runs.duckdb read-only (parts 2-3), data/analysis/
{placebo_h3,did_h3}.parquet, triage/out_final/{s_placebo_z,q_tau}.csv and reference/*.csv
(not reference/raw/: colors come from db.use_derived_colors()). Writes triage/out_final/z_*.csv
(TRIAGE_OUT overrides): card-level and aggregate rows only, no run IDs, tokens or hashes.
"""
import argparse
import glob
import os
import sys
import time

import numpy as np
import pandas as pd

sys.path.insert(0, "triage/scripts")
import db  # noqa: E402
import q_nudge as q  # noqa: E402  (mle, robust_sd, cluster_boot, pct)
from spirometry import did  # noqa: E402
from spirometry.export import check_output  # noqa: E402

OUT = os.environ.get("TRIAGE_OUT", "triage/out_final")
AN = "data/analysis"
PLACEBO, FITS = f"{AN}/placebo_h3.parquet", f"{AN}/did_h3.parquet"
H = 3                                           # weeks 0-3, as placebo_h3 and did_h3
FACTORS = {"first": 4.10, "second": 2.67}       # export.PLACEBO_FACTORS_H3
CAL_Z = 2
N_BOOT, SEED = 2000, 20261202
WINDOWS = {  # patch -> (previous stable block, the window's before block, after block)
    "first": (["v0.98.3"], ["v0.99.1"], ["v0.103.2"]),
    "second": (["v0.99.1"], ["v0.103.3"], ["v0.107.1"]),
}
SAVED_CLEAR_MP2 = 2                             # calibrated_counts: 2 of 17 at weeks 0-3
PAIR = ["patch", "color", "fit_on", "pseudo_card"]

db.use_derived_colors()


def save(name, df):
    check_output(name, df)
    df.to_csv(f"{OUT}/{name}.csv", index=False)
    print(f"  saved {OUT}/{name}.csv ({len(df)} rows)")
    return df


def stop(msg):
    raise SystemExit(f"GATE FAILED: {msg}")


# ------------------------------------------------------------------------------- the sets

def carryover_sets():
    """{name: (patch it applies to, set of card_id)}."""
    sets = {}
    for patch, (prev, before, _) in WINDOWS.items():
        sets[f"main {patch}"] = (patch, set(did.window_changes(prev, before)[0]))
    cc = did._csv("reference/card_changes.csv")
    v = cc[(cc.stable_build == "v0.103.2")
           & cc.change_kind.str.contains("tweak|rework", regex=True)]
    sets["variant second"] = ("second", set(v.card_id))
    return sets


def load_pairs():
    """s_placebo_z.csv (the 463 pairs), gated against the factors and q_tau."""
    p = pd.read_csv(f"{OUT}/s_placebo_z.csv", keep_default_na=False, na_values=[""])
    n = p.groupby("patch").size().to_dict()
    if n != {"first": 217, "second": 246}:
        stop(f"s_placebo_z pairs {n}, expected 217 / 246")
    for pt, f in FACTORS.items():
        rs = q.robust_sd(p.z[p.patch == pt])
        if round(rs, 2) != f:
            stop(f"{pt}: robust sd {rs:.4f}, factor {f}")
    t = pd.read_csv(f"{OUT}/q_tau.csv")
    t = t[(t.subset == "all pairs") & (t.scale == "pp")].set_index("fit").tau
    for pt in FACTORS:
        g = p[p.patch == pt]
        tau = q.mle(g.beta_pp, g.se_pp)[0]
        if abs(tau - t[pt]) > 1e-4:
            stop(f"{pt}: tau {tau:.5f} vs q_tau {t[pt]:.5f}")
    return p


def part_sets():
    sets = carryover_sets()
    pairs = pd.read_csv(f"{OUT}/s_placebo_z.csv", keep_default_na=False, na_values=[""])
    colors = did.card_colors()
    cc = did._csv("reference/card_changes.csv")
    ts = did._csv("reference/tweak_sizes.csv")
    ts = ts[ts.solo_estimable == "yes"]
    ctrl = {pt: [set(did.control_cards(c)) for c in ts.card_patch_id[ts.stable_build == sb]]
            for pt, sb in (("first", "v0.103.2"), ("second", "v0.107.1"))}
    rar = dict(zip(pairs.pseudo_card, pairs.rarity))
    for r in cc.itertuples():
        if r.rarity:
            rar.setdefault(r.card_id, r.rarity)
    cards = sorted(set().union(*(s for _, s in sets.values())))
    rows = []
    for c in cards:
        k = cc[cc.card_id == c]
        kinds = lambda sb: " ".join(sorted(set(k.change_kind[k.stable_build == sb]))) or ""
        rows.append(dict(
            card=c, color=colors.get(c, ""), rarity=rar.get(c, ""),
            change_kind_v0_103_2=kinds("v0.103.2"),
            in_main_second=c in sets["main second"][1],
            in_variant_second=c in sets["variant second"][1],
            in_main_first=c in sets["main first"][1],
            placebo_pairs_second=int(((pairs.patch == "second") & (pairs.pseudo_card == c)).sum()),
            placebo_pairs_first=int(((pairs.patch == "first") & (pairs.pseudo_card == c)).sum()),
            control_in_tweaks_second=sum(c in s for s in ctrl["second"]),
            control_in_tweaks_first=sum(c in s for s in ctrl["first"]),
            n_tweaks_second=len(ctrl["second"]), n_tweaks_first=len(ctrl["first"])))
    T = pd.DataFrame(rows)
    for name, (pt, s) in sets.items():
        print(f"  {name}: {len(s)} cards; character colors "
              f"{T[T.card.isin(s) & (T.color != '')].color.value_counts().to_dict()}")
    # aside: the other v0.98 stables against v0.99.1 (MP1's rule uses v0.98.3 only)
    for b in ("v0.98.1", "v0.98.2"):
        print(f"  aside: window_changes({b}, v0.99.1): "
              f"{len(did.window_changes([b], ['v0.99.1'])[0])} cards")
    return save("z_carryover_set", T)


# ------------------------------------------------------------------------------- part 1

def stats(g):
    """The part's statistics on a set of pairs (beta_pp, se_pp, z, pseudo_card)."""
    z = g.z.to_numpy(float)
    out = dict(n_pairs=len(g), n_cards=g.pseudo_card.nunique(), robust_sd_z=q.robust_sd(z),
               sd_z=float(np.std(z, ddof=1)) if len(z) > 1 else np.nan,
               share_abs_z_gt2=float((np.abs(z) > 2).mean()) if len(z) else np.nan,
               share_abs_z_ge4=float((np.abs(z) >= 4).mean()) if len(z) else np.nan,
               n_abs_z_ge4=int((np.abs(z) >= 4).sum()))
    if len(g) >= 2:
        bt = q.cluster_boot(g.pseudo_card.to_numpy(), lambda i: q.robust_sd(z[i]),
                            n=N_BOOT, seed=SEED)
        out["robust_sd_lo"], out["robust_sd_hi"] = q.pct(bt)
        out["tau_pp"] = q.mle(g.beta_pp, g.se_pp)[0]
    else:
        out["robust_sd_lo"] = out["robust_sd_hi"] = out["tau_pp"] = np.nan
    return out


def subsets(p, s):
    inn = p.pseudo_card.isin(s)
    return (("all pairs", p), ("without carryover", p[~inn]), ("carryover only", p[inn]))


def part1(pairs=None):
    t0 = time.time()
    p = load_pairs() if pairs is None else pairs
    rows = []
    for name, (pt, s) in carryover_sets().items():
        g = p[p.patch == pt]
        scopes = [("patch", "all", g)]
        if pt == "second":
            scopes += [("character", c, g[g.color == c]) for c in sorted(g.color.unique())]
        for scope, color, gg in scopes:
            for sub, x in subsets(gg, s):
                rows.append(dict(patch=pt, carryover_set=name, scope=scope, color=color,
                                 subset=sub, n_carryover_cards=len(s), **stats(x)))
    R = save("z_part1", pd.DataFrame(rows))
    show(R[R.scope == "patch"])
    rule1(R)
    print(f"  part 1: {time.time() - t0:.0f} s")
    return R


def show(R):
    cols = ["patch", "carryover_set", "color", "subset", "n_pairs", "n_cards", "robust_sd_z",
            "robust_sd_lo", "robust_sd_hi", "sd_z", "share_abs_z_gt2", "share_abs_z_ge4",
            "tau_pp"]
    with pd.option_context("display.width", 250, "display.max_columns", 30):
        print(R[[c for c in cols if c in R]].round(3).to_string(index=False))


def rule1(R):
    """The declared part 1 rules, applied mechanically (printed; TRIAGE.md states them)."""
    f = FACTORS["second"]
    for name in ("main second", "variant second"):
        r = R[(R.carryover_set == name) & (R.scope == "patch")].set_index("subset")
        w = r.loc["without carryover"]
        if w.robust_sd_z < 0.8 * f and w.robust_sd_hi < f:
            v = "carryover is a large part of MP2's spread"
        elif w.robust_sd_z >= f:
            v = "carryover is not a large part"
        else:
            v = "unresolved"
        c = r.loc["carryover only"]
        if c.robust_sd_lo > w.robust_sd_hi:
            v2 = "carryover cards more spread out (intervals don't overlap)"
        elif c.robust_sd_hi < w.robust_sd_lo:
            v2 = "carryover cards less spread out (intervals don't overlap; not a declared outcome)"
        else:
            v2 = "overlapping: no evidence they differ"
        print(f"  rule, {name}: without carryover {w.robust_sd_z:.2f} "
              f"[{w.robust_sd_lo:.2f}, {w.robust_sd_hi:.2f}] -> {v}")
        print(f"  rule, {name}: carryover only {c.robust_sd_z:.2f} "
              f"[{c.robust_sd_lo:.2f}, {c.robust_sd_hi:.2f}] vs rest -> {v2}")


# ------------------------------------------------------------------------------- refits

def window_of(patch):
    _, before, after = WINDOWS[patch]
    return " ".join(before), " ".join(after)


def refit_placebo(con, patch, drop, limit=None, colors=None, check=False):
    """placebo_h3's rows of `patch` whose pseudo card is not in `drop`, refit with `drop`'s
    cards out of the frame (so out of every control group). check=True: no cards dropped
    (the gate: reproduce the saved z). Returns placebo_all-format rows."""
    P = pd.read_parquet(PLACEBO)
    P = P[(P.patch == patch) & (P.error == "") & ~P.pseudo_card.isin(drop)]
    ts = did._csv("reference/tweak_sizes.csv").set_index("card_patch_id")
    before, after = window_of(patch)
    rows = []
    for color, g in P.groupby("color", sort=True):
        if colors and color not in colors:
            continue
        if limit:
            g = g.head(limit)
        t = time.time()
        df = did.load_block_data(con, color, before, after)
        if not check:
            df = df[~df.card_id.isin(drop)]
        tl = time.time() - t
        for r in g.to_dict("records"):
            up = ts.loc[r["card_patch_id"], "upgrade_only"] == "yes"
            kw = dict(max_week_after=H, **({"upgraded": True} if up else {}))
            row = dict(r, error="")
            ts0 = time.time()
            try:
                res = did.placebo_fit(df, r["card_patch_id"], r["pseudo_card"], **kw)
                row.update({k: res[k] for k in did.PLACEBO_FIT_KEYS})
                row["z"] = res["beta"] / res["se"] if res["se"] > 0 else np.nan
            except Exception as e:
                row.update(beta=np.nan, se=np.nan, z=np.nan, error=f"{type(e).__name__}: {e}")
            row["z_saved"], row["n_control_cards_saved"] = r["z"], r["n_control_cards"]
            row["fit_s"] = time.time() - ts0
            rows.append(row)
        print(f"  {patch} {color}: load {tl:.1f} s, {len(g)} fits, mean fit "
              f"{np.mean([x['fit_s'] for x in rows[-len(g):]]):.1f} s", flush=True)
        del df
    return pd.DataFrame(rows)


def refit_tweaks(con, drop, tweaks=None, check=False):
    """did_h3's MP2 tweaks refit with `drop`'s cards (minus the treated card) out of the frame."""
    D = pd.read_parquet(FITS)
    D = D[(D.stable_build == "v0.107.1") & (D.error == "")]
    if tweaks is not None:
        D = D[D.index.isin(tweaks)]
    rows = []
    before, after = window_of("second")
    for color, g in D.groupby("color", sort=True):
        df0 = did.load_block_data(con, color, before, after)
        for cpid, r in g.iterrows():
            df = df0 if check else df0[~df0.card_id.isin(drop - {r.card_id})]
            kw = dict(max_week_after=H, **({"upgraded": True} if r.upgrade_only == "yes" else {}))
            t = time.time()
            res = did.fit_did(df, cpid, **kw)
            rows.append(dict(card_patch_id=cpid, card_id=r.card_id, color=color,
                             fit_on=r.fit_on, beta_saved=r.beta, se_saved=r.se,
                             n_controls_saved=r.n_control_cards, beta=res["beta"],
                             se=res["se"], n_controls=res["n_control_cards"],
                             fit_s=time.time() - t))
        del df0
    return pd.DataFrame(rows)


def gate_placebo(R):
    dz = (R.z - R.z_saved).abs().max()
    if not dz < 1e-6:
        stop(f"placebo refit without drops: max |dz| {dz:.2e}")
    print(f"  gate: {len(R)} placebo fits reproduce saved z (max |dz| {dz:.1e})")


def gate_tweaks(T):
    db_ = (T.beta - T.beta_saved).abs().max()
    ds = (T.se - T.se_saved).abs().max()
    if not (db_ < 1e-9 and ds < 1e-9):
        stop(f"tweak refit without drops: max |dbeta| {db_:.1e}, |dse| {ds:.1e}")
    print(f"  gate: {len(T)} tweak fits reproduce did_h3 (max |dbeta| {db_:.1e}, |dse| {ds:.1e})")


def time_test():
    con = db.connect()
    drop = carryover_sets()["main second"][1]
    t0 = time.time()
    g = refit_placebo(con, "second", drop, limit=3, colors=["silent"], check=True)
    gate_placebo(g)
    t1 = time.time()
    r = refit_placebo(con, "second", drop, limit=3, colors=["silent"])
    t2 = time.time()
    T = refit_tweaks(con, drop, tweaks=list(pd.read_parquet(FITS).query(
        "stable_build == 'v0.107.1' and color == 'silent'").index), check=True)
    gate_tweaks(T)
    t3 = time.time()
    P = pd.read_parquet(PLACEBO)
    n2 = int(((P.patch == "second") & ~P.pseudo_card.isin(drop)).sum())
    per = r.fit_s.mean()
    print(f"  gate placebo {t1 - t0:.0f} s; 3 dropped refits {t2 - t1:.0f} s "
          f"(mean fit {per:.1f} s, z {r.z.round(2).tolist()} vs saved "
          f"{r.z_saved.round(2).tolist()}); tweak gate {t3 - t2:.0f} s")
    print(f"  part 2: {n2} MP2 fits x {per:.1f} s + 5 loads ~ {(n2 * per) / 60 + 2:.0f} min; "
          f"part 3: 17 fits + 5 loads ~ {(17 * T.fit_s.mean()) / 60 + 2:.0f} min")


# ------------------------------------------------------------------------------- part 2

def part2():
    t0 = time.time()
    con = db.connect()
    pairs = load_pairs()
    sets = carryover_sets()
    rows, prow = [], []
    for pt in ("second", "first"):
        s = sets[f"main {pt}"][1]
        if not s:
            print(f"  {pt}: carryover set empty, part 2 skipped")
            continue
        R = refit_placebo(con, pt, s)
        if (R.error != "").any():
            print(R[R.error != ""][["card_patch_id", "pseudo_card", "error"]].to_string())
        rp = did.placebo_pairs(R)                    # refit pairs, z averaged as saved
        rp["beta_pp"], rp["se_pp"] = 100 * rp.beta, 100 * rp.se
        sp = pairs[(pairs.patch == pt) & ~pairs.pseudo_card.isin(s)]
        m = sp.merge(rp[["color", "fit_on", "pseudo_card", "z", "beta_pp", "se_pp",
                         "n_control_cards"]], on=["color", "fit_on", "pseudo_card"],
                     suffixes=("_saved", ""), how="outer", indicator=True)
        if (m._merge != "both").any():
            stop(f"{pt}: refit pairs don't match saved pairs ({m._merge.value_counts().to_dict()})")
        nc = (R.groupby(["color", "fit_on", "pseudo_card"]).n_control_cards_saved.mean()
              .rename("n_control_cards_saved"))
        m = m.join(nc, on=["color", "fit_on", "pseudo_card"])
        m["delta_z"] = m.z - m.z_saved
        prow.append(m[["patch", "color", "fit_on", "pseudo_card", "rarity", "z_saved", "z",
                       "delta_z", "beta_pp_saved", "beta_pp", "se_pp_saved", "se_pp",
                       "n_control_cards_saved", "n_control_cards"]])
        for scope, color, g in [("patch", "all", m)] + [
                ("character", c, m[m.color == c]) for c in sorted(m.color.unique())]:
            for fit, x in (("saved", g.assign(z=g.z_saved, beta_pp=g.beta_pp_saved,
                                              se_pp=g.se_pp_saved)), ("refit", g)):
                rows.append(dict(patch=pt, scope=scope, color=color, fit=fit,
                                 n_carryover_cards=len(s), **stats(x),
                                 median_abs_delta_z=g.delta_z.abs().median(),
                                 corr_z=g.z.corr(g.z_saved)))
    S = save("z_part2", pd.DataFrame(rows))
    save("z_part2_pairs", pd.concat(prow, ignore_index=True))
    show(S[S.scope == "patch"].rename(columns={"fit": "subset"}))
    p1 = pd.read_csv(f"{OUT}/z_part1.csv")
    w = p1[(p1.carryover_set == "main second") & (p1.scope == "patch")
           & (p1.subset == "without carryover")].iloc[0]
    r = S[(S.patch == "second") & (S.scope == "patch") & (S.fit == "refit")].iloc[0]
    ok = r.median_abs_delta_z < 0.5 and w.robust_sd_lo <= r.robust_sd_z <= w.robust_sd_hi
    print(f"  rule, part 2: median |dz| {r.median_abs_delta_z:.3f}, corr {r.corr_z:.3f}, "
          f"factor {r.robust_sd_z:.3f} vs part 1 [{w.robust_sd_lo:.2f}, {w.robust_sd_hi:.2f}] -> "
          + ("carryover cards as controls don't matter much" if ok else
             "outside the rule: report the size, no reading"))
    print(f"  part 2: {time.time() - t0:.0f} s")
    return S


# ------------------------------------------------------------------------------- part 3

def part3():
    t0 = time.time()
    con = db.connect()
    drop = carryover_sets()["main second"][1]
    p2 = pd.read_csv(f"{OUT}/z_part2.csv")
    f2 = float(p2[(p2.patch == "second") & (p2.scope == "patch")
                  & (p2.fit == "refit")].robust_sd_z.iloc[0])
    T = refit_tweaks(con, drop)
    if len(T) != 17:
        stop(f"{len(T)} MP2 tweaks, expected 17")
    T = T.drop(columns="fit_s")
    for c in ("beta", "se", "beta_saved", "se_saved"):
        T[f"{c}_pp"] = 100 * T.pop(c)
    T["shift_saved_se"] = (T.beta_pp - T.beta_saved_pp) / T.se_saved_pp
    T["factor_part2"] = f2
    for lab, f in (("267", FACTORS["second"]), ("part2", f2)):
        T[f"clear_saved_{lab}"] = T.beta_saved_pp.abs() > CAL_Z * T.se_saved_pp * f
        T[f"clear_refit_{lab}"] = T.beta_pp.abs() > CAL_Z * T.se_pp * f
        T[f"changed_{lab}"] = T[f"clear_saved_{lab}"] != T[f"clear_refit_{lab}"]
    if int(T.clear_saved_267.sum()) != SAVED_CLEAR_MP2:
        stop(f"saved clear count {int(T.clear_saved_267.sum())}, expected {SAVED_CLEAR_MP2}")
    save("z_part3", T)
    with pd.option_context("display.width", 250, "display.max_columns", 30):
        print(T.round(3).to_string(index=False))
    for lab in ("267", "part2"):
        print(f"  factor {lab}: clear saved {int(T[f'clear_saved_{lab}'].sum())}, refit "
              f"{int(T[f'clear_refit_{lab}'].sum())} of 17; verdicts changed "
              f"{int(T[f'changed_{lab}'].sum())}: {T.card_id[T[f'changed_{lab}']].tolist()}")
    print(f"  part 3: {time.time() - t0:.0f} s")
    return T


def privacy():
    for f in sorted(glob.glob(f"{OUT}/z_*.csv")):
        d = pd.read_csv(f)          # numeric columns as numbers (their digits aren't hashes)
        check_output(os.path.basename(f)[:-4], d)
        bad = [c for c in d.columns if any(k in c.lower() for k in ("run", "token", "hash",
                                                                     "uploader"))]
        if bad:
            stop(f"{f}: columns {bad}")
        print(f"  ok {f} ({len(d)} rows, {d.shape[1]} columns)")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--sets", action="store_true")
    ap.add_argument("--part", type=int, choices=(1, 2, 3))
    ap.add_argument("--time", action="store_true")
    ap.add_argument("--privacy", action="store_true")
    a = ap.parse_args()
    if a.sets:
        part_sets()
    if a.part == 1:
        part1()
    if a.time:
        time_test()
    if a.part == 2:
        part2()
    if a.part == 3:
        part3()
    if a.privacy:
        privacy()
