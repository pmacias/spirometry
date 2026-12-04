"""Section AB (EXPLORATORY): which shape does each placebo pair need? Nested GLS fits of the
weekly gaps (line L, step S, line + step LS, line + step + slope change LSS), compared by the
drop in chi^2 scaled by the weekly-shock factor phi.

Proposed by Phil on 2026-12-04 after reading section AA. Changes no factor, number, guide or
headline. Rules (written before running) are in TRIAGE.md section AB.

    python triage/scripts/ab_nested.py --part 1      # four GLS fits per pair, LS vs AA check,
                                                     # phi per patch (no test drop is printed)
    python triage/scripts/ab_nested.py --benchmark   # known-answer check (part 4), run before
                                                     # any real test result is read
    python triage/scripts/ab_nested.py --part 3      # tests, summaries, classes (parts 3 and 5)
    python triage/scripts/ab_nested.py --privacy     # check every ab_*.csv

Inputs: the committed triage/out_final/aa_weekly.csv, aa_cov.csv, aa_pairs.csv, aa_fits.csv
only (no event study, no database). Outputs: triage/out_final/ab_*.csv (TRIAGE_OUT
overrides), card-level and aggregate rows only.
"""
import argparse
import os
import sys
import time

import numpy as np
import pandas as pd
from scipy import stats

from spirometry.export import check_output

OUT = os.environ.get("TRIAGE_OUT", "triage/out_final")
KEY = ["patch", "color", "window", "fit_on", "pseudo_card"]
FIT_LO, FIT_HI, REF_WEEK = -6, 3, -1
MODELS = {"L": ["a", "s"], "S": ["a", "d"], "LS": ["a", "s", "d"], "LSS": ["a", "s", "d", "c"]}
TESTS = {"T_step": ("L", "LS", "d"), "T_trend": ("S", "LS", "s"), "T_fade": ("LS", "LSS", "c")}
CUT, CUT_HI = stats.chi2.ppf(0.95, 1), stats.chi2.ppf(0.999, 1)   # 3.84, 10.83
QS = [0.10, 0.25, 0.50, 0.75, 0.90, 0.99]
N_BOOT, BOOT_SEED = 2000, 20261204
N_SIM, SIM_SEED = 1000, 20261205
FADE_RATIO = -1 / 3                      # c = -d / 3: back to 0 by week 3 (TRIAGE AB)
SCENARIOS = ["pure line", "pure step", "step and fade", "noise only"]
NULL = {"T_step": ["pure line", "noise only"],
        "T_trend": ["pure step", "step and fade", "noise only"],
        "T_fade": ["pure line", "pure step", "noise only"]}
POWER = {"T_step": "pure step", "T_trend": "pure line", "T_fade": "step and fade"}
PASS_SHARE, PASS_MEAN = (0.03, 0.08), (0.80, 1.25)
LOW_POWER = 0.30
PATCH_LABEL = {"first": "MP1", "second": "MP2", "fake": "fake"}


def save(name, df):
    check_output(name, df)
    df.to_csv(f"{OUT}/{name}.csv", index=False)
    print(f"  saved {OUT}/{name}.csv ({len(df)} rows)")
    return df


def read(name):
    return pd.read_csv(f"{OUT}/{name}.csv", keep_default_na=False, na_values=[""])


# ----------------------------------------------------------------------------- inputs

def design(w, model):
    cols = {"a": np.ones_like(w), "s": w, "d": (w >= 0).astype(float),
            "c": w * (w >= 0)}
    return np.column_stack([cols[t] for t in MODELS[model]])


def cov_matrix(cv, weeks):
    pos = {w: i for i, w in enumerate(weeks)}
    V = np.full((len(weeks), len(weeks)), np.nan)
    for wi, wj, v in zip(cv.week_i, cv.week_j, cv.cov_pp2):
        if wi in pos and wj in pos:
            V[pos[wi], pos[wj]] = V[pos[wj], pos[wi]] = v
    return V


def load_pairs():
    """Per pair: weeks, coefficients and covariance on weeks -6..3 (week -1 out), and the
    pair's info from aa_pairs / aa_fits (weeks -6..3 spec)."""
    W, C, I = read("aa_weekly"), read("aa_cov"), read("aa_pairs")
    A = read("aa_fits")
    A = A[A.spec == "weeks -6..3"].set_index(KEY)
    W["is_ref"] = W.is_ref.astype(str).str.lower() == "true"
    cg = {k: g for k, g in C.groupby(KEY, sort=False)}
    ii = I.set_index(KEY)
    pairs = []
    for k, cells in W.groupby(KEY, sort=False):
        c = cells[~cells.is_ref & cells.week.between(FIT_LO, FIT_HI)
                  & np.isfinite(cells.coef_pp) & np.isfinite(cells.se_pp)].sort_values("week")
        w = c.week.to_numpy(float)
        V = cov_matrix(cg[k], list(c.week))
        if not np.isfinite(V).all():
            raise SystemExit(f"covariance incomplete for {k}")
        info, aa = ii.loc[k], A.loc[k]
        pairs.append(dict(key=k, w=w, y=c.coef_pp.to_numpy(float), V=V,
                          delta=float(info.delta_weeks), z=float(info.z),
                          beta=float(info.beta_pp), se_beta=float(info.se_pp),
                          aa_s=float(aa.s), aa_d=float(aa.d), aa_chi2=float(aa.chi2)))
    return pairs, I


def projector(X, Vi):
    """M with chi^2 = y' M y for the GLS fit of y on X with covariance V."""
    A = np.linalg.inv(X.T @ Vi @ X)
    return Vi - Vi @ X @ A @ X.T @ Vi, A


def gls(X, y, Vi):
    A = np.linalg.inv(X.T @ Vi @ X)
    b = A @ X.T @ Vi @ y
    r = y - X @ b
    return b, A, float(r @ Vi @ r)


# ----------------------------------------------------------------------------- part 1, 2

def wmedian(x, Wt):
    """Median of the sample expanded by integer frequency weights, for each row of Wt (equals
    np.median for unit weights)."""
    o = np.argsort(x)
    xs, cum = x[o], np.cumsum(Wt[:, o], 1)
    N = cum[:, -1]
    i1 = np.argmax(cum > np.floor((N - 1) / 2)[:, None], 1)
    i2 = np.argmax(cum > np.floor(N / 2)[:, None], 1)
    return (xs[i1] + xs[i2]) / 2


def cluster_weights(cards, n_boot, rng):
    ids, uniq = pd.factorize(pd.Series(list(cards)))
    k = len(uniq)
    counts = rng.multinomial(k, np.full(k, 1 / k), size=n_boot)
    return counts[:, ids].astype(float)


def part1():
    t0 = time.time()
    pairs, _ = load_pairs()
    rows = []
    for p in pairs:
        w, y, V = p["w"], p["y"], p["V"]
        Vi = np.linalg.inv(V)
        r = dict(zip(KEY, p["key"]), beta_pp=p["beta"], se_pp=p["se_beta"], z=p["z"],
                 delta_weeks=p["delta"], n_weeks_before=int((w < 0).sum()),
                 n_weeks_after=int((w >= 0).sum()),
                 n_weeks_after_beyond0=int((w > 0).sum()),
                 weeks_used=" ".join(str(int(x)) for x in w))
        for m, terms in MODELS.items():
            b, A, chi2 = gls(design(w, m), y, Vi)
            for t, bi, vi in zip(terms, b, np.diag(A)):
                r[f"{m}_{t}"], r[f"{m}_se_{t}"] = bi, np.sqrt(vi)
            r[f"{m}_chi2"], r[f"{m}_dof"] = chi2, len(w) - len(terms)
        r["LSS_slope_after"] = r["LSS_s"] + r["LSS_c"]
        r["r_lss"] = r["LSS_chi2"] / stats.chi2.median(r["LSS_dof"])
        r["aa_s"], r["aa_d"], r["aa_chi2"] = p["aa_s"], p["aa_d"], p["aa_chi2"]
        rows.append(r)
    F = pd.DataFrame(rows)
    # phi per patch; SEs scaled by sqrt(phi) beside the raw GLS SEs
    phi = F.groupby("patch").r_lss.median()
    F["phi_patch"] = F.patch.map(phi)
    for m, terms in MODELS.items():
        for t in terms:
            F[f"{m}_se_{t}_scaled"] = F[f"{m}_se_{t}"] * np.sqrt(F.phi_patch)
    # check: LS by GLS against AA's LS (1/se^2 weights); chi^2 is AA's GLS chi^2, so equal
    F["ls_minus_aa_d"] = F.LS_d - F.aa_d
    F["ls_minus_aa_s"] = F.LS_s - F.aa_s
    print("LS by GLS vs AA (1/se^2 weights): median |diff| and |diff| 90th pct, by patch")
    for patch, g in F.groupby("patch", sort=False):
        print(f"  {patch}: d {g.ls_minus_aa_d.abs().median():.3f} "
              f"(p90 {g.ls_minus_aa_d.abs().quantile(.9):.3f}, max {g.ls_minus_aa_d.abs().max():.3f}) "
              f"pp; s {g.ls_minus_aa_s.abs().median():.4f} "
              f"(p90 {g.ls_minus_aa_s.abs().quantile(.9):.4f}) pp/wk; "
              f"max |chi2 - AA chi2| {(g.LS_chi2 - g.aa_chi2).abs().max():.2e}")
    # phi with an interval (pseudo-card resamples) and mean chi^2/df as a check
    P = []
    for patch, g in F.groupby("patch", sort=False):
        Wb = cluster_weights(g.pseudo_card, N_BOOT, np.random.default_rng(BOOT_SEED))
        pb = wmedian(g.r_lss.to_numpy(float), Wb)
        lo, hi = np.percentile(pb, [2.5, 97.5])
        dof = int(g.LSS_dof.iloc[0])
        P.append(dict(patch=patch, n_pairs=len(g), lss_dof=dof,
                      chi2_median_lss=stats.chi2.median(dof), phi=phi[patch], phi_lo=lo,
                      phi_hi=hi, mean_chi2_df_lss=(g.LSS_chi2 / g.LSS_dof).mean(),
                      median_chi2_df_lss=(g.LSS_chi2 / g.LSS_dof).median(),
                      mean_chi2_df_ls=(g.LS_chi2 / g.LS_dof).mean()))
    P = pd.DataFrame(P)
    print(P.round(3).to_string(index=False))
    order = KEY + [c for c in F.columns if c not in KEY]
    save("ab_fits", F[order])
    save("ab_phi", P)
    print(f"  part 1: {time.time() - t0:.1f} s")


# ----------------------------------------------------------------------------- part 4

def benchmark():
    """Known-answer check: each real pair's weeks and covariance x phi; coefficients simulated
    at AA's placebo scale; phi re-estimated inside each dataset."""
    t0 = time.time()
    pairs, I = load_pairs()
    P = read("ab_phi").set_index("patch")
    ev_b = I.groupby("patch").apply(lambda g: g.beta_pp.var(ddof=1) - (g.se_pp ** 2).mean())
    rng = np.random.default_rng(SIM_SEED)
    rows = []
    for patch in ["first", "second", "fake"]:
        pp = [p for p in pairs if p["key"][0] == patch]
        phi_true, sd_b = float(P.loc[patch, "phi"]), float(np.sqrt(ev_b[patch]))
        prep = []
        for p in pp:
            w, V = p["w"], p["V"]
            Vi = np.linalg.inv(V)
            M = {m: projector(design(w, m), Vi)[0] for m in MODELS}
            prep.append((w, M, np.linalg.cholesky(V), p["delta"],
                         stats.chi2.median(len(w) - 4)))
        for scen in SCENARIOS:
            chi = {m: np.empty((len(pp), N_SIM)) for m in MODELS}
            r = np.empty((len(pp), N_SIM))
            for i, (w, M, L, dl, med) in enumerate(prep):
                s = rng.normal(0, sd_b / abs(dl), N_SIM) if scen == "pure line" else np.zeros(N_SIM)
                d = (rng.normal(0, sd_b, N_SIM) if scen in ("pure step", "step and fade")
                     else np.zeros(N_SIM))
                c = FADE_RATIO * d if scen == "step and fade" else np.zeros(N_SIM)
                post = (w >= 0).astype(float)
                mu = np.outer(w, s) + np.outer(post, d) + np.outer(w * post, c)
                y = mu + np.sqrt(phi_true) * (L @ rng.standard_normal((len(w), N_SIM)))
                for m in MODELS:
                    chi[m][i] = np.einsum("ij,ij->j", y, M[m] @ y)
                r[i] = chi["LSS"][i] / med
            phi_sim = np.median(r, 0)
            for test, (m0, m1, _) in TESTS.items():
                drop = (chi[m0] - chi[m1]) / phi_sim
                sh, sh_hi, mean = (drop > CUT).mean(0), (drop > CUT_HI).mean(0), drop.mean(0)
                null = scen in NULL[test]
                ok = (null and PASS_SHARE[0] <= sh.mean() <= PASS_SHARE[1]
                      and PASS_MEAN[0] <= mean.mean() <= PASS_MEAN[1])
                rows.append(dict(
                    patch=patch, scenario=scen, test=test, n_pairs=len(pp), n_sims=N_SIM,
                    term_truly_zero=null, power_case=(POWER[test] == scen),
                    placebo_excvar_beta=ev_b[patch], phi_true=phi_true,
                    phi_sim_mean=phi_sim.mean(), phi_sim_lo=np.percentile(phi_sim, 2.5),
                    phi_sim_hi=np.percentile(phi_sim, 97.5),
                    share_384=sh.mean(), share_384_lo=np.percentile(sh, 2.5),
                    share_384_hi=np.percentile(sh, 97.5), share_1083=sh_hi.mean(),
                    mean_scaled_drop=mean.mean(), mean_scaled_drop_lo=np.percentile(mean, 2.5),
                    mean_scaled_drop_hi=np.percentile(mean, 97.5),
                    null_case_passes=ok if null else np.nan))
            print(f"  {patch} {scen}: phi_sim {phi_sim.mean():.3f} (true {phi_true:.3f}); "
                  + "; ".join(f"{r_['test']} {r_['share_384']:.3f}/{r_['mean_scaled_drop']:.2f}"
                              for r_ in rows[-3:]), flush=True)
    B = pd.DataFrame(rows)
    ps = B[B.term_truly_zero].groupby(["patch", "test"]).null_case_passes.all()
    pw = B[B.power_case].set_index(["patch", "test"]).share_384
    B["test_passes"] = [bool(ps[(p, t)]) for p, t in zip(B.patch, B.test)]
    B["power"] = [float(pw[(p, t)]) for p, t in zip(B.patch, B.test)]
    print(B[B.term_truly_zero | B.power_case][["patch", "test", "scenario", "share_384",
                                                "mean_scaled_drop", "null_case_passes",
                                                "test_passes", "power"]]
          .round(3).to_string(index=False))
    save("ab_benchmark", B)
    print(f"  benchmark: {time.time() - t0:.1f} s")


# ----------------------------------------------------------------------------- part 3

def reading(share, lo, hi):
    if lo <= 0.05 <= hi:
        return "no evidence the term is needed beyond chance"
    if lo > 0.05 and share < 0.25:
        return "some cards need it"
    if share >= 0.25 and lo > 0.15:
        return "the term is common"
    return "unresolved"


def summarize(D, phi_b, phi, Wb, scaled=True):
    """Statistics of drops D (raw) for one set of pairs; phi_b per resample (or scalar)."""
    x = D / phi if scaled else D
    xb = D[None, :] / np.asarray(phi_b)[:, None] if scaled else np.broadcast_to(D, Wb.shape)
    n = Wb.sum(1)
    out = dict(mean=x.mean(), share_384=(x > CUT).mean(), share_1083=(x > CUT_HI).mean())
    bs = dict(mean=(Wb * xb).sum(1) / n, share_384=(Wb * (xb > CUT)).sum(1) / n,
              share_1083=(Wb * (xb > CUT_HI)).sum(1) / n)
    r = {}
    for k, v in out.items():
        r[k] = v
        r[f"{k}_lo"], r[f"{k}_hi"] = np.percentile(bs[k], [2.5, 97.5])
    for q in QS:
        r[f"q{int(q * 100)}"] = np.quantile(x, q)
    return r


def part3():
    F = read("ab_fits")
    P = read("ab_phi").set_index("patch")
    B = read("ab_benchmark")
    bt = B.drop_duplicates(["patch", "test"]).set_index(["patch", "test"])
    for test, (m0, m1, _) in TESTS.items():
        F[f"{test}_raw"] = F[f"{m0}_chi2"] - F[f"{m1}_chi2"]
        F[f"{test}_scaled"] = F[f"{test}_raw"] / F.phi_patch
    F["all_offers"] = F.fit_on == "all offers"
    F["z_ge_4"] = F.z.abs() >= 4
    st, tr = F.T_step_scaled > CUT, F.T_trend_scaled > CUT
    F["class"] = np.select([st & tr, st & ~tr, ~st & tr], ["both", "step only", "trend only"],
                           "neither")
    keep = KEY + ["beta_pp", "z", "all_offers", "z_ge_4", "phi_patch"] + \
        [f"{t}_{s}" for t in TESTS for s in ("raw", "scaled")] + ["class"]
    save("ab_tests", F[keep])

    rows = []
    for patch, gp in F.groupby("patch", sort=False):
        phi = float(P.loc[patch, "phi"])
        Wall = cluster_weights(gp.pseudo_card, N_BOOT, np.random.default_rng(BOOT_SEED))
        phib_all = wmedian(gp.r_lss.to_numpy(float), Wall)
        for sub, mask in (("all pairs", np.ones(len(gp), bool)),
                          ("all-offers pairs", gp.all_offers.to_numpy()),
                          ("|z| >= 4", gp.z_ge_4.to_numpy())):
            g = gp[mask]
            if sub == "all pairs":
                Wb, phib = Wall, phib_all
            else:
                Wb = cluster_weights(g.pseudo_card, N_BOOT, np.random.default_rng(BOOT_SEED))
                phib = np.full(N_BOOT, phi)
            for test in TESTS:
                if patch == "fake" and test == "T_fade" and \
                        (g.n_weeks_after_beyond0 < 2).mean() > 0.5:
                    rows.append(dict(patch=patch, subset=sub, test=test, n_pairs=len(g),
                                     reading="skipped: fewer than 2 after-weeks beyond week 0"))
                    continue
                D = g[f"{test}_raw"].to_numpy(float)
                base = dict(patch=patch, subset=sub, test=test, n_pairs=len(g),
                            n_cards=g.pseudo_card.nunique(), phi=phi,
                            phi_lo=float(P.loc[patch, "phi_lo"]),
                            phi_hi=float(P.loc[patch, "phi_hi"]),
                            phi_in_interval="re-estimated per resample" if sub == "all pairs"
                            else "fixed at the patch's all-pairs phi")
                rs = summarize(D, phib, phi, Wb, scaled=True)
                rr = summarize(D, None, phi, Wb, scaled=False)
                r = dict(base, **rs, **{f"raw_{k}": v for k, v in rr.items()})
                passes, power = bool(bt.loc[(patch, test), "test_passes"]), \
                    float(bt.loc[(patch, test), "power"])
                r.update(benchmark_passes=passes, power=power)
                with np.errstate(divide="ignore", invalid="ignore"):
                    r["implied_x"] = (r["share_384"] - 0.05) / (power - 0.05)
                    r["implied_x_lo"] = (r["share_384_lo"] - 0.05) / (power - 0.05)
                    r["implied_x_hi"] = (r["share_384_hi"] - 0.05) / (power - 0.05)
                if patch == "fake":
                    r["reading"] = "descriptive only (fake patch, no rule)"
                elif sub != "all pairs":
                    r["reading"] = "descriptive (subset; the rule reads all pairs)"
                elif not passes:
                    r["reading"] = "no reading (known-answer check failed); descriptive"
                else:
                    rd = reading(r["share_384"], r["share_384_lo"], r["share_384_hi"])
                    if rd.startswith("no evidence") and power < LOW_POWER:
                        rd = "no evidence, low power"
                    r["reading"] = rd
                rows.append(r)
    S = pd.DataFrame(rows)
    ref = {f"chi2_1_q{int(q * 100)}": stats.chi2.ppf(q, 1) for q in QS}
    for k, v in ref.items():
        S[k] = v
    pd.set_option("display.width", 250)
    print(S[["patch", "subset", "test", "n_pairs", "mean", "share_384", "share_384_lo",
             "share_384_hi", "share_1083", "power", "implied_x", "reading"]]
          .round(3).to_string(index=False))
    save("ab_summary", S)

    # descriptive cross-table: step/trend class, T_fade within each class
    C = []
    for patch, gp in F.groupby("patch", sort=False):
        for sub, g in (("all pairs", gp), ("|z| >= 4", gp[gp.z_ge_4])):
            for cl in ["neither", "step only", "trend only", "both"]:
                h = g[g["class"] == cl]
                C.append(dict(patch=patch, subset=sub, step_trend_class=cl, n_pairs=len(h),
                              share_of_subset=len(h) / len(g) if len(g) else np.nan,
                              n_fade_pass=int((h.T_fade_scaled > CUT).sum()),
                              share_fade_pass=(h.T_fade_scaled > CUT).mean() if len(h)
                              else np.nan))
    C = pd.DataFrame(C)
    print(C.round(3).to_string(index=False))
    save("ab_classes", C)


def privacy():
    import glob
    for f in sorted(glob.glob(f"{OUT}/ab_*.csv")):
        name = os.path.basename(f)[:-4]
        check_output(name, pd.read_csv(f))
        print(f"  {name}: ok")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--part", type=int, choices=[1, 3])
    ap.add_argument("--benchmark", action="store_true")
    ap.add_argument("--privacy", action="store_true")
    a = ap.parse_args()
    if a.part == 1:
        part1()
    if a.benchmark:
        benchmark()
    if a.part == 3:
        part3()
    if a.privacy:
        privacy()
    if not (a.part or a.benchmark or a.privacy):
        ap.print_help()
        sys.exit(1)
