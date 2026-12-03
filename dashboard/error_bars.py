"""Tables for notebooks/07_error_bars.ipynb (TRIAGE.md section Y): how the error bars were
built, from the plain SE to the two calibrations.

Reads only committed tables: results/pick_rate_did.csv, triage/out_final/{s_placebo_z,
q_tau, g3_token_fits, g4_token_placebo}.csv, the section Z tables (z_*.csv) and
export.PLACEBO_FACTORS_H3. Every number is from one of them or simple arithmetic on it (a
ratio, a count, a median, a robust sd). Loading, the seal, privacy, naming, the calibrated SEs
and the robust sd are diag_data's, so the notebook and the dashboard can't disagree.

The token-subset tables (g3, g4) carry columns the privacy rule refuses (se_tok, n_tokens,
token_fe). They are read here keeping only the columns the notebook uses, renamed (se_tok ->
se_id: the SE clustered by uploader ID), and then pass the same privacy and seal checks.
"""
import pathlib

import numpy as np
import pandas as pd

import data
import diag_data as dd

TRIAGE = dd.TRIAGE
G3, G4 = TRIAGE / "g3_token_fits.csv", TRIAGE / "g4_token_placebo.csv"
Z_TABLES = ["z_carryover_set", "z_part1", "z_part2", "z_part2_pairs", "z_part3"]

# TRIAGE.md section G4, computed on the triage tables (triage/out/, 1,873 pages), as printed
G4_PRINTED = pd.DataFrame([
    dict(subset="all", n=45, sd_z_run=2.13, sd_z_id=1.58, robust_sd_z_run=2.10,
         robust_sd_z_id=1.64, share_gt2_run=0.33, share_gt2_id=0.22, median_se_ratio=1.32),
    dict(subset="MP1", n=20, sd_z_run=2.48, sd_z_id=1.82, robust_sd_z_run=2.65,
         robust_sd_z_id=2.01, share_gt2_run=0.40, share_gt2_id=0.25, median_se_ratio=1.28),
    dict(subset="MP2", n=25, sd_z_run=1.84, sd_z_id=1.39, robust_sd_z_run=1.82,
         robust_sd_z_id=1.17, share_gt2_run=0.28, share_gt2_id=0.20, median_se_ratio=1.35)])
G3_PRINTED = dict(all=1.32, MP1=1.43, MP2=1.20)        # real tweaks, se_tok / se_run


def checked(df, what):
    """diag_data's checks on a frame the notebook shows: privacy, then the seal."""
    dd.check_privacy(df, what)
    dd.assert_open_frame(df, what)
    return df


# ------------------------------------------------------------------------------ loading

def pick_rate_did():
    """results/pick_rate_did.csv (diag_data.load), with the dashboard's card labels."""
    p = dd.load("pick_rate_did")
    return checked(p.assign(label=data.card_labels(p), patch_name=p.patch.map(dd.patch_name)),
                   "pick_rate_did")


def placebo_pairs():
    """s_placebo_z.csv (463 placebo pairs), with MP names and card labels."""
    s = dd.load("s_placebo_z")
    return checked(s.assign(patch_name=s.patch.map(dd.patch_name),
                            card=s.pseudo_card.map(data.card_name)), "s_placebo_z")


def q_tau():
    return checked(dd.load("q_tau"), "q_tau")


def _read_renamed(path, keep, rows=None):
    """A table with identifier-like columns: only `keep` (old -> new name), then the checks.
    rows: a boolean function of the raw frame, applied before the columns are dropped."""
    raw = pd.read_csv(path, keep_default_na=False, na_values=[""])
    if rows is not None:
        raw = raw[rows(raw)]
    out = raw[list(keep)].rename(columns=keep).reset_index(drop=True)
    out = out[~dd.sealed_rows(out)].reset_index(drop=True)
    return checked(out, pathlib.Path(path).stem)


def g4_placebo():
    """G4's placebo fits on the token subset, weeks 0-3: beta and both SEs in pp, z under
    run clustering (z_run) and uploader-ID clustering (z_id), and se_id / se_run."""
    d = _read_renamed(G4, {"window": "character_window", "patch": "patch",
                           "pseudo_card": "pseudo_card", "beta": "beta", "se_run": "se_run",
                           "se_tok": "se_id", "n_treated_before": "n_treated_before",
                           "n_treated_after": "n_treated_after"},
                      rows=lambda r: r.error.fillna("") == "")
    d[["beta", "se_run", "se_id"]] *= 100
    return d.assign(patch_name=d.patch.map(dd.patch_name), z_run=d.beta / d.se_run,
                    z_id=d.beta / d.se_id, se_ratio=d.se_id / d.se_run)


def g3_real():
    """G3's real tweaks on the token subset (no uploader fixed effects), weeks 0-3: beta and
    both SEs in pp and se_id / se_run."""
    d = _read_renamed(G3, {"card_patch_id": "card_patch_id", "card_id": "card_id",
                           "patch": "patch", "beta": "beta", "se_run": "se_run",
                           "se_tok": "se_id"},
                      rows=lambda r: (~r.token_fe.astype(bool)) & (r.error.fillna("") == ""))
    d[["beta", "se_run", "se_id"]] *= 100
    return d.assign(patch_name=d.patch.map(dd.patch_name), label=data.card_labels(d),
                    se_ratio=d.se_id / d.se_run)


def z_table(name):
    """A section Z table (diag_data's reader: privacy and seal), or None when missing."""
    path = TRIAGE / f"{name}.csv"
    if not path.exists():
        return None
    return dd._read(str(path), path.stat().st_mtime)[0]


def z_available():
    return all((TRIAGE / f"{n}.csv").exists() for n in Z_TABLES)


# ------------------------------------------------------------------------ arithmetic

def design_effects(prd):
    """Per tweak, all-weeks fit: clustered SE (se), robust SE (se_hc), design effect
    se / se_hc and its square (the variance ratio, n / n_eff), in pp."""
    p = prd[prd.se.notna() & prd.se_hc.notna()]
    out = pd.DataFrame({"label": p.label, "patch": p.patch_name,
                        "n_treated_offers": p.n_treated_offers,
                        "se_pp": 100 * p.se, "se_hc_pp": 100 * p.se_hc})
    out["design_effect"] = out.se_pp / out.se_hc_pp
    out["variance_ratio"] = out.design_effect ** 2
    return out.reset_index(drop=True)


def design_effect_summary(de):
    return (de.groupby("patch").design_effect
              .agg(tweaks="size", median="median", min="min", max="max").reset_index())


def g4_summary(g4):
    """Per patch and all: n, sd and robust sd of z under each clustering, share |z| > 2,
    median se_id / se_run (as triage/scripts/g3_analysis.py computes them)."""
    rows = []
    for lab, g in [("all", g4)] + [(p, g4[g4.patch_name == p]) for p in ("MP1", "MP2")]:
        rows.append(dict(subset=lab, n=len(g), sd_z_run=g.z_run.std(), sd_z_id=g.z_id.std(),
                         robust_sd_z_run=dd.robust_sd(g.z_run),
                         robust_sd_z_id=dd.robust_sd(g.z_id),
                         share_gt2_run=(g.z_run.abs() > 2).mean(),
                         share_gt2_id=(g.z_id.abs() > 2).mean(),
                         median_se_ratio=g.se_ratio.median()))
    return pd.DataFrame(rows)


def g3_summary(g3):
    rows = [dict(subset=lab, tweaks=len(g), median_se_ratio=g.se_ratio.median(),
                 min=g.se_ratio.min(), max=g.se_ratio.max())
            for lab, g in [("all", g3)] + [(p, g3[g3.patch_name == p]) for p in ("MP1", "MP2")]]
    return pd.DataFrame(rows)


def g4_comparison(g4, g3):
    """Recomputed (triage/out_final) beside TRIAGE G4 as printed (triage/out), one row per
    statistic and subset."""
    now = g4_summary(g4).set_index("subset")
    then = G4_PRINTED.set_index("subset")
    rows = []
    for sub in then.index:
        for col in then.columns:
            rows.append(dict(subset=sub, statistic=col, triage_out_printed=then.loc[sub, col],
                             out_final_recomputed=round(float(now.loc[sub, col]), 2)))
    r = g3_summary(g3).set_index("subset")
    for sub, v in G3_PRINTED.items():
        rows.append(dict(subset=sub, statistic="real tweaks: median se_id / se_run",
                         triage_out_printed=v,
                         out_final_recomputed=round(float(r.loc[sub, "median_se_ratio"]), 2)))
    out = pd.DataFrame(rows)
    out["same_to_printed_digit"] = np.isclose(out.triage_out_printed,
                                              out.out_final_recomputed)
    return out


def placebo_z_three_ways(s):
    """Placebo z per pair: raw clustered (z), ÷ factor (z_mult), additive (z_add_all)."""
    return s[["patch", "patch_name", "color", "card", "rarity", "fit_on", "n_treated_offers",
              "bin_offers", "beta_pp", "se_pp", "z", "z_mult", "z_add_all"]]


def z_summary(s):
    """Per patch: pairs, robust sd and plain sd of each z, |z| ≥ 4 counts."""
    rows = []
    for p, g in s.groupby("patch_name"):
        for col, what in (("z", "raw clustered"), ("z_mult", "calibrated multiplicative"),
                          ("z_add_all", "calibrated additive")):
            rows.append(dict(patch=p, z=what, pairs=len(g), robust_sd=dd.robust_sd(g[col]),
                             sd=g[col].std(), share_gt2=(g[col].abs() > 2).mean(),
                             n_abs_ge4=int((g[col].abs() >= 4).sum())))
    return pd.DataFrame(rows)


def share_by_bin(s):
    """Share of placebo pairs with |z| > 2 per patch and offers bin (bin_offers, 1 = fewest
    offers), raw and under each calibration."""
    g = s.assign(raw=s.z.abs() > 2, multiplicative=s.z_mult.abs() > 2,
                 additive=s.z_add_all.abs() > 2)
    out = (g.groupby(["patch_name", "bin_offers"])
            .agg(pairs=("z", "size"), median_offers=("n_treated_offers", "median"),
                 raw=("raw", "mean"), multiplicative=("multiplicative", "mean"),
                 additive=("additive", "mean")).reset_index())
    return out.rename(columns={"patch_name": "patch"})


def running_median(x, y, k=31):
    """Running median of y over x sorted, window of k points (centred; ends shorter)."""
    o = np.argsort(np.asarray(x))
    xs, ys = np.asarray(x)[o], pd.Series(np.asarray(y)[o])
    return xs, ys.rolling(k, center=True, min_periods=max(3, k // 3)).median().to_numpy()


def verdict_flips(prd):
    """Weeks 0-3 tweaks whose clear / not-clear verdict differs between the multiplicative
    and additive calibrations (diag_data.weeks03), with offers (all-weeks n_treated_offers:
    the only offer count in pick_rate_did.csv). Rarity is not in the tables this notebook
    reads, so it is not shown."""
    m = dd.weeks03(prd, "calibrated multiplicative")
    a = dd.weeks03(prd, "calibrated additive")
    f = m.clear != a.clear
    return pd.DataFrame({"tweak": m.label[f], "patch": m.patch_name[f],
                         "n_treated_offers (all weeks)": m.n_treated_offers[f],
                         "beta_pp": m.beta_pp[f], "se_mult_pp": m.se_pp[f],
                         "z_mult": m.z[f], "clear_mult": m.clear[f],
                         "se_add_pp": a.se_pp[f], "z_add": a.z[f],
                         "clear_add": a.clear[f]}).reset_index(drop=True)


def bands(se, patch, tau):
    """± 2 × calibrated SE for each rule, for drawing: (additive half-width, mult half-width)."""
    return 2 * np.sqrt(se ** 2 + tau ** 2), 2 * dd.FACTORS[patch] * se


# ------------------------------------------------------------------------------ gate

def gate():
    """The numbers section Y's prompt fixes, compared as printed. A list of dicts (check,
    source, expected, got, ok). Only these are hard failures."""
    out = []

    def add(check, source, expected, got):
        out.append(dict(check=check, source=source, expected=expected, got=got,
                        ok=expected == got))

    de = design_effect_summary(design_effects(pick_rate_did())).set_index("patch")
    for p, exp in (("MP1", "median 1.035 (26 tweaks), range 0.999-1.132"),
                   ("MP2", "median 1.029 (17 tweaks), range 0.993-1.196")):
        r = de.loc[p]
        add(f"design effect se / se_hc, {p}", "pick_rate_did.csv, all-weeks fit", exp,
            f"median {r['median']:.3f} ({int(r.tweaks)} tweaks), range "
            f"{r['min']:.3f}-{r['max']:.3f}")
    add("calibration factors MP1 / MP2", "export.PLACEBO_FACTORS_H3", "4.10 / 2.67",
        f"{dd.FACTORS['first']:.2f} / {dd.FACTORS['second']:.2f}")
    q = q_tau()
    q = q[(q.subset == "all pairs") & (q.scale == "pp")].set_index("fit")
    add("tau MP1 / MP2 (pp) [95%]", "q_tau.csv, all pairs, pp",
        "3.35 [2.95, 3.72] / 2.44 [2.15, 2.71]",
        " / ".join(f"{q.tau[p]:.2f} [{q.tau_lo[p]:.2f}, {q.tau_hi[p]:.2f}]"
                   for p in ("first", "second")))
    s = placebo_pairs()
    f, t = s[s.patch == "first"], s[s.patch == "second"]
    add("placebo pairs MP1 / MP2", "s_placebo_z.csv", "217 / 246", f"{len(f)} / {len(t)}")
    for col, what, exp in (("z", "raw", "70 / 43"), ("z_mult", "calibrated multiplicative",
                                                     "0 / 0"),
                           ("z_add_all", "calibrated additive", "0 / 0")):
        add(f"|z| >= 4, {what}, MP1 / MP2", "s_placebo_z.csv", exp,
            f"{int((f[col].abs() >= 4).sum())} / {int((t[col].abs() >= 4).sum())}")
    return out
