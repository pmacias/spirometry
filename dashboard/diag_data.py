"""Loading the committed triage tables for the diagnostic pages (TRIAGE.md section W).

Reads only tables already committed in results/ and triage/out_final/ (no run data, no
fits, no resampling). Every number a diagnostic page shows comes from one of these tables or
is simple arithmetic on one (a ratio, a count, a median, a sum), and the page says which.

Rules kept here, in one place:
- **Sealed builds.** Any row whose text names a build after `blind.SEALED_AFTER` (v0.107.1)
  is dropped on load, and `assert_open_frame` checks that nothing sealed is left.
- **Privacy.** A table with a column named like token, uploader, player, run_key, hash, seed
  or steam is refused.
- **Naming.** MP1 / MP2 for the two major updates and BP1-BP8 for the beta builds with card
  changes, mapped from the tables' own labels ("first" / "second", boundary strings) by
  `patch_name`, `build_name` and `boundary_name`.
- **Gate.** `gate()` checks that the tables reproduce, to the printed digit, the numbers the
  docs quote.

results/ tables are read from results/ itself here (the gate never uses the sample); the
pages read results/ through data.load(), which falls back to results_sample/.
"""
import pathlib
import re

import numpy as np
import pandas as pd
import streamlit as st

from spirometry import blind
from spirometry.export import PLACEBO_FACTORS_H3

ROOT = pathlib.Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"
TRIAGE = ROOT / "triage" / "out_final"
TRIAGE_MD = ROOT / "triage" / "TRIAGE.md"
SPIROMETRY_MD = ROOT / "SPIROMETRY.md"
BUILDS = ROOT / "reference" / "builds.csv"

# Table name -> file. Everything a diagnostic page reads (About lists them per page).
TABLES = {
    "pick_rate_did": RESULTS / "pick_rate_did.csv",
    "q_tau": TRIAGE / "q_tau.csv",
    "s_placebo_z": TRIAGE / "s_placebo_z.csv",
    "r_unit_tau": TRIAGE / "r_unit_tau.csv",
    "r_posthoc_boundary": TRIAGE / "r_posthoc_boundary.csv",
    "i_fake_patch": TRIAGE / "i_fake_patch.csv",
    "v_beta_estimates": TRIAGE / "v_beta_estimates.csv",
    "v_beta_placebo_boundaries": TRIAGE / "v_beta_placebo_boundaries.csv",
    "v_beta_placebo_units": TRIAGE / "v_beta_placebo_units.csv",
    "v_slope": TRIAGE / "v_slope.csv",
    "v_inventory": TRIAGE / "v_inventory.csv",
    "v_counts": TRIAGE / "v_counts.csv",
    "v_ascension": TRIAGE / "v_ascension.csv",
    "v_band_effects": TRIAGE / "v_band_effects.csv",
    "aa_weekly": TRIAGE / "aa_weekly.csv",
    "aa_fits": TRIAGE / "aa_fits.csv",
    "ab_fits": TRIAGE / "ab_fits.csv",
    "ab_tests": TRIAGE / "ab_tests.csv",
    "builds": BUILDS,
}

FACTORS = dict(PLACEBO_FACTORS_H3)                    # {"first": 4.10, "second": 2.67}
PRIVACY = re.compile(r"token|uploader|player|run_key|hash|seed|steam", re.I)
ROBUST = 1.4826                                       # robust sd = 1.4826 x MAD

# ------------------------------------------------------------------------------- naming

PATCH_NAME = {"first": "MP1", "second": "MP2"}
MAJOR = {"v0.103.2": "MP1", "v0.107.1": "MP2"}
BETA = {"v0.100.0": "BP1", "v0.101.0": "BP2", "v0.102.0": "BP3", "v0.103.0": "BP4",
        "v0.104.0": "BP5", "v0.105.0": "BP6", "v0.106.0": "BP7", "v0.107.0": "BP8"}
# (name, build(s), what, stable build before it); dates come from reference/builds.csv
NAMING = [
    ("MP1", "v0.103.2", "Major Update 1", "v0.99.1"),
    ("MP2", "v0.107.1", "Major Update 2", "v0.103.3"),
    ("BP1", "v0.100.0", "beta build with card changes", ""),
    ("BP2", "v0.101.0", "beta build with card changes", ""),
    ("BP3", "v0.102.0", "beta build with card changes", ""),
    ("BP4", "v0.103.0", "beta build with card changes", ""),
    ("BP5", "v0.104.0", "beta build with card changes", ""),
    ("BP6", "v0.105.0 (+v0.105.1)", "beta build with card changes, hotfix merged", ""),
    ("BP7", "v0.106.0 (+v0.106.1)", "beta build with card changes, hotfix merged", ""),
    ("BP8", "v0.107.0", "beta build with card changes", ""),
]
VERSION = blind.VERSION_IN_TEXT


def patch_name(patch):
    """'first' -> 'MP1', 'second' -> 'MP2' (anything else unchanged)."""
    return PATCH_NAME.get(patch, str(patch))


def build_name(text):
    """Name of a build or build group from its first version: 'v0.105.0 (+v0.105.1)' ->
    'BP6', 'v0.103.2' -> 'MP1', 'v0.103.3' -> 'v0.103.3' (no name)."""
    versions = VERSION.findall(str(text))
    if not versions:
        return str(text).strip()
    v = versions[0]
    return MAJOR.get(v) or BETA.get(v) or v


def boundary_name(text):
    """'v0.104.0 -> v0.105.0 (+v0.105.1)' -> 'BP5 → BP6'; 'v0.99.1 -> v0.100.0' ->
    'v0.99.1 → BP1'; 'v0.103.2 -> v0.103.3' -> 'MP1 → v0.103.3'."""
    sides = str(text).split("->")
    if len(sides) != 2:
        return str(text)
    return f"{build_name(sides[0])} → {build_name(sides[1])}"


def after_name(text):
    """Name of a boundary's after side."""
    sides = str(text).split("->")
    return build_name(sides[-1])


def group_key(text):
    """Version tokens of a build group, space-joined: 'v0.105.0 (+v0.105.1)' and
    'v0.105.0 v0.105.1' both -> 'v0.105.0 v0.105.1'."""
    return " ".join(VERSION.findall(str(text)))


def naming_table():
    dates = build_dates()
    return pd.DataFrame([{"name": n, "build": b, "what": w,
                          "date": dates.get(b.split()[0], ""),
                          "stable build before": before} for n, b, w, before in NAMING])


# ------------------------------------------------------------------------------ loading

class PrivacyError(ValueError):
    pass


def _text_cols(df):
    return [c for c in df.columns
            if df[c].dtype == object or pd.api.types.is_string_dtype(df[c])]


def sealed_rows(df):
    """Boolean mask: rows with a sealed build anywhere in their text columns."""
    mask = pd.Series(False, index=df.index)
    for c in _text_cols(df):
        mask |= df[c].map(lambda v: bool(blind.sealed_in_text(v)))
    return mask


def assert_open_frame(df, what):
    """Raise blind.SealedBuildError if any text cell of `df` names a sealed build."""
    for c in _text_cols(df):
        for v in df[c].dropna().unique():
            blind.assert_open(blind.sealed_in_text(v), what=f"{what}.{c}")


def check_privacy(df, what):
    bad = [c for c in df.columns if PRIVACY.search(str(c))]
    if bad:
        raise PrivacyError(f"{what} has identifier-like columns {bad}; not loaded")


TEXT_COLUMNS = ["old", "new", "upgrade_old", "upgrade_new", "reason", "beta_dose",
                "stable_dose", "stable_old", "stable_new", "beta_old", "beta_new",
                "revision_old", "revision_new"]


@st.cache_data
def _read(path, mtime):                       # mtime: reload when a table is rewritten
    df = pd.read_csv(path, keep_default_na=False, na_values=[""],
                     dtype={c: str for c in TEXT_COLUMNS})
    name = pathlib.Path(path).stem
    check_privacy(df, name)
    sealed = sealed_rows(df)
    out = df[~sealed].reset_index(drop=True)
    assert_open_frame(out, name)
    return out, int(sealed.sum())


def available(name):
    return TABLES[name].exists()


def load(name):
    """The table, sealed rows dropped, or None when the file is missing."""
    path = TABLES[name]
    if not path.exists():
        return None
    return _read(str(path), path.stat().st_mtime)[0]


def sealed_dropped(name):
    """How many rows of the table were dropped as sealed (None when missing)."""
    path = TABLES[name]
    if not path.exists():
        return None
    return _read(str(path), path.stat().st_mtime)[1]


def require(*names):
    """The missing tables among `names` (empty when all are there)."""
    return [n for n in names if not available(n)]


def build_dates():
    """build_id -> release date (reference/builds.csv; open builds only)."""
    b = load("builds")
    return {} if b is None else dict(zip(b.build_id, b.release_date.fillna("")))


# ------------------------------------------------------------------------ arithmetic

def robust_sd(x):
    """1.4826 x the median absolute deviation from the median."""
    x = np.asarray(pd.Series(x).dropna(), dtype=float)
    return float(ROBUST * np.median(np.abs(x - np.median(x)))) if len(x) else float("nan")


def _tau(scale):
    q = load("q_tau")
    q = q[(q.subset == "all pairs") & (q.scale == scale)].set_index("fit").tau
    return {"first": float(q["first"]), "second": float(q["second"])}


def tau_pp():
    """Additive tau per patch in pp (q_tau.csv, all pairs, pp)."""
    return _tau("pp")


def tau_logodds():
    """Additive tau per patch in log-odds (q_tau.csv, all pairs, log-odds)."""
    return _tau("log-odds")


INTERVALS = ["calibrated multiplicative", "calibrated additive", "raw clustered"]
INTERVAL_HELP = {
    "calibrated multiplicative": "clustered SE × the patch's calibration factor (4.10 for "
                                 "MP1, 2.67 for MP2; export.PLACEBO_FACTORS_H3)",
    "calibrated additive": "√(clustered SE² + τ²), with τ the patch's placebo spread "
                           "(3.35 pp for MP1, 2.44 pp for MP2; q_tau.csv)",
    "raw clustered": "the clustered SE as fitted, no calibration",
}


def signed(change, mixed):
    """+1 for a buff, −1 for a nerf; mixed-direction tweaks keep their raw sign (+1)."""
    s = np.where(np.asarray(change) == "nerf", -1.0, 1.0)
    return np.where(np.asarray(mixed) == "yes", 1.0, s)


def calibrated_se(se, patch, interval, scale="pp"):
    """The chosen SE from a clustered SE (same units as `se`, pp or log-odds)."""
    if interval == "calibrated multiplicative":
        return se * patch.map(FACTORS)
    if interval == "calibrated additive":
        tau = tau_pp() if scale == "pp" else tau_logodds()
        return np.sqrt(se ** 2 + patch.map(tau) ** 2)
    return se


def weeks03(prd, interval):
    """Weeks 0-3 effects per tweak in pp under the chosen interval: beta_pp, se_pp (the
    chosen SE), z, clear (|z| > 2), and the effect signed toward the change
    (toward_pp; mixed-direction tweaks keep their raw sign)."""
    p = prd[prd.beta_h.notna()].copy()
    beta, se = 100 * p.beta_h, 100 * p.se_h
    se_sel = calibrated_se(se, p.patch, interval)
    s = signed(p.change, p.mixed_direction)
    kind = np.where(p.mixed_direction == "yes", "mixed direction (raw sign)",
                    np.where(p.upgrade_only == "yes", "upgrade only", "single direction"))
    p = p.assign(beta_pp=beta, se_pp=se_sel, z=beta / se_sel, sign=s, toward_pp=s * beta,
                 kind=kind)
    p["clear"] = p.z.abs() > 2
    p["toward_lo"] = p.toward_pp - 2 * p.se_pp
    p["toward_hi"] = p.toward_pp + 2 * p.se_pp
    return p


def scorecard_table(eff):
    """Per patch: tweaks, clear, clear toward the change, median toward-change effect.
    'Toward the change' and the median use the tweaks with a single direction (the
    export's toward_change is set; mixed-direction and upgrade-only tweaks are out)."""
    rows = []
    for patch, g in eff.groupby("patch", sort=False):
        d = g[g.toward_change.notna()]
        rows.append({"patch": patch_name(patch), "tweaks": len(g),
                     "clear (|z| > 2)": int(g.clear.sum()),
                     "clear, with one direction": int(d.clear.sum()),
                     "…of them toward the change": int((d.clear & (d.toward_pp > 0)).sum()),
                     "median toward-change effect (pp)":
                         round(float(d.toward_pp.median()), 2) if len(d) else np.nan})
    return pd.DataFrame(rows)


def treated_z(prd):
    """Treated tweaks' weeks 0-3 z three ways (columns named as s_placebo_z.csv's): raw z,
    z ÷ factor (z_mult) and the additive z (z_add_all)."""
    p = prd[prd.beta_h.notna()]
    beta, se = 100 * p.beta_h, 100 * p.se_h
    return pd.DataFrame({
        "patch": p.patch.values, "label": p.label.values, "z": (beta / se).values,
        "z_mult": (beta / se / p.patch.map(FACTORS)).values,
        "z_add_all": (beta / np.sqrt(se ** 2 + p.patch.map(tau_pp()) ** 2)).values})


# ------------------------------------------------------------------- where the shake is

SHAKE_KINDS = ["within beta", "stable major update", "fake patch (no card changes)",
               "cross-branch (stable → beta)"]


def _runs_by_color(counts, design, before, after):
    """{color: (runs_before, runs_after)} from v_counts.csv for one design and pair of blocks
    (runs are counted per character; v_counts.csv repeats them per tweak)."""
    c = counts[(counts.design == design) & (counts.before.map(group_key) == group_key(before))
               & (counts.after.map(group_key) == group_key(after))]
    c = c.drop_duplicates("color")
    return {r.color: (int(r.runs_before), int(r.runs_after)) for r in c.itertuples()}


def _sum_runs(runs, colors):
    if not runs or not all(c in runs for c in colors):
        return np.nan, np.nan
    return sum(runs[c][0] for c in colors), sum(runs[c][1] for c in colors)


def shake_rows(with_units=False):
    """Placebo tau (pp, with its 95% interval) by kind of boundary, one row per boundary
    (and, with_units, one per character unit of the open within-beta boundaries in
    r_unit_tau.csv). Runs per block are sums over the row's characters (v_counts.csv, or
    r_unit_tau.csv's 21-day blocks); blank where no table gives them for every character."""
    rows = []
    counts, rut = load("v_counts"), load("r_unit_tau")
    bnd, units = load("v_beta_placebo_boundaries"), load("v_beta_placebo_units")
    if bnd is not None:
        for r in bnd[bnd.design.isin(["beta", "cross-branch"])].itertuples():
            u = units[(units.design == r.design) & (units.boundary == r.boundary)
                      & (units.fit_on == r.fit_on)] if units is not None else pd.DataFrame()
            colors = sorted(u.color) if len(u) else []
            b, a = r.boundary.split("->")
            runs = _runs_by_color(counts, r.design, b, a) if counts is not None else {}
            if rut is not None and not all(c in runs for c in colors):
                rr = rut[rut.boundary == r.boundary]
                runs = {**{x.color: (int(x.runs_old_3w), int(x.runs_new_3w))
                           for x in rr.itertuples()}, **runs}
            rb, ra = _sum_runs(runs, colors)
            extra = "" if r.fit_on == "all offers" else f", {r.fit_on}"
            rows.append(dict(
                kind="within beta" if r.design == "beta" else "cross-branch (stable → beta)",
                row=boundary_name(r.boundary) + extra, boundary=r.boundary, level="boundary",
                design="V: 21-day blocks, the window's own placebos", tau=r.tau_pp,
                lo=r.tau_lo, hi=r.tau_hi, n_units=int(r.n_units), n_pairs=int(r.n_pairs),
                units=", ".join(colors), runs_before=rb, runs_after=ra,
                source=f"v_beta_placebo_boundaries.csv (design {r.design})"))
    if with_units and rut is not None:
        for r in rut[(rut.branch == "beta") & (rut.status == "used")].itertuples():
            rows.append(dict(
                kind="within beta", row=f"{boundary_name(r.boundary)} · {r.color}",
                boundary=r.boundary, level="character unit",
                design="R part 1: 21-day blocks, one character", tau=r.tau_pp, lo=r.tau_lo,
                hi=r.tau_hi, n_units=1, n_pairs=int(r.n_pairs), units=r.color,
                runs_before=r.runs_old_3w, runs_after=r.runs_new_3w,
                source="r_unit_tau.csv (beta unit)"))
    q = load("q_tau")
    windows = {"first": ("v0.99.1", "v0.103.2"), "second": ("v0.103.3", "v0.107.1")}
    if q is not None:
        qq = q[(q.subset == "all pairs") & (q.scale == "pp") & q.fit.isin(list(windows))]
        for r in qq.itertuples():
            b, a = windows[r.fit]
            runs = _runs_by_color(counts, "stable weeks 0-3", b, a) if counts is not None \
                else {}
            rows.append(dict(
                kind="stable major update", row=f"{patch_name(r.fit)} ({b} → {a}) · Q design",
                boundary=f"{b} -> {a}", level="boundary",
                design="Q: whole before build vs after weeks 0-3 (the calibration's placebos)",
                tau=r.tau, lo=r.tau_lo, hi=r.tau_hi, n_units=np.nan, n_pairs=int(r.n_pairs),
                units="all five characters",
                runs_before=sum(x[0] for x in runs.values()) if runs else np.nan,
                runs_after=sum(x[1] for x in runs.values()) if runs else np.nan,
                source="q_tau.csv (all pairs, pp); runs summed over the characters with a "
                       "tweak in v_counts.csv"))
    rpb = load("r_posthoc_boundary")
    keep = {"v0.99.1 -> v0.103.2": "MP1", "v0.103.3 -> v0.107.1": "MP2",
            "v0.103.2 -> v0.103.3": "fake"}
    if rpb is not None:
        for r in rpb[(rpb.branch == "stable") & rpb.boundary.isin(list(keep))].itertuples():
            fake = keep[r.boundary] == "fake"
            rr = rut[(rut.boundary == r.boundary) & (rut.branch == "stable")] \
                if rut is not None else pd.DataFrame()
            label = (f"{boundary_name(r.boundary)} (fake patch) · R design" if fake else
                     f"{keep[r.boundary]} ({r.boundary.replace('->', '→')}) · R design")
            rows.append(dict(
                kind="fake patch (no card changes)" if fake else "stable major update",
                row=label, boundary=r.boundary, level="boundary",
                design="R part 1: 21-day blocks (first three weeks of each build)",
                tau=r.tau_pp, lo=r.tau_lo, hi=r.tau_hi, n_units=int(r.n_units),
                n_pairs=int(r.n_pairs), units=", ".join(sorted(rr.color)) if len(rr) else "",
                runs_before=rr.runs_old_3w.sum() if len(rr) else np.nan,
                runs_after=rr.runs_new_3w.sum() if len(rr) else np.nan,
                source="r_posthoc_boundary.csv (R part 1 design); runs from r_unit_tau.csv"))
    out = pd.DataFrame(rows)
    if len(out):
        assert_open_frame(out[["boundary", "row"]], "shake rows")
        out["kind"] = pd.Categorical(out.kind, SHAKE_KINDS)
        out = out.sort_values(["kind", "level", "tau"]).reset_index(drop=True)
        out["kind"] = out.kind.astype(str)
    return out


def fake_patch_counts():
    """Clear fake effects in i_fake_patch.csv (weeks 0-3) against what MP2's placebo spread
    predicts: the share of s_placebo_z.csv's second-patch pairs past the same cut × n."""
    f, s = load("i_fake_patch"), load("s_placebo_z")
    if f is None or s is None:
        return None
    f = f[f.horizon == "weeks 0-3"]
    z = f.beta / f.se
    s2 = s[s.patch == "second"]
    n, k = len(f), FACTORS["second"]
    return {"n": n, "raw": int((z.abs() > 2).sum()), "cal": int((z.abs() / k > 2).sum()),
            "pred_raw": float((s2.z.abs() > 2).mean() * n),
            "pred_cal": float((s2.z_mult.abs() > 2).mean() * n), "factor": k}


# ------------------------------------------------------- unchanged cards that moved (X)

OFFENDER_CUTS = {"|z| ≥ 4": 4.0, "|z| ≥ 3": 3.0, "|z| ≥ 2": 2.0}


def placebo_offenders(interval, cut):
    """s_placebo_z.csv, one row per placebo pair (an unchanged card in one character's
    window), with the SE under each interval (se_raw, se_mult = se × factor, se_add =
    √(se² + tau_all²)), the chosen SE (calibrated_se, as the other pages), its z (z_sel), the
    ± 2 SE bar (lo, hi) and whether |z_sel| ≥ cut (passes). Arithmetic only."""
    s = load("s_placebo_z").copy()
    s["se_raw"] = s.se_pp
    s["se_mult"] = s.se_pp * s.patch.map(FACTORS)
    s["se_add"] = np.sqrt(s.se_pp ** 2 + s.tau_all ** 2)
    s["se_sel"] = calibrated_se(s.se_pp, s.patch, interval)
    s["z_sel"] = s.beta_pp / s.se_sel
    s["lo"] = s.beta_pp - 2 * s.se_sel
    s["hi"] = s.beta_pp + 2 * s.se_sel
    s["passes"] = s.z_sel.abs() >= cut
    s["card"] = s.pseudo_card.map(display_name) + np.where(s.fit_on == "upgraded offers",
                                                         " (upgraded)", "")
    s["character"] = s.color.str.title()
    s["patch_name"] = s.patch.map(patch_name)
    return s


def offenders_by_character(s):
    """Pairs passing the cut per patch and character window, split by the sign of the
    effect."""
    g = s.assign(pos=s.passes & (s.beta_pp > 0), neg=s.passes & (s.beta_pp < 0))
    return (g.groupby(["patch_name", "character"], as_index=False)
             .agg(pairs=("passes", "size"), passing=("passes", "sum"),
                  positive=("pos", "sum"), negative=("neg", "sum"))
             .rename(columns={"patch_name": "patch"}))


def offenders_by_cell(s, col):
    """Pairs and pairs passing per patch and value of `col` (rarity or bin_offers), with
    the share passing (passing ÷ pairs)."""
    g = (s.groupby(["patch_name", col], as_index=False)
          .agg(pairs=("passes", "size"), passing=("passes", "sum")))
    g["share passing"] = (g.passing / g.pairs).round(2)
    if col == "rarity":
        g["order"] = g.rarity.map({"Common": 0, "Uncommon": 1, "Rare": 2})
        g = g.sort_values(["patch_name", "order"]).drop(columns="order")
    return g.rename(columns={"patch_name": "patch"}).reset_index(drop=True)


def _both_patches(s):
    """One row per (character, pseudo card, fit_on) present in both patches."""
    key = ["color", "pseudo_card", "fit_on"]
    a = s[s.patch == "first"].set_index(key)
    b = s[s.patch == "second"].set_index(key)
    j = a.join(b, how="inner", lsuffix="_1", rsuffix="_2")
    return j.reset_index()


def repeat_offenders(s):
    """Pseudo cards that pass the cut in both patches (same character and fit), with each
    patch's raw z, chosen-interval z and effect."""
    j = _both_patches(s)
    j = j[j.passes_1 & j.passes_2]
    return pd.DataFrame({
        "card": j.card_1, "character": j.character_1, "fit_on": j.fit_on,
        "rarity": j.rarity_1,
        "MP1 effect (pp)": j.beta_pp_1.round(2), "MP1 raw z": j.z_1.round(2),
        "MP1 z, this interval": j.z_sel_1.round(2),
        "MP2 effect (pp)": j.beta_pp_2.round(2), "MP2 raw z": j.z_2.round(2),
        "MP2 z, this interval": j.z_sel_2.round(2)}).reset_index(drop=True)


def cross_patch_corr(s):
    """(cards, r): the plain correlation of a pseudo card's raw z between the two patches,
    over cards with an all-offers fit in both, as TRIAGE.md section C computes it
    (c_calibrated.py: all-offers rows, matched by pseudo card)."""
    q = s[s.fit_on == "all offers"]
    both = q.pivot_table(index="pseudo_card", columns="patch", values="z").dropna()
    return len(both), float(both.corr().iloc[0, 1])


def offenders_gate():
    """s_placebo_z.csv against the counts checked by hand for section X (2026-12-02),
    compared as printed. Same format as gate()."""
    out = []

    def add(check, expected, got):
        out.append(dict(check=check, source="s_placebo_z.csv", expected=expected, got=got,
                        ok=expected == got))

    s = load("s_placebo_z")
    f, t = s[s.patch == "first"], s[s.patch == "second"]
    add("pairs", "217 MP1, 246 MP2", f"{len(f)} MP1, {len(t)} MP2")
    for col, what in [("z", "raw clustered (z)"), ("z_mult", "calibrated multiplicative "
                                                            "(z_mult)"),
                      ("z_add_all", "calibrated additive (z_add_all)")]:
        exp = {"z": "70 of 217, 43 of 246"}.get(col, "0 of 217, 0 of 246")
        add(f"|z| ≥ 4, {what}", exp,
            f"{int((f[col].abs() >= 4).sum())} of {len(f)}, "
            f"{int((t[col].abs() >= 4).sum())} of {len(t)}")

    def largest(g, col):
        r = g.loc[g[col].abs().idxmax()]
        return f"{r[col]:.2f} {r.pseudo_card} ({r.color})"

    add("largest |z_mult|, MP1 / MP2",
        "3.32 PILLAR_OF_CREATION (regent) / 3.92 PILLAR_OF_CREATION (regent)",
        f"{largest(f, 'z_mult')} / {largest(t, 'z_mult')}")
    add("largest |z_add_all|, MP1 / MP2",
        "-2.84 MASTER_PLANNER (silent) / 3.59 PILLAR_OF_CREATION (regent)",
        f"{largest(f, 'z_add_all')} / {largest(t, 'z_add_all')}")
    d_mult = float((s.z_mult - s.z / s.patch.map(FACTORS)).abs().max())
    d_add = float((s.z_add_all - s.beta_pp / np.sqrt(s.se_pp ** 2 + s.tau_all ** 2))
                  .abs().max())
    d_tau = float((s.tau_all - s.patch.map(tau_pp())).abs().max())
    for check, d in [("z_mult = z ÷ factor, every row", d_mult),
                     ("z_add_all = beta_pp ÷ √(se_pp² + tau_all²), every row", d_add),
                     ("tau_all = q_tau.csv's τ (all pairs, pp), every row", d_tau)]:
        add(check, "max |difference| < 1e-9", "max |difference| < 1e-9" if d < 1e-9
            else f"max |difference| {d:.2e}")
    return out


# ------------------------------------------------------------------- beta vs stable

BETA_SE = {"calibrated multiplicative": ("se_mult", "stable_se_mult"),
           "calibrated additive": ("se_add", "stable_se_add"),
           "raw clustered": ("se", "stable_se_pp")}


def card_name(card_patch_id):
    return str(card_patch_id).split("@")[0].replace("_", " ").title()


PATCH_NOTES_CARDS = ROOT / "reference" / "patch_notes_cards.csv"
MINOR_WORDS = {"of", "and", "the", "in", "a", "an", "to", "for", "on", "at", "from", "with"}


def _fallback_name(card_id):
    """Title case with minor words lowercased after the first word: PILLAR_OF_CREATION ->
    Pillar of Creation. Apostrophes can't be recovered from an id (MONARCHS_GAZE)."""
    words = str(card_id).split("@")[0].replace("_", " ").lower().split()
    return " ".join(w if i and w in MINOR_WORDS else w.capitalize()
                    for i, w in enumerate(words))


@st.cache_data
def _display_names(mtime):
    """card_id -> display name from reference/patch_notes_cards.csv (the wiki patch notes'
    card names, as the card list spells them: "Monarch's Gaze"), open builds only."""
    if not PATCH_NOTES_CARDS.exists():
        return {}
    n = pd.read_csv(PATCH_NOTES_CARDS, dtype=str, keep_default_na=False)
    n = n[(n.card_id != "") & (n.card_name != "") & (n.in_card_list == "yes")
          & ~n.version.map(blind.is_sealed)]
    n = n.sort_values("date")
    return dict(zip(n.card_id, n.card_name))            # the latest open spelling wins


def display_name(card_id):
    """A card's display name: the patch notes' spelling where they name the card, else
    _fallback_name. Takes a card id or a card_patch_id."""
    cid = str(card_id).split("@")[0]
    mtime = PATCH_NOTES_CARDS.stat().st_mtime if PATCH_NOTES_CARDS.exists() else 0
    return _display_names(mtime).get(cid) or _fallback_name(cid)


def display_name_source(card_ids):
    """How many of card_ids get a patch-notes name and how many the fallback."""
    mtime = PATCH_NOTES_CARDS.stat().st_mtime if PATCH_NOTES_CARDS.exists() else 0
    names = _display_names(mtime)
    ids = pd.Series(pd.unique(pd.Series(card_ids).astype(str)))
    hit = ids.isin(list(names))
    return dict(cards=len(ids), from_patch_notes=int(hit.sum()), fallback=int((~hit).sum()))


def beta_vs_stable(interval, include_cross=False):
    """v_beta_estimates.csv rows (design beta, plus cross-branch if asked) with the chosen
    SEs on both axes (pp), the sign toward the change (v_inventory.csv: direction × sign of
    the stable ln ratio; mixed-direction tweaks keep +1) and clear flags (|z| > 2)."""
    v, inv = load("v_beta_estimates"), load("v_inventory")
    v = v[v.design.isin(["beta", "cross-branch"] if include_cross else ["beta"])].copy()
    sx, sy = BETA_SE[interval]
    i = inv.set_index("card_patch_id")
    ln = pd.to_numeric(i.stable_ln, errors="coerce").reindex(v.card_patch_id).fillna(1.0)
    d = pd.to_numeric(i.direction, errors="coerce").reindex(v.card_patch_id).fillna(1.0)
    s = np.where(d.values * np.sign(ln.values) < 0, -1.0, 1.0)
    s = np.where(i.mixed_direction.reindex(v.card_patch_id).values == "yes", 1.0, s)
    v = v.assign(x=v.beta, y=v.stable_beta_pp, sx=v[sx], sy=v[sy], sign=s,
                 card=v.card_patch_id.map(card_name), patch_name=v.patch.map(patch_name),
                 window=v.boundary.map(boundary_name),
                 group=np.where(v.design == "beta", v.patch.map(patch_name), "CROSS-BRANCH"))
    v["clear_beta"] = (v.x / v.sx).abs() > 2
    v["clear_stable"] = (v.y / v.sy).abs() > 2
    return v.reset_index(drop=True)


SLOPE_SETS = {"all kept (18 tweaks)": "all kept", "MP1 only (4)": "first",
              "MP2 only (14)": "second",
              "stable reweighted to beta's ascension mix (18)":
                  "variant: stable reweighted to beta band mix"}


def york_line(set_name, interval):
    """(slope, lo, hi, intercept_pp, calibration) from v_slope.csv, fit with intercept.
    Raw clustered SEs have no York fit in the table: the multiplicative one is returned."""
    s = load("v_slope")
    cal = "add" if interval == "calibrated additive" else "mult"
    r = s[(s.set == set_name) & (s.calibration == cal) & (s.intercept.astype(str) == "True")]
    if r.empty:
        return None
    r = r.iloc[0]
    return float(r.slope), float(r.slope_lo), float(r.slope_hi), float(r.intercept_pp), cal


def bp_table():
    """Per BP: date, tweaks first seen there, clean beta fits, clear on beta, the same tweaks
    clear on stable, median toward-change effect beta / stable, and the window's tau.
    Clear = |z| > 2 with the multiplicative calibrated SEs on both branches."""
    inv, bnd = load("v_inventory"), load("v_beta_placebo_boundaries")
    dates = build_dates()
    v = beta_vs_stable("calibrated multiplicative")
    rows = []
    for name, bid, *_ in NAMING[2:]:
        seen = inv[inv.first_beta_group.map(build_name) == name]
        fits = v[v.boundary.map(after_name) == name]
        win = bnd[(bnd.boundary.map(after_name) == name) & (bnd.fit_on == "all offers")
                  & bnd.design.isin(["beta", "cross-branch"])]
        tau = "; ".join(f"{t.tau_pp:.2f} ({'beta' if t.design == 'beta' else 'cross-branch'}"
                        f", {boundary_name(t.boundary)})" for t in win.itertuples())
        clear_b = fits[fits.clear_beta]
        rows.append({
            "BP": name, "build": bid, "date": dates.get(bid.split()[0], ""),
            "tweaks first seen here": len(seen), "clean beta fits": len(fits),
            "clear on beta": int(fits.clear_beta.sum()),
            "same tweaks clear on stable": int(clear_b.clear_stable.sum()),
            "median toward-change, beta (pp)":
                round(float((fits.sign * fits.x).median()), 2) if len(fits) else np.nan,
            "median toward-change, stable (pp)":
                round(float((fits.sign * fits.y).median()), 2) if len(fits) else np.nan,
            "window τ (pp)": tau or "—"})
    return pd.DataFrame(rows)


# --------------------------------------------------------------------- who's playing

BANDS = {"A0-1": range(0, 2), "A2-6": range(2, 7), "A7-10": range(7, 11)}


def ascension_shares(levels=False):
    """Offer share by ascension band (or level) for the stable windows' blocks and the beta
    windows' blocks (v_ascension.csv; shares summed within a band)."""
    a = load("v_ascension")
    a = a[a.scope.str.startswith(("stable", "beta"))].copy()
    a["band"] = a.ascension.map(lambda x: next(k for k, r in BANDS.items() if x in r))
    a["what"] = a.ascension.map(lambda x: f"A{x}") if levels else a.band
    a["order"] = a.ascension if levels else a.band.map(list(BANDS).index)
    g = a.groupby(["scope", "block", "what"], as_index=False).agg(
        share=("share", "sum"), offers=("offers", "sum"), order=("order", "min"))
    g["window"] = g.scope.map(_scope_name)
    g["bar"] = g.window + " · " + g.block
    g["branch"] = np.where(g.scope.str.startswith("stable"), "stable", "beta")
    return g


def _scope_name(scope):
    kind, _, rest = scope.partition(": ")
    rest = rest.replace(" (weeks 0-3)", "")
    if kind.startswith("stable"):
        return f"stable {boundary_name(rest)}"
    return f"beta {boundary_name(rest)}"


# -------------------------------------------------------------------------- weekly

def weekly_signed(prd, wk):
    """weekly.csv after-block cells in pp, signed toward the change, for the tweaks with a
    single direction (the export's toward_change set)."""
    d = prd[prd.toward_change.notna()][["card_patch_id", "patch", "change",
                                        "mixed_direction"]]
    w = wk[wk.block == "after"].merge(d, on="card_patch_id")
    return w.assign(toward_pp=100 * w.coef * signed(w.change, w.mixed_direction))


def weekly_summary(w):
    """Median toward-change gap per patch and week, with the number of tweaks per cell."""
    g = w.groupby(["patch", "week"]).agg(median_toward_pp=("toward_pp", "median"),
                                         tweaks=("toward_pp", "size")).reset_index()
    g["patch_name"] = g.patch.map(patch_name)
    g["horizon"] = np.where(g.week <= 3, "weeks 0-3 (primary)", "beyond week 3")
    return g


# ---------------------------------------------------------------------------- gate

QUOTE_FAKE_SLOPE = ("Fake slope on the eventual dose: +0.05 ± 0.18 log-odds per unit ln "
                    "(z +0.26)")
QUOTE_FAKE_FINAL = "fake patch v0.103.2 → v0.103.3 slope −0.01 ± 0.18 (14 tweaks)"


def _norm(text):
    return re.sub(r"[\s*]+", " ", text).strip()


def quoted(text, path=TRIAGE_MD):
    """True if `text` appears in the doc (whitespace and bold marks ignored)."""
    path = pathlib.Path(path)
    return path.exists() and _norm(text) in _norm(path.read_text())


def gate():
    """The tables against the numbers the docs quote, compared as printed. A list of dicts
    (check, source, expected, got, ok). Reads results/ itself, never the sample."""
    out = []

    def add(check, source, expected, got):
        out.append(dict(check=check, source=source, expected=expected, got=got,
                        ok=expected == got))

    p = load("pick_rate_did")
    if p is not None:
        for patch, exp in [("first", "13 of 26"), ("second", "2 of 17")]:
            g = p[p.patch == patch]
            add(f"calibrated weeks 0-3 clear count, {patch_name(patch)}",
                "results/pick_rate_did.csv, clearly_nonzero_h_cal", exp,
                f"{int((g.clearly_nonzero_h_cal == 'yes').sum())} of {len(g)}")
    add("calibration factors MP1 / MP2", "export.PLACEBO_FACTORS_H3", "4.10 / 2.67",
        f"{FACTORS['first']:.2f} / {FACTORS['second']:.2f}")
    if available("q_tau"):
        t = tau_pp()
        add("stable tau MP1 / MP2 (pp)", "q_tau.csv, all pairs, pp", "3.35 / 2.44",
            f"{t['first']:.2f} / {t['second']:.2f}")
    s = load("s_placebo_z")
    if s is not None:
        add("placebo pairs (MP1 + MP2)", "s_placebo_z.csv", "463 (217 + 246)",
            f"{len(s)} ({(s.patch == 'first').sum()} + {(s.patch == 'second').sum()})")
    if available("v_slope"):
        y = york_line("all kept", "calibrated multiplicative")
        add("beta-vs-stable pooled York slope", "v_slope.csv, all kept, mult, intercept",
            "0.58 [0.13, 0.97]", f"{y[0]:.2f} [{y[1]:.2f}, {y[2]:.2f}]")
    # The fake-patch slopes are random-effects meta-regressions (TRIAGE I: tau^2 0.015), not
    # plain weighted fits, so they are quoted from the docs rather than recomputed.
    add("fake-patch slope, 1,873-page run (quoted)", "TRIAGE.md section I", "quote found",
        "quote found" if quoted(QUOTE_FAKE_SLOPE) else "quote missing")
    add("fake-patch slope, final tables (quoted)", "SPIROMETRY.md, open question 10",
        "quote found", "quote found" if quoted(QUOTE_FAKE_FINAL, SPIROMETRY_MD)
        else "quote missing")
    fc = fake_patch_counts()
    if fc is not None:
        add("clear fake effects, raw / ÷ 2.67", "i_fake_patch.csv, weeks 0-3",
            "7 of 14 / 1 of 14", f"{fc['raw']} of {fc['n']} / {fc['cal']} of {fc['n']}")
    return out


# ------------------------------------------------------------- jump or trend (AA)

AA_SPEC = "weeks -6..3"                    # the primary broken-line fit in aa_fits.csv
AA_PATCH_LABEL = {"first": "MP1", "second": "MP2", "fake": "fake v0.103.2 → v0.103.3"}
AB_TESTS = ["T_step_scaled", "T_trend_scaled", "T_fade_scaled"]   # triage AB, ab_tests.csv
AB_LINE_NAME = {"LS": "line + step (AA)", "LSS": "two slopes + step (AB)"}


def pair_id(df):
    return df.patch + "|" + df.color + "|" + df.fit_on + "|" + df.pseudo_card


def jump_trend_pairs(include_fake=False):
    """aa_fits.csv's primary rows (weeks -6..3), one per placebo pair: z, beta, the step d,
    the trend part s × Δ, with display names and a pair id. No fits here."""
    f = load("aa_fits")
    f = f[f.spec == AA_SPEC].copy()
    if not include_fake:
        f = f[f.patch != "fake"]
    f["pair_id"] = pair_id(f)
    f["card"] = f.pseudo_card.map(display_name) + np.where(f.fit_on == "upgraded offers",
                                                           " (upgraded)", "")
    f["character"] = f.color.str.title()
    f["patch_name"] = f.patch.map(AA_PATCH_LABEL)
    f["row"] = f.patch_name + " · " + f.character
    # triage AB's scaled chi^2 drops (1 df each), when ab_tests.csv is there
    t = load("ab_tests")
    if t is not None:
        t = t.assign(pair_id=pair_id(t))[["pair_id"] + AB_TESTS]
        f = f.merge(t, on="pair_id", how="left", validate="1:1")
    else:
        for c in AB_TESTS:
            f[c] = np.nan
    return f.reset_index(drop=True)


def default_pair(pairs):
    """The largest |z| in MP1 (else the largest overall)."""
    p = pairs[pairs.patch == "first"]
    p = p if len(p) else pairs
    return p.loc[p.z.abs().idxmax(), "pair_id"]


def jump_trend_weekly(pid, lss=False):
    """One pair's weekly cells (aa_weekly.csv) with 95% clustered intervals, and its fitted
    broken line (aa_fits.csv, weeks -6..3) evaluated at the fitted weeks. With lss=True and
    ab_fits.csv there, the line frame also holds triage AB's two-slopes-plus-step fit (GLS):
    a + s × week before, a + d + (s + c) × week from week 0. Column `model` names the fit.
    Arithmetic only."""
    w = load("aa_weekly")
    w = w[pair_id(w) == pid].copy()
    w["is_ref"] = w.is_ref.astype(str).str.lower() == "true"
    w["lo_pp"] = w.coef_pp - 1.96 * w.se_pp
    w["hi_pp"] = w.coef_pp + 1.96 * w.se_pp
    w.loc[w.is_ref, ["lo_pp", "hi_pp"]] = 0.0
    cells = w[~w.is_ref].sort_values("week")
    f = load("aa_fits")
    f = f[(pair_id(f) == pid) & (f.spec == AA_SPEC)]
    line = pd.DataFrame(columns=["week", "fit_pp", "side", "model"])
    if len(f) and str(f.error.iloc[0]) in ("", "nan") and np.isfinite(f.s.iloc[0]):
        r = f.iloc[0]
        weeks = [int(x) for x in str(r.weeks_used).split()] + [-1]
        rows = []
        for side, ws in (("before", [x for x in weeks if x < 0]),
                         ("after", [x for x in weeks if x >= 0])):
            for x in sorted(set(ws)):
                rows.append(dict(week=x, fit_pp=r.a + r.s * x + (r.d if x >= 0 else 0.0),
                                 side=side, model=AB_LINE_NAME["LS"]))
        g = load("ab_fits") if lss else None
        g = g[pair_id(g) == pid] if g is not None else []
        if len(g):
            q = g.iloc[0]
            for side, ws in (("before", [x for x in weeks if x < 0]),
                             ("after", [x for x in weeks if x >= 0])):
                for x in sorted(set(ws)):
                    fit = q.LSS_a + q.LSS_s * x + ((q.LSS_d + q.LSS_c * x) if x >= 0 else 0.0)
                    rows.append(dict(week=x, fit_pp=fit, side=side, model=AB_LINE_NAME["LSS"]))
        line = pd.DataFrame(rows)
    return cells, line, (f.iloc[0] if len(f) else None)
