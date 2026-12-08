"""Section AC (EXPLORATORY, post hoc): same-archetype cards in a tweak's control group.

Proposed by Phil on 2026-12-04 after weekly plots of Regent "create" placebo cards. When a
tweaked card's unchanged archetype-mates are in its control group and move with it, the DiD
subtracts part of the real effect. Do tweak estimates move when same-archetype cards are
dropped from their controls? Changes no factor, number, guide, dashboard or headline. Rules,
written before running, are in TRIAGE.md section AC.

    python triage/scripts/ac_archetype_controls.py --mates    # ac_mates.csv (no estimates)
    python triage/scripts/ac_archetype_controls.py --time     # gates + a few refits, runtime
    python triage/scripts/ac_archetype_controls.py --part 1   # parts 1 and 1b (tweaks)
    python triage/scripts/ac_archetype_controls.py --part 2   # placebos without their mates
    python triage/scripts/ac_archetype_controls.py --part 3   # descriptive, from parts 1-2
    AC_CACHE=<file> ... --part 2 caches the refit rows; --part 2 --finish rebuilds the tables
    python triage/scripts/ac_archetype_controls.py --privacy  # check every ac_*.csv

Archetypes: triage/out_final/p_archetypes.csv, each window's own `archetypes` column (space
separated; section P's keyword rules on card text). A card's "mates" in a fit = the cards of
that fit's control group (same character and window, unchanged, with offers after the fit's
filters: did._subset) that share at least one archetype with the treated (or pseudo) card.

Dropping a card from the controls = dropping its rows from the window's frame before
did.fit_did / did.placebo_fit, as z_carryover.py does (control_cards(df=...) keeps only cards
seen in the frame). src/ is not edited. Model, horizon (weeks 0-3), same-color controls and
options are did_h3's / placebo_h3's (= results/pick_rate_did.csv and the saved placebo fits).

Run from the repository root. Reads runs.duckdb read-only, data/analysis/{placebo_h3,did_h3}
.parquet, results/pick_rate_did.csv, triage/out_final/{p_archetypes,p_posthoc_archetypes,
s_placebo_z}.csv and reference/*.csv (not reference/raw/: colors from db.use_derived_colors()).
Writes triage/out_final/ac_*.csv (TRIAGE_OUT overrides): card-level and aggregate rows only.
"""
import argparse
import glob
import os
import sys
import time
import zlib

import numpy as np
import pandas as pd

sys.path.insert(0, "triage/scripts")
import db  # noqa: E402
import q_nudge as q  # noqa: E402  (robust_sd, cluster_boot, pct)
from spirometry import did  # noqa: E402
from spirometry.export import check_output  # noqa: E402

OUT = os.environ.get("TRIAGE_OUT", "triage/out_final")
AN = "data/analysis"
PLACEBO, FITS = f"{AN}/placebo_h3.parquet", f"{AN}/did_h3.parquet"
H = 3                                           # weeks 0-3, as placebo_h3 and did_h3
FACTORS = {"first": 4.10, "second": 2.67}       # export.PLACEBO_FACTORS_H3
PATCH = {"v0.103.2": "first", "v0.107.1": "second"}
CAL_Z = 2
MAX_SHARE, MIN_LEFT = 0.5, 5                    # eligibility: mates <= 50%, >= 5 controls left
R_DRAWS = int(os.environ.get("AC_R", 30))       # part 1b random drops per tweak
N_BOOT, SEED = 2000, 20261204
MEAN_Z_P3 = 2                                   # part 3: P's archetypes with |mean z| >= 2

db.use_derived_colors()


def save(name, df):
    check_output(name, df)
    df.to_csv(f"{OUT}/{name}.csv", index=False)
    print(f"  saved {OUT}/{name}.csv ({len(df)} rows)")
    return df


def stop(msg):
    raise SystemExit(f"GATE FAILED: {msg}")


# ------------------------------------------------------------------------------ labels

def archetypes():
    """{(window, card_id): set of archetypes} from p_archetypes.csv's `archetypes` column."""
    p = pd.read_csv(f"{OUT}/p_archetypes.csv", keep_default_na=False)
    return {(r.window, r.card_id): set(r.archetypes.split()) for r in p.itertuples()}


def tweaks():
    """did_h3 (the saved fits) joined with pick_rate_did's direction. Gated: the two agree."""
    D = pd.read_parquet(FITS)
    D = D[D.error == ""].copy()
    D["patch"] = D.stable_build.map(PATCH)
    pr = pd.read_csv("results/pick_rate_did.csv", keep_default_na=False).set_index(
        "card_patch_id")
    if len(D) != 43 or set(D.index) != set(pr.index):
        stop(f"did_h3 has {len(D)} tweaks; pick_rate_did {len(pr)}")
    D = D.join(pr[["beta", "beta_h", "se_h", "change", "dose_x", "toward_change",
                   "clearly_nonzero_h_cal"]].add_suffix("_prd"), how="left")
    if not ((D.beta - D.beta_h_prd).abs().max() < 1e-6 and (D.se - D.se_h_prd).abs().max() < 1e-6):
        stop("did_h3 beta/se differ from pick_rate_did's weeks 0-3 columns")
    # toward-the-change sign, as pick_rate_did's toward_change: sign(dose_x) = sign(direction
    # x log_ratio), defined only where toward_change is not blank (export.toward_change leaves
    # it blank for mixed-direction and upgrade-only tweaks: no single direction)
    ok = D.toward_change_prd != ""
    D["sign"] = np.where(ok, np.sign(pd.to_numeric(D.dose_x_prd, errors="coerce")), 0)
    D["sign"] = D.sign.fillna(0).astype(int)
    tw = np.where(D.sign * pd.to_numeric(D.beta_prd) > 0, "yes", "no")   # all-weeks beta
    if not (tw[ok] == D.toward_change_prd[ok]).all() or (D.sign[ok] == 0).any():
        stop("sign(dose_x) x beta does not reproduce pick_rate_did's toward_change")
    if not (D.sign[ok] == D.change_prd[ok].map({"buff": 1, "nerf": -1})).all():
        stop("sign(dose_x) disagrees with pick_rate_did's change column")
    f = D.patch.map(FACTORS)
    clear = np.where(D.beta.abs() > CAL_Z * D.se * f, "yes", "no")
    if not (clear == D.clearly_nonzero_h_cal_prd).all():
        stop("saved calibrated clear does not reproduce pick_rate_did's clearly_nonzero_h_cal")
    return D


def frames(con, keys):
    """Yield ((color, before, after), frame), loading each window once."""
    for k in keys:
        t = time.time()
        df = did.load_block_data(con, *k)
        print(f"  load {k[0]} {k[2]}: {len(df):,} offers, {time.time() - t:.0f} s", flush=True)
        yield k, df
        del df


def fit_kw(upgrade_only):
    return dict(max_week_after=H, **({"upgraded": True} if upgrade_only == "yes" else {}))


def controls_of(df, cpid, kw, pseudo=None):
    """The fit's control group: cards in did._subset's data other than the treated card
    (n_control_cards counts these, before the singleton drop)."""
    d, treated = did._subset(df, cpid, pseudo=pseudo, **kw)
    return sorted(set(d.card_id.astype(str).unique()) - {treated})


def mates_of(arch, window, card, ctrl):
    a = arch.get((window, card), set())
    return a, sorted(c for c in ctrl if arch.get((window, c), set()) & a)


def eligibility(n_arch, n_mates, n_ctrl, sign=None):
    """(refit?, eligible for primary?, reason). Fixed before running (TRIAGE AC)."""
    if n_arch == 0:
        return False, False, "no archetype"
    if n_mates == 0:
        return False, False, "no mate in controls"
    over = n_mates / n_ctrl > MAX_SHARE
    few = n_ctrl - n_mates < MIN_LEFT
    reasons = (["mixed or undefined direction"] if sign == 0 else []) + (
        [f"mates > {MAX_SHARE:.0%} of controls"] if over else []) + (
        [f"< {MIN_LEFT} controls left"] if few else [])
    return True, not reasons, "; ".join(reasons) or "eligible"


# ------------------------------------------------------------------------------ mates table

def mates_table(con=None, D=None, arch=None):
    con = con or db.connect()
    D = tweaks() if D is None else D
    arch = arch or archetypes()
    names = pd.read_csv(f"{OUT}/p_archetypes.csv", keep_default_na=False)
    names = dict(zip(names.card_id, names.name))
    rows, ctrls = [], {}
    keys = list(dict.fromkeys(zip(D.color, D.before_builds, D.after_builds)))
    for k, df in frames(con, keys):
        g = D[(D.color == k[0]) & (D.after_builds == k[2])]
        for cpid, r in g.iterrows():
            ctrl = controls_of(df, cpid, fit_kw(r.upgrade_only))
            a, m = mates_of(arch, r.patch, r.card_id, ctrl)
            refit, elig, why = eligibility(len(a), len(m), len(ctrl), r.sign)
            rows.append(dict(
                card_patch_id=cpid, card_id=r.card_id, name=names.get(r.card_id, ""),
                color=r.color, patch=r.patch, fit_on=r.fit_on, archetypes=" ".join(sorted(a)),
                change=r.change_prd, mixed_direction=r.mixed_direction, toward_sign=r.sign,
                n_controls_saved=len(ctrl), n_control_cards_did_h3=int(r.n_control_cards),
                n_mates=len(m),
                share_dropped=len(m) / len(ctrl), n_controls_left=len(ctrl) - len(m),
                n_controls_no_archetype=sum(not arch.get((r.patch, c)) for c in ctrl),
                refit=refit, eligible="yes" if elig else "no", reason=why,
                mates_by_archetype=" | ".join(
                    f"{x}: {sum(x in arch.get((r.patch, c), set()) for c in ctrl)}"
                    for x in sorted(a)),
                mates=" ".join(names.get(c, c) for c in m)))
            ctrls[cpid] = ctrl
    M = pd.DataFrame(rows).sort_values(["patch", "color", "card_id"])
    save("ac_mates", M)
    summarize_mates(M)
    # placebo fits to refit in part 2 (count only, for the runtime estimate): an all-offers
    # placebo fit's controls are its tweak's controls minus the pseudo card
    P = placebo_rows()
    P = P[P.fit_on == "all offers"]
    n = {"no archetype": 0, "no mate in controls": 0, "refit": 0, "fails 50% / 5-left": 0}
    for r in P.itertuples():
        ctrl = [c for c in ctrls[r.card_patch_id] if c != r.pseudo_card]
        a, m = mates_of(arch, r.patch, r.pseudo_card, ctrl)
        refit, elig, why = eligibility(len(a), len(m), len(ctrl))
        n["refit" if elig else why if not refit else "fails 50% / 5-left"] += 1
    print(f"  all-offers placebo fits ({len(P)}): {n}")
    return M


def summarize_mates(M):
    print(f"  {len(M)} tweaks; refit (archetype and mate): {int(M.refit.sum())}; eligible: "
          f"{int((M.eligible == 'yes').sum())}")
    for pt, g in M.groupby("patch"):
        print(f"  {pt}: {len(g)} tweaks, refit {int(g.refit.sum())}, eligible "
              f"{int((g.eligible == 'yes').sum())}")
    for cond in ("no archetype", "no mate in controls", "mixed or undefined direction",
                 "of controls", "controls left"):
        hit = M[M.reason.str.contains(cond, regex=False)]
        print(f"  fails '{cond}': {len(hit)} {hit.card_patch_id.tolist()}")
    with pd.option_context("display.width", 250, "display.max_colwidth", 60):
        print(M[["card_patch_id", "archetypes", "toward_sign", "n_controls_saved", "n_mates",
                 "share_dropped", "n_controls_left", "eligible", "reason",
                 "mates_by_archetype"]].round(2).to_string(index=False))


# ------------------------------------------------------------------------------ refits

def refit_tweak(df, cpid, upgrade_only, drop):
    """fit_did with `drop` out of the frame; returns (beta, se, n_control_cards, seconds)."""
    t = time.time()
    res = did.fit_did(df[~df.card_id.isin(drop)] if drop else df, cpid, **fit_kw(upgrade_only))
    return res["beta"], res["se"], res["n_control_cards"], time.time() - t


def random_drops(cpid, nonmates, k, R=None):
    """R draws of k cards from the sorted non-mates, seeded by (SEED, card_patch_id)."""
    R = R_DRAWS if R is None else R
    rng = np.random.default_rng([SEED, zlib.crc32(cpid.encode())])
    pool = sorted(nonmates)
    return [sorted(rng.choice(pool, k, replace=False)) for _ in range(R)]


def boot_mean(x, strata=None, n=N_BOOT, seed=SEED):
    """Mean and 95% percentile interval, resampling tweaks within each stratum (patch), so
    every pooled draw keeps each patch's count (Phil, 2026-12-04)."""
    x = np.asarray(x, float)
    st = np.zeros(len(x), int) if strata is None else pd.factorize(np.asarray(strata))[0]
    ok = np.isfinite(x)
    x, st = x[ok], st[ok]
    if len(x) < 2:
        return np.nan, np.nan, np.nan
    rng = np.random.default_rng(seed)
    b = np.zeros(n)
    for g in np.unique(st):
        xg = x[st == g]
        b += xg[rng.integers(0, len(xg), (n, len(xg)))].sum(1)
    lo, hi = q.pct(b / len(x))
    return float(x.mean()), float(lo), float(hi)


# ------------------------------------------------------------------------------ part 1, 1b

def part1(time_only=False):
    t0 = time.time()
    con = db.connect()
    D, arch = tweaks(), archetypes()
    M = pd.read_csv(f"{OUT}/ac_mates.csv", keep_default_na=False).set_index("card_patch_id")
    todo = M[M.refit.astype(str) == "True"]
    rows, draws, timing = [], [], []
    keys = list(dict.fromkeys(zip(D.color, D.before_builds, D.after_builds)))
    if time_only:
        keys = [k for k in keys if k[0] == "regent" and k[2] == "v0.103.2"]
    for k, df in frames(con, keys):
        g = D[(D.color == k[0]) & (D.after_builds == k[2])]
        for cpid, r in g.iterrows():
            # gate: nothing dropped reproduces the saved fit (every tweak, refit or not)
            b0, s0, n0, ts = refit_tweak(df, cpid, r.upgrade_only, set())
            # tolerance: Necrobinder and Ironclad MP1 reproduce beta to ~1e-9 and se to a
            # relative 8.4e-7 (did_h3's stale control count; see TRIAGE AC)
            if not (abs(b0 - r.beta) < 1e-8 and abs(s0 - r.se) / r.se < 1e-5):
                stop(f"{cpid}: no-drop refit {b0:.6g}/{s0:.6g} vs saved {r.beta:.6g}/{r.se:.6g}")
            timing.append(ts)
            if cpid not in todo.index:
                continue
            ctrl = controls_of(df, cpid, fit_kw(r.upgrade_only))
            a, m = mates_of(arch, r.patch, r.card_id, ctrl)
            if " ".join(names_of(m)) != todo.loc[cpid, "mates"]:
                stop(f"{cpid}: mates differ from ac_mates.csv")
            sub = df[df.card_id.isin(set(ctrl) | {r.card_id})]    # same fit, smaller frame
            b, s, n, ts = refit_tweak(sub, cpid, r.upgrade_only, set(m))
            timing.append(ts)
            if n != len(ctrl) - len(m):
                stop(f"{cpid}: {n} controls after dropping {len(m)} of {len(ctrl)}")
            rows.append(dict(card_patch_id=cpid, beta_saved=r.beta, se_saved=r.se, beta=b, se=s,
                             n_controls=n, gate_dbeta=b0 - r.beta, gate_dse=s0 - r.se))
            nonm = sorted(set(ctrl) - set(m))
            if len(nonm) < len(m):
                continue
            R = 3 if time_only else R_DRAWS
            for i, drop in enumerate(random_drops(cpid, nonm, len(m), R)):
                bd, sd, nd, ts = refit_tweak(sub, cpid, r.upgrade_only, set(drop))
                timing.append(ts)
                draws.append(dict(card_patch_id=cpid, draw=i, k=len(m), beta=bd, se=sd,
                                  n_controls=nd))
            if time_only:
                break
        print(f"  {k[0]} {k[2]}: {len(timing)} fits so far, mean {np.mean(timing):.2f} s",
              flush=True)
    if time_only:
        return np.array(timing), time.time() - t0
    finish_part1(D, M, pd.DataFrame(rows), pd.DataFrame(draws))
    print(f"  part 1: {time.time() - t0:.0f} s, {len(timing)} fits")


def names_of(cards):
    p = pd.read_csv(f"{OUT}/p_archetypes.csv", keep_default_na=False)
    n = dict(zip(p.card_id, p.name))
    return [n.get(c, c) for c in cards]


def finish_part1(D, M, T, Rd):
    print(f"  gate: {len(D)} tweaks refit with nothing dropped reproduce did_h3 (the {len(T)} "
          f"refit: max |dbeta| {T.gate_dbeta.abs().max():.1e}, max |dse| "
          f"{T.gate_dse.abs().max():.1e})")
    T = T.join(M[["card_id", "name", "color", "patch", "fit_on", "archetypes", "toward_sign",
                  "n_controls_saved", "n_mates", "share_dropped", "eligible", "reason"]],
               on="card_patch_id")
    f = T.patch.map(FACTORS)
    T["factor"] = f
    for c in ("beta", "se", "beta_saved", "se_saved"):
        T[f"{c}_pp"] = 100 * T.pop(c)
    T["shift_pp"] = T.beta_pp - T.beta_saved_pp
    T["shift_toward_pp"] = T.toward_sign * T.shift_pp
    T.loc[T.toward_sign == 0, "shift_toward_pp"] = np.nan
    T["shift_saved_se"] = T.shift_pp / T.se_saved_pp
    T["shift_cal_se"] = T.shift_pp / (T.se_saved_pp * f)
    T["shift_toward_cal_se"] = T.shift_toward_pp / (T.se_saved_pp * f)
    T["z_cal_saved"] = T.beta_saved_pp / (T.se_saved_pp * f)
    T["z_cal_refit"] = T.beta_pp / (T.se_pp * f)
    T["clear_saved"] = np.where(T.z_cal_saved.abs() > CAL_Z, "yes", "no")
    T["clear_refit"] = np.where(T.z_cal_refit.abs() > CAL_Z, "yes", "no")
    # part 1b, per draw and per tweak
    Rd = Rd.merge(T[["card_patch_id", "beta_saved_pp", "se_saved_pp", "toward_sign", "factor",
                     "patch", "eligible"]], on="card_patch_id")
    Rd["beta_pp"], Rd["se_pp"] = 100 * Rd.pop("beta"), 100 * Rd.pop("se")
    Rd["shift_pp"] = Rd.beta_pp - Rd.beta_saved_pp
    Rd["shift_toward_cal_se"] = (Rd.toward_sign * Rd.shift_pp / (Rd.se_saved_pp * Rd.factor)
                                 ).where(Rd.toward_sign != 0)
    Rd["shift_cal_se"] = Rd.shift_pp / (Rd.se_saved_pp * Rd.factor)
    g = Rd.groupby("card_patch_id")
    S = pd.DataFrame(dict(n_draws=g.size(), random_mean=g.shift_toward_cal_se.mean(),
                          random_sd=g.shift_toward_cal_se.std(ddof=1),
                          random_mean_unsigned=g.shift_cal_se.mean(),
                          random_sd_unsigned=g.shift_cal_se.std(ddof=1)))
    T = T.join(S, on="card_patch_id")
    T["benchmark"] = np.where(T.n_draws.notna(), "yes", "no benchmark (fewer non-mates than k)")
    T["mates_vs_random_z"] = (T.shift_toward_cal_se - T.random_mean) / T.random_sd
    T["share_random_ge_mates"] = [
        (Rd.shift_toward_cal_se[Rd.card_patch_id == c] >= v).mean() if np.isfinite(v) else np.nan
        for c, v in zip(T.card_patch_id, T.shift_toward_cal_se)]
    T.loc[T.benchmark != "yes", "share_random_ge_mates"] = np.nan
    cols = ["card_patch_id", "card_id", "name", "color", "patch", "fit_on", "archetypes",
            "toward_sign", "eligible", "reason", "n_controls_saved", "n_mates", "share_dropped",
            "n_controls", "beta_saved_pp", "se_saved_pp", "beta_pp", "se_pp", "shift_pp",
            "shift_toward_pp", "shift_saved_se", "shift_cal_se", "shift_toward_cal_se",
            "factor", "z_cal_saved", "z_cal_refit", "clear_saved", "clear_refit", "benchmark",
            "n_draws", "random_mean", "random_sd", "random_mean_unsigned",
            "random_sd_unsigned", "mates_vs_random_z", "share_random_ge_mates", "gate_dbeta",
            "gate_dse"]
    T = save("ac_tweaks", T[cols].sort_values(["patch", "color", "card_id"]))
    save("ac_random_drop", Rd[["card_patch_id", "patch", "eligible", "draw", "k", "n_controls",
                               "beta_pp", "se_pp", "shift_pp", "shift_cal_se",
                               "shift_toward_cal_se"]])
    summary(T)


def summary(T):
    """Primary (mates) and part 1b pooled means, pooled and per patch, eligible tweaks."""
    E = T[T.eligible == "yes"]
    rows = []
    for scope, g in (("both", E), ("first", E[E.patch == "first"]),
                     ("second", E[E.patch == "second"])):
        gb = g[g.benchmark == "yes"]
        for stat, x in (("mates shift_toward (primary)", g.shift_toward_cal_se),
                        ("random-drop mean shift_toward", gb.random_mean),
                        ("mates minus random mean", gb.shift_toward_cal_se - gb.random_mean),
                        ("mates shift, unsigned", g.shift_cal_se),
                        ("mates |shift|", g.shift_cal_se.abs()),
                        ("random-drop sd of draws, unsigned", gb.random_sd_unsigned)):
            m, lo, hi = boot_mean(x, T.patch.loc[x.index])      # stratified by patch
            rows.append(dict(scope=scope, statistic=stat, n_tweaks=int(np.isfinite(x).sum()),
                             mean=m, lo=lo, hi=hi))
    S = save("ac_random_drop_summary", pd.DataFrame(rows))
    with pd.option_context("display.width", 200):
        print(S.round(3).to_string(index=False))
    for scope in ("both", "first", "second"):
        s = S[S.scope == scope].set_index("statistic")
        rnd = s.loc["random-drop mean shift_toward"]
        use = "mates shift_toward (primary)"
        if rnd.lo > 0 or rnd.hi < 0:
            print(f"  {scope}: random-drop mean's interval excludes 0: dropping cards by itself "
                  "moves estimates; the rule is read on mates minus random mean")
            use = "mates minus random mean"
        p = s.loc[use]
        print(f"  rule, {scope} ({use}): {p['mean']:.3f} [{p.lo:.3f}, {p.hi:.3f}] -> "
              + rule(p["mean"], p.lo, p.hi))


def rule(m, lo, hi):
    if lo > 0:
        return ("same-archetype controls pull estimates toward zero by a noticeable amount"
                if m >= 0.25 else "detectable but small")
    if hi < 0:
        return "the opposite (substitution-like) direction"
    return "no evidence that same-archetype controls bias the estimates"


# ------------------------------------------------------------------------------ part 2

def placebo_rows(time_only=False):
    P = pd.read_parquet(PLACEBO)
    P = P[P.error == ""].copy()
    if len(P) != 860:
        stop(f"placebo_h3 has {len(P)} fits, expected 860")
    return P


def part2(time_only=False):
    t0 = time.time()
    con = db.connect()
    arch = archetypes()
    P = placebo_rows()
    ts = did._csv("reference/tweak_sizes.csv").set_index("card_patch_id")
    P["before_builds"] = P.card_patch_id.map(ts.before_builds)
    P["after_builds"] = P.card_patch_id.map(ts.after_builds)
    A = P                                   # all offers and upgraded offers (Phil's edit)
    out, timing, n_gate = [], [], 0
    keys = list(dict.fromkeys(zip(A.color, A.before_builds, A.after_builds)))
    if time_only:
        keys = [k for k in keys if k[0] == "regent" and k[2] == "v0.103.2"]
    for k, df in frames(con, keys):
        g = A[(A.color == k[0]) & (A.after_builds == k[2])]
        if time_only:
            g = g.head(4)
        for i, r in enumerate(g.itertuples()):
            kw = fit_kw("yes" if r.fit_on == "upgraded offers" else "no")
            ctrl = controls_of(df, r.card_patch_id, kw, pseudo=r.pseudo_card)
            a, m = mates_of(arch, r.patch, r.pseudo_card, ctrl)
            has, ok, why = eligibility(len(a), len(m), len(ctrl))
            refit = has and ok                     # failing 50% / 5-left: keep the saved fit
            row = dict(idx=r.Index, archetypes=" ".join(sorted(a)), n_controls_saved=len(ctrl),
                       n_mates=len(m), share_dropped=len(m) / len(ctrl), reason=why,
                       refit=refit, beta_new=r.beta, se_new=r.se, z_new=r.z,
                       n_controls=len(ctrl))
            sub = df[df.card_id.isin(set(ctrl) | {r.pseudo_card})]
            if i < 2:                              # gate: 2 fits per window, nothing dropped
                t = time.time()
                res = did.placebo_fit(sub, r.card_patch_id, r.pseudo_card, **kw)
                timing.append(time.time() - t)
                dz = abs(res["beta"] / res["se"] - r.z)
                if not dz < 1e-5 * max(1, abs(r.z)):         # as the tweak gate
                    stop(f"{r.card_patch_id}/{r.pseudo_card}: no-drop refit |dz| {dz:.1e}")
                n_gate += 1
            if refit:
                t = time.time()
                res = did.placebo_fit(sub[~sub.card_id.isin(m)], r.card_patch_id,
                                      r.pseudo_card, **kw)
                timing.append(time.time() - t)
                row.update(beta_new=res["beta"], se_new=res["se"],
                           z_new=res["beta"] / res["se"], n_controls=res["n_control_cards"])
            out.append(row)
        print(f"  {k[0]} {k[2]}: {len(timing)} fits so far, mean {np.mean(timing):.2f} s",
              flush=True)
    if time_only:
        return np.array(timing), time.time() - t0
    print(f"  gate: {n_gate} placebo fits refit with nothing dropped reproduce the saved z")
    O = pd.DataFrame(out).set_index("idx")
    if os.environ.get("AC_CACHE"):            # fit-level rows (no run data), outside the repo
        O.to_pickle(os.environ["AC_CACHE"])
    finish_part2(P, O)
    print(f"  part 2: {time.time() - t0:.0f} s, {len(timing)} fits")


def finish_part2(P, O):
    # the rule, applied again: only "eligible" fits take their refit (a fit that failed
    # 50% / 5-left keeps its saved fit; guards the cache of an earlier run that refit them)
    O = O.copy()
    back = O.reason != "eligible"
    O.loc[back, "refit"] = False
    O.loc[back, "beta_new"], O.loc[back, "se_new"] = P.loc[O.index[back], "beta"], P.loc[
        O.index[back], "se"]
    O.loc[back, "z_new"] = P.loc[O.index[back], "z"]
    O.loc[back, "n_controls"] = O.loc[back, "n_controls_saved"]
    print(f"  placebo fits by reason: {O.reason.value_counts().to_dict()}")
    over = O[O.reason.str.contains("of controls|controls left")]
    if len(over):
        lab = P.loc[over.index, ["patch", "color"]].join(over.archetypes)
        print("  fits failing 50% / 5-left, by patch, color and pseudo card's archetypes: "
              f"{lab.value_counts().to_dict()}")
    s = pd.read_csv(f"{OUT}/s_placebo_z.csv", keep_default_na=False, na_values=[""])
    saved = did.placebo_pairs(P.drop(columns=["before_builds", "after_builds"]))
    chk = saved.merge(s, on=["patch", "color", "fit_on", "pseudo_card"], how="outer",
                      indicator=True)
    if (chk._merge != "both").any() or (chk.z_x - chk.z_y).abs().max() > 1e-9:
        stop("placebo_pairs(placebo_h3) does not reproduce s_placebo_z.csv")
    for pt, f in FACTORS.items():
        if round(q.robust_sd(s.z[s.patch == pt]), 2) != f:
            stop(f"{pt}: saved robust sd is not the factor {f}")
    N = P.drop(columns=["before_builds", "after_builds"]).copy()
    N.loc[O.index, "beta"], N.loc[O.index, "se"] = O.beta_new, O.se_new
    N.loc[O.index, "z"], N.loc[O.index, "n_control_cards"] = O.z_new, O.n_controls
    refit = did.placebo_pairs(N)
    key = ["color", "fit_on", "pseudo_card"]
    info = P.loc[O.index, ["color", "fit_on", "pseudo_card", "patch"]].join(O)
    pi = info.groupby(["patch"] + key).agg(
        archetypes=("archetypes", "first"), n_fits=("refit", "size"),
        n_fits_refit=("refit", "sum"), n_controls_saved=("n_controls_saved", "mean"),
        n_mates=("n_mates", "mean"), share_dropped=("share_dropped", "mean"),
        reason=("reason", lambda x: " / ".join(sorted(set(x))))).reset_index()
    if ((pi.n_fits_refit > 0) & (pi.n_fits_refit < pi.n_fits)).any():
        stop("a pair has some fits refit and some not (controls differ within a pair)")
    m = s[["patch", "color", "fit_on", "pseudo_card", "rarity", "z", "beta_pp", "se_pp"]].rename(
        columns={"beta_pp": "beta_pp_saved", "se_pp": "se_pp_saved"}).merge(
        refit[key + ["patch", "z", "beta", "se", "n_control_cards"]],
        on=["patch"] + key, suffixes=("_saved", ""), how="outer", indicator=True)
    if (m._merge != "both").any():
        stop("refit pairs do not match the saved pairs")
    m = m.drop(columns="_merge").merge(pi, on=["patch"] + key, how="left")
    m["beta_pp"], m["se_pp"] = 100 * m.pop("beta"), 100 * m.pop("se")
    m["delta_z"] = m.z - m.z_saved
    m["status"] = np.where(m.n_fits_refit > 0, "refit", "saved: " + m.reason)
    save("ac_placebo", m[["patch", "color", "fit_on", "pseudo_card", "rarity", "archetypes",
                          "status", "n_fits", "n_controls_saved", "n_mates", "share_dropped",
                          "n_control_cards", "z_saved", "z", "delta_z", "beta_pp_saved",
                          "beta_pp", "se_pp_saved", "se_pp"]].sort_values(
        ["patch", "color", "fit_on", "pseudo_card"]))
    rows = []
    for pt, g in m.groupby("patch"):
        for scope, x in (("refit pairs (primary)", g[g.status == "refit"]),
                         ("all pairs (factor definition)", g),
                         ("all-offers pairs", g[g.fit_on == "all offers"])):
            z0, z1 = x.z_saved.to_numpy(float), x.z.to_numpy(float)
            # paired: the same pseudo-card resamples for saved and refit (Phil, 2026-12-04)
            bt = q.cluster_boot(x.pseudo_card.to_numpy(),
                                lambda i: (q.robust_sd(z0[i]), q.robust_sd(z1[i])),
                                n=N_BOOT, seed=SEED)
            (l0, h0), (l1, h1) = q.pct(bt[:, 0]), q.pct(bt[:, 1])
            ld, hd = q.pct(bt[:, 1] - bt[:, 0])
            rows.append(dict(patch=pt, scope=scope, n_pairs=len(x),
                             n_cards=x.pseudo_card.nunique(),
                             robust_sd_saved=q.robust_sd(z0), saved_lo=l0, saved_hi=h0,
                             robust_sd_refit=q.robust_sd(z1), refit_lo=l1, refit_hi=h1,
                             diff=q.robust_sd(z1) - q.robust_sd(z0), diff_lo=ld, diff_hi=hd,
                             median_abs_delta_z=x.delta_z.abs().median(),
                             mean_delta_z=x.delta_z.mean(), corr_z=x.z.corr(x.z_saved)))
        for fo, gg in g.groupby("fit_on"):
            print(f"  {pt} {fo}: pair status {gg.status.value_counts().to_dict()}")
    S = save("ac_placebo_summary", pd.DataFrame(rows))
    with pd.option_context("display.width", 250, "display.max_columns", 30):
        print(S.round(3).to_string(index=False))
    for pt in FACTORS:
        r = S[(S.patch == pt) & (S.scope == "refit pairs (primary)")].iloc[0]
        if r.diff_hi < 0:
            v = ("interval below 0: flag for Phil (the saved factors may be too wide for tweaks "
                 "with mates in their controls)")
        elif r.diff_lo > 0:
            v = "interval above 0: flag for Phil (dropping mates made the controls noisier)"
        else:
            v = "interval includes 0: no reading"
        print(f"  rule, part 2, {pt}: refit - saved robust sd on refit pairs {r['diff']:+.3f} "
              f"[{r.diff_lo:+.3f}, {r.diff_hi:+.3f}] -> {v}")


# ------------------------------------------------------------------------------ part 3

def part3():
    T = pd.read_csv(f"{OUT}/ac_tweaks.csv", keep_default_na=False, na_values=[""])
    S = pd.read_csv(f"{OUT}/ac_placebo_summary.csv")
    pz = pd.read_csv(f"{OUT}/p_posthoc_archetypes.csv")
    moved = pz[pz.mean_z.abs() >= MEAN_Z_P3]
    moved = {(r.patch, r.color, r.archetype): r.mean_z for r in moved.itertuples()}
    # part 2's refit factor: the full definition (all pairs of the patch, refit)
    f2 = {pt: float(S[(S.patch == pt) & S.scope.str.startswith("all pairs")]
                    .robust_sd_refit.iloc[0]) for pt in FACTORS}
    rows = []
    for r in T.itertuples():
        hits = [f"{a} ({moved[(r.patch, r.color, a)]:+.2f})" for a in str(r.archetypes).split()
                if (r.patch, r.color, a) in moved]
        regent_create = r.patch == "first" and r.color == "regent" and "create" in str(
            r.archetypes).split()
        f = f2[r.patch]
        rows.append(dict(
            card_patch_id=r.card_patch_id, name=r.name, patch=r.patch, color=r.color,
            archetypes=r.archetypes, eligible=r.eligible, mp1_regent_create=regent_create,
            moved_archetypes=" ".join(hits),
            # Untouchable MP2: undefined direction, listed descriptively (Phil, 2026-12-04)
            in_part3=regent_create or bool(hits) or r.card_patch_id == "UNTOUCHABLE@v0.107.1/patch",
            beta_saved_pp=r.beta_saved_pp, beta_pp=r.beta_pp, se_saved_pp=r.se_saved_pp,
            se_pp=r.se_pp, shift_toward_cal_se=r.shift_toward_cal_se,
            random_mean=r.random_mean, random_sd=r.random_sd,
            mates_vs_random_z=r.mates_vs_random_z, factor_part2=f,
            clear_saved=r.clear_saved, clear_refit=r.clear_refit,
            clear_saved_part2=bool(abs(r.beta_saved_pp) > CAL_Z * r.se_saved_pp * f),
            clear_refit_part2=bool(abs(r.beta_pp) > CAL_Z * r.se_pp * f)))
    D = pd.DataFrame(rows)
    D["changed_saved_factor"] = D.clear_saved != D.clear_refit
    D["changed_part2_factor"] = D.clear_saved_part2 != D.clear_refit_part2
    save("ac_part3", D)
    with pd.option_context("display.width", 250, "display.max_columns", 30):
        print(D[D.in_part3].round(3).to_string(index=False))
    for c in ("changed_saved_factor", "changed_part2_factor"):
        print(f"  {c}: {int(D[c].sum())} of {len(D)}: {D.name[D[c]].tolist()}")
    E = T[T.eligible == "yes"]
    rc = D.card_patch_id[D.mp1_regent_create]
    big = E.loc[E.shift_toward_cal_se.abs().idxmax(), "card_patch_id"]
    for lab, x in (("primary", E), (f"without MP1 Regent create {rc.tolist()}",
                                    E[~E.card_patch_id.isin(rc)]),
                   (f"without largest |shift_toward| ({big})", E[E.card_patch_id != big])):
        m, lo, hi = boot_mean(x.shift_toward_cal_se, x.patch)
        print(f"  concentration, {lab}: n {len(x)}, mean {m:.3f} [{lo:.3f}, {hi:.3f}]")


# ------------------------------------------------------------------------------ timing

def time_test():
    t0 = time.time()
    M = pd.read_csv(f"{OUT}/ac_mates.csv", keep_default_na=False)
    t1, s1 = part1(time_only=True)
    t2, s2 = part2(time_only=True)
    per1, per2 = np.median(t1), np.median(t2)
    n_ref = int((M.refit.astype(str) == "True").sum())
    n_bench = int(((M.refit.astype(str) == "True")
                   & (M.n_controls_saved - M.n_mates >= M.n_mates)).sum())
    n1 = 43 + n_ref + n_bench * R_DRAWS
    print(f"  timing (medians): tweak fit {per1:.2f} s (mean {t1.mean():.2f}), placebo fit "
          f"{per2:.2f} s (mean {t2.mean():.2f}); test took {time.time() - t0:.0f} s")
    print(f"  part 1: 43 gates + {n_ref} mate refits + {n_bench} x {R_DRAWS} draws = {n1} fits")
    return per1, per2, n1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--mates", action="store_true")
    ap.add_argument("--time", action="store_true")
    ap.add_argument("--part", type=int, choices=(1, 2, 3))
    ap.add_argument("--privacy", action="store_true")
    ap.add_argument("--finish", action="store_true",
                    help="with --part 2: tables from the refit rows cached in AC_CACHE")
    a = ap.parse_args()
    if a.mates:
        mates_table()
    if a.time:
        time_test()
    if a.part == 1:
        part1()
    if a.part == 2 and a.finish:
        P = placebo_rows()
        ts = did._csv("reference/tweak_sizes.csv").set_index("card_patch_id")
        P["before_builds"] = P.card_patch_id.map(ts.before_builds)
        P["after_builds"] = P.card_patch_id.map(ts.after_builds)
        finish_part2(P, pd.read_pickle(os.environ["AC_CACHE"]))
    elif a.part == 2:
        part2()
    if a.part == 3:
        part3()
    if a.privacy:
        for f in sorted(glob.glob(f"{OUT}/ac_*.csv")):
            d = pd.read_csv(f)
            check_output(os.path.basename(f)[:-4], d)
            bad = [c for c in d.columns if any(k in c.lower() for k in ("run", "token", "hash",
                                                                         "uploader"))]
            if bad:
                stop(f"{f}: columns {bad}")
            print(f"  ok {f} ({len(d)} rows, {d.shape[1]} columns)")
