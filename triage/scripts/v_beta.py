"""Section V (EXPLORATORY): what the beta builds add for patches 1 and 2.

Every card change in these patches reached the beta branch before stable. V estimates each
change's effect on beta, compares it with its stable effect, and asks whether beta effects
forecast stable ones. Reads the current tables (data/runs, parser 1.7.0) through the guarded
loaders; update-3 builds stay sealed (spirometry.blind). Changes no factor, number or result.
Rules, definitions and what each outcome means are in TRIAGE.md section V, written after
part 0's counts and before any fit.

    python triage/scripts/v_beta.py --part 0            # inventory and counts: no pick rate, no fit
    python triage/scripts/v_beta.py --part 1 --time     # 10 fits, runtime estimate, saves nothing
    python triage/scripts/v_beta.py --part 1            # ascension bands on the stable fits
    python triage/scripts/v_beta.py --part 2 --time
    python triage/scripts/v_beta.py --part 2            # beta effects of the repeated changes
    python triage/scripts/v_beta.py --part 3            # beta against stable (saved fits only)
    python triage/scripts/v_beta.py --part 1 --analyze  # tables from the saved fits only
    python triage/scripts/v_beta.py --posthoc           # POST HOC (PR #10 review): v_posthoc_*.csv

Fits are appended to triage/out_final/v_*_fits.csv as each window finishes and a rerun skips
what is there. Delete a fits file to redo it.

Run from the repository root. Output: triage/out_final/v_*.csv (TRIAGE_OUT overrides), keyed by
tweak, boundary, window, card and ascension band. Players appear only as counts: no token,
hash or run ID is printed or written. runs.duckdb is opened read-only. Colors are derived
(db.py, open builds only); hotfix merges, blocks and the placebo loader are R part 1's
(r_dose.py), the fit and likelihood Q's (q_nudge.py).
"""
import argparse
import os
import resource
import sys
import time

import numpy as np
import pandas as pd

sys.path.insert(0, "triage/scripts")
import db  # noqa: E402
import q_nudge as q  # noqa: E402
import r_dose as r  # noqa: E402
from spirometry import did  # noqa: E402
from spirometry.blind import assert_open, is_open, sealed_in_text, version_key  # noqa: E402

OUT = q.OUT
BLOCK = r.BLOCK                      # 21 days from a block's first build (R part 1)
H3_WEEKS = 3                         # the stable fits' horizon: weeks 0-3
P_DEFAULT = 0.27                     # back-of-envelope pick rate when none is on file
STABLE_BEFORE = {"v0.103.2": "v0.99.1", "v0.107.1": "v0.103.3"}
PATCH = {"v0.103.2": "first", "v0.107.1": "second"}
TAU_Q = {"first": 3.35, "second": 2.44}          # Q part 1, pp (weeks 0-3 placebo pairs)
Store, tau_ci, spearman_ci = r.Store, r.tau_ci, r.spearman_ci


def save(t, name):
    os.makedirs(OUT, exist_ok=True)
    t.to_csv(f"{OUT}/{name}.csv", index=False)


def show(name, t):
    print(name, t.to_string(index=False), sep="\n", flush=True)


# ------------------------------------------------------------------------------ build groups

def groups(branch):
    """R part 1's hotfix-merged groups of a branch, open builds only (a group with a sealed
    member is dropped whole: nothing here reads a sealed build)."""
    return [g for g in r.build_groups(branch) if all(is_open(b) for b in g["builds"])]


def group_of(build, gs):
    for i, g in enumerate(gs):
        if build in g["builds"]:
            return i
    raise KeyError(build)


def stable_running(date):
    """The latest stable build released before `date` (its group)."""
    gs = [g for g in groups("stable") if g["release"] < date]
    return gs[-1]


# ------------------------------------------------------------------------------ part 0a

def _num(s):
    return float(str(s).replace("+", ""))


def _ln(old, new):
    try:
        o, n = _num(old), _num(new)
        return np.log(n / o) if o > 0 and n > 0 else np.nan
    except ValueError:
        return np.nan


def events(cv, card, builds):
    g = cv[(cv.card_id == card) & cv.build_id.isin(builds)]
    return [frozenset(e.split()) for e in g.event_ids], g


def inventory():
    """One row per solo-estimable tweak: first beta build, beta steps, the beta-only before
    block (if any), the cross-branch design's builds, and the revision window."""
    ts = did._csv("reference/tweak_sizes.csv")
    ts = ts[ts.solo_estimable == "yes"]
    ex = did._csv("reference/beta_exposure.csv").set_index("card_patch_id")
    cv = did._csv("reference/card_versions.csv")
    bg = groups("beta")
    rows = []
    for t in ts.itertuples():
        e = ex.loc[t.card_patch_id]
        fb = e.first_beta_build
        gi = group_of(fb, bg)
        G = bg[gi]
        S = stable_running(G["release"])
        P = bg[gi - 1] if gi > 0 else None
        steps = [s.split(":") for s in e.beta_steps.split("; ")]
        revised = e.revised_or_reverted.startswith("yes")
        first_old, first_new = steps[0][2].split(">")
        # the beta-only before block: the beta group just before G, a later version than the
        # stable build running when G came out, the card unchanged across it, its events
        # equal to the stable before block's (so its value there is the old stable value)
        why = ""
        if P is None:
            why = "no beta build before"
        elif not version_key(P["builds"][0]) > version_key(S["builds"][-1]):
            why = (f"previous beta {P['label']} is not after stable {S['label']} "
                   "(it predates that release's version)")
        else:
            ev_p, _ = events(cv, t.card_id, P["builds"])
            ev_s, _ = events(cv, t.card_id, [STABLE_BEFORE[t.stable_build]])
            ev_g, _ = events(cv, t.card_id, [G["builds"][0]])
            members = frozenset(e.member_events.split())
            if len(set(ev_p)) != 1:
                why = "card changes inside the before block"
            elif ev_p[0] != ev_s[0]:
                why = "card's beta before value differs from its stable old value"
            elif not (ev_g[0] - ev_p[0]) <= members or not (ev_g[0] - ev_p[0]):
                why = "the first-appearance build differs from the before block by other events"
        window = "beta window" if not why else "cross-branch only"
        rev = {}
        if revised:
            rb = steps[1][0]
            ri = group_of(rb, bg)
            rev = dict(revision_build=rb, revision_before=bg[ri - 1]["label"],
                       revision_after=bg[ri]["label"], revision_old=steps[1][2].split(">")[0],
                       revision_new=steps[1][2].split(">")[1])
        rows.append(dict(
            card_patch_id=t.card_patch_id, card_id=t.card_id, color=t.color,
            patch=PATCH[t.stable_build], stable_build=t.stable_build,
            stable_before=STABLE_BEFORE[t.stable_build], upgrade_only=t.upgrade_only,
            mixed_direction=t.mixed_direction, direction=int(t.direction),
            stable_old=t.upgrade_old if t.upgrade_only == "yes" else t.old,
            stable_new=t.upgrade_new if t.upgrade_only == "yes" else t.new,
            stable_ln=pd.to_numeric(t.upgraded_log_ratio if t.upgrade_only == "yes"
                                    else t.log_ratio, errors="coerce"),
            first_beta_build=fb, first_beta_group=G["label"],
            first_beta_release=str(G["release"].date()), beta_old=first_old, beta_new=first_new,
            # upgrade-only steps are deltas: their ln is the stable one when the step is it
            beta_ln=(_ln(first_old, first_new) if t.upgrade_only != "yes" else
                     pd.to_numeric(t.upgraded_log_ratio, errors="coerce") if not revised
                     else np.nan), n_beta_steps=int(e.n_beta_steps),
            beta_steps=e.beta_steps, stable_running_at_first_beta=S["label"],
            beta_before_group=P["label"] if P else "", window=window, why_not_beta_window=why,
            label="revised" if revised else window, **rev))
    out = pd.DataFrame(rows)
    out["dose_ratio_stable_over_beta"] = out.stable_ln / out.beta_ln
    return out


# ------------------------------------------------------------------------------ part 0b

COUNT_SQL = """
SELECT character, card_id, upgraded, count(*) AS offers,
       count(*) FILTER (WHERE ascension IS NOT NULL) AS offers_asc
FROM offers_with_version
WHERE list_contains($builds, build_id) AND start_time >= $t0 AND start_time < $t1
GROUP BY ALL
"""
RUNS_SQL = """
SELECT character, count(DISTINCT run_key) AS runs
FROM offers_with_version
WHERE list_contains($builds, build_id) AND start_time >= $t0 AND start_time < $t1
GROUP BY ALL
"""
_CNT = {}


def block_counts(con, builds, t0, t1):
    """Offers by character, card and upgraded, and runs by character, of the builds' offers
    started in [t0, t1). Counts only."""
    key = (tuple(builds), t0, t1)
    if key not in _CNT:
        builds = assert_open(builds, "block builds")
        p = dict(builds=builds, t0=t0.to_pydatetime(), t1=t1.to_pydatetime())
        o = con.execute(COUNT_SQL, p).df()
        n = con.execute(RUNS_SQL, p).df()
        for d in (o, n):
            d["color"] = d.character.map(db.CHARS)
        _CNT[key] = (o.dropna(subset=["color"]), n.dropna(subset=["color"]).set_index("color").runs)
    return _CNT[key]


def side_counts(con, builds, t0, t1, color, card, upgraded_only):
    o, n = block_counts(con, builds, t0, t1)
    oc = o[o.color == color]
    tr = oc[oc.card_id == card]
    if upgraded_only:
        tr = tr[tr.upgraded]
    return dict(runs=int(n.get(color, 0)), offers=int(oc.offers_asc.sum()),
                treated_offers=int(tr.offers_asc.sum()))


def g_block(gs_label, branch):
    g = next(x for x in groups(branch) if x["label"] == gs_label)
    return g["builds"], g["release"], g["release"] + BLOCK


def counts(con, inv):
    """Part 0b: runs, offers and treated offers per block, for every design a tweak has:
    beta (beta-only before block -> first-appearance block), cross-branch (stable build
    running when the beta opened -> first-appearance block), revision (block before the
    revision -> revision block), and the stable weeks 0-3 window for comparison."""
    rows = []
    for t in inv.itertuples():
        up = t.upgrade_only == "yes"
        designs = []
        after = g_block(t.first_beta_group, "beta")
        if t.window == "beta window":
            designs.append(("beta", g_block(t.beta_before_group, "beta"), after))
        designs.append(("cross-branch", g_block(t.stable_running_at_first_beta, "stable"), after))
        if t.label == "revised":
            designs.append(("revision", g_block(t.revision_before, "beta"),
                            g_block(t.revision_after, "beta")))
        sb = t.stable_before
        rel = did.release_date(t.stable_build)
        designs.append(("stable weeks 0-3", ([sb], pd.Timestamp("2000-01-01"),
                                              pd.Timestamp("2100-01-01")),
                        ([t.stable_build], rel, rel + pd.Timedelta(days=7 * (H3_WEEKS + 1)))))
        for name, b, a in designs:
            cb, ca = (side_counts(con, *x, t.color, t.card_id, up) for x in (b, a))
            rows.append(dict(card_patch_id=t.card_patch_id, color=t.color, patch=t.patch,
                             label=t.label, design=name, before=" ".join(b[0]),
                             after=" ".join(a[0]), before_start=str(b[1].date()),
                             after_start=str(a[1].date()), fit_on="upgraded offers" if up
                             else "all offers",
                             **{f"{k}_before": v for k, v in cb.items()},
                             **{f"{k}_after": v for k, v in ca.items()}))
    return pd.DataFrame(rows)


# ------------------------------------------------------------------------------ part 0c

ASC_SQL = """
SELECT ascension, count(*) AS offers FROM offers_with_version
WHERE list_contains($builds, build_id) AND start_time >= $t0 AND start_time < $t1
  AND ascension IS NOT NULL
GROUP BY ALL
"""


def asc_counts(con, builds, t0, t1):
    builds = assert_open(builds, "builds")
    return con.execute(ASC_SQL, dict(builds=builds, t0=t0.to_pydatetime(),
                                     t1=t1.to_pydatetime())).df().set_index("ascension").offers


def ascension(con, cnt):
    """Offer share by ascension level: the two stable windows (before block whole, after
    block weeks 0-3, every character's primary offers) and each beta block used in 0b."""
    early, late = pd.Timestamp("2000-01-01"), pd.Timestamp("2100-01-01")
    rows = []
    for stable, before in STABLE_BEFORE.items():
        rel = did.release_date(stable)
        b = asc_counts(con, [before], early, late)
        a = asc_counts(con, [stable], rel, rel + pd.Timedelta(days=7 * (H3_WEEKS + 1)))
        rows += [dict(scope=f"stable {PATCH[stable]}: {before} -> {stable} (weeks 0-3)",
                      block=blk, ascension=int(k), offers=int(v))
                 for blk, s in (("before", b), ("after", a)) for k, v in s.items()]
    bt = cnt[cnt.design.isin(["beta", "revision", "cross-branch"])][
        ["design", "before", "after", "before_start", "after_start"]].drop_duplicates()
    for x in bt.itertuples():
        for blk, builds, start in (("before", x.before, x.before_start),
                                   ("after", x.after, x.after_start)):
            t0 = pd.Timestamp(start)
            s = asc_counts(con, builds.split(), t0, t0 + BLOCK)
            rows += [dict(scope=f"{x.design}: {x.before} -> {x.after}", block=blk,
                          ascension=int(k), offers=int(v)) for k, v in s.items()]
    out = pd.DataFrame(rows).drop_duplicates()
    out["share"] = out.offers / out.groupby(["scope", "block"]).offers.transform("sum")
    return out


def bands_from(asc):
    """Three contiguous bands with offer shares as close to a third each as possible
    (smallest largest deviation), on the two stable windows' offers pooled."""
    s = asc[asc.scope.str.startswith("stable")].groupby("ascension").offers.sum().sort_index()
    sh, lv = (s / s.sum()).to_numpy(), s.index.to_numpy()
    best = None
    for i in range(1, len(lv) - 1):
        for j in range(i + 1, len(lv)):
            parts = [sh[:i].sum(), sh[i:j].sum(), sh[j:].sum()]
            dev = max(abs(p - 1 / 3) for p in parts)
            if best is None or dev < best[0]:
                best = (dev, i, j, parts)
    _, i, j, parts = best
    return [(int(lv[0]), int(lv[i - 1])), (int(lv[i]), int(lv[j - 1])), (int(lv[j]), int(lv[-1]))], parts


# ------------------------------------------------------------------------------ part 0d

def power(inv, cnt):
    """Back-of-envelope SE (pp): sqrt(p (1 - p) (1/n_before + 1/n_after)), which is
    sqrt(2 p (1 - p) / n) when both blocks hold n treated offers; p = the card's stable
    before-block pick rate (did_h3), else 0.27. Beside it: the same formula on the stable
    weeks 0-3 counts, the saved stable SE, and R part 1's tau for the matching boundary
    (pooled over characters) and character x boundary."""
    h3 = did_h3()
    ub = pd.read_csv(f"{OUT}/r_unit_tau.csv")
    pb = pd.read_csv(f"{OUT}/r_posthoc_boundary.csv")
    # R tables hold rows of sealed boundaries too: drop them before reading anything else
    ub = ub[~ub.boundary.map(lambda s: bool(sealed_in_text(s)))]
    pb = pb[~pb.boundary.map(lambda s: bool(sealed_in_text(s)))]
    rows = []
    for c in cnt.itertuples():
        p = h3.treated_rate_before.get(c.card_patch_id, np.nan)
        p_src = "stable before (did_h3)"
        if not np.isfinite(p):
            p, p_src = P_DEFAULT, "default 0.27"
        nb, na = c.treated_offers_before, c.treated_offers_after
        se = 100 * np.sqrt(p * (1 - p) * (1 / nb + 1 / na)) if nb > 0 and na > 0 else np.nan
        rows.append(dict(card_patch_id=c.card_patch_id, design=c.design, p=p, p_source=p_src,
                         treated_offers_before=nb, treated_offers_after=na, se_envelope_pp=se))
    out = pd.DataFrame(rows)
    st = out[out.design == "stable weeks 0-3"].set_index("card_patch_id").se_envelope_pp
    out["stable_se_envelope_pp"] = out.card_patch_id.map(st)
    out["stable_se_saved_pp"] = out.card_patch_id.map(100 * h3.se)
    out["ratio_to_stable_envelope"] = out.se_envelope_pp / out.stable_se_envelope_pp
    # R's tau at the same boundary (labels as R wrote them: "<old group> -> <new group>")
    lab = boundary_labels(cnt)
    out["boundary"] = lab
    out = out.merge(pb[["boundary", "tau_pp", "robust_sd_z"]].rename(
        columns=dict(tau_pp="r_boundary_tau_pp", robust_sd_z="r_boundary_robust_sd_z")),
        on="boundary", how="left")
    col = cnt.color.to_numpy()
    out["color"] = col
    u = ub[ub.status == "used"][["boundary", "color", "tau_pp", "robust_sd_z", "n_pairs"]].rename(
        columns=dict(tau_pp="r_unit_tau_pp", robust_sd_z="r_unit_robust_sd_z",
                     n_pairs="r_unit_pairs"))
    return out.merge(u, on=["boundary", "color"], how="left")


def boundary_labels(cnt):
    """R part 1's boundary label for each design row (blank for designs R did not fit)."""
    lab = {}
    for br in ("beta", "stable"):
        for g in groups(br):
            lab[" ".join(g["builds"])] = g["label"]
    out = []
    for c in cnt.itertuples():
        if c.design in ("beta", "revision"):
            out.append(f"{lab[c.before]} -> {lab[c.after]}")
        else:
            out.append("")
    return out


_H3 = {}


def did_h3():
    if not _H3:
        h = pd.read_parquet(f"{q.PLACEBO.rsplit('/', 1)[0]}/did_h3.parquet")
        assert_open([h.before_builds, h.after_builds], "did_h3 windows")
        _H3["h"] = h
    return _H3["h"]


# ------------------------------------------------------------------------------------ part 1

BANDS = (("low", 0, 1), ("mid", 2, 6), ("high", 7, 10))       # fixed from part 0c
BAND_NAMES = [b[0] for b in BANDS]
P1_COLS = (["window", "patch", "color", "kind", "card_patch_id", "pseudo_card", "fit_on"]
           + [f"{k}_{b}" for b in BAND_NAMES for k in ("beta", "se", "treated_after")]
           + ["v_low_mid", "v_low_high", "v_mid_high", "diff", "se_diff", "n_offers", "n_runs",
              "treated_rate_before", "error"])


def add_band(d):
    a = d.asc.to_numpy()
    band = np.select([a <= BANDS[0][2], a <= BANDS[1][2]], ["low", "mid"], "high")
    d["band"] = pd.Categorical(band, categories=BAND_NAMES)
    for b in BAND_NAMES:
        d[f"tp_{b}"] = (d.treat_post.to_numpy() * (band == b)).astype("int8")


def fit_band(df, key, pseudo=None, upgraded=None):
    """did_h3's fit with treat_post x band, plus card_id^band and block^band."""
    d, _ = did._subset(df, key, pseudo=pseudo, upgraded=upgraded, max_week_after=H3_WEEKS)
    add_band(d)
    fe = did._fixed_effects(d, None, False) + ["card_id^band", "block^band"]
    f = did._feols("picked ~ " + " + ".join(f"tp_{b}" for b in BAND_NAMES) + " | "
                   + " + ".join(fe), d)
    names = list(f._coefnames)
    if names != [f"tp_{b}" for b in BAND_NAMES]:
        raise ValueError(f"band terms estimated: {names}")
    c, v = f.coef().to_numpy(), np.asarray(f._vcov)
    t = d[d.is_treated]
    row = dict(n_offers=int(f._N), n_runs=int(d.run_key.nunique()),
               treated_rate_before=float(t.picked[~t.after].mean()),
               v_low_mid=v[0, 1], v_low_high=v[0, 2], v_mid_high=v[1, 2],
               diff=c[2] - c[0], se_diff=float(np.sqrt(v[2, 2] + v[0, 0] - 2 * v[0, 2])))
    for i, b in enumerate(BAND_NAMES):
        row.update({f"beta_{b}": c[i], f"se_{b}": float(np.sqrt(v[i, i])),
                    f"treated_after_{b}": int((t.after & (t.band == b)).sum())})
    return row


def part1_fits(con, pairs, time_only=False):
    fits = Store("v_band_fits", P1_COLS)
    h3 = did_h3().reset_index()
    h3 = h3[h3.error == ""]
    for (color, before, after), g in pairs.groupby(["color", "before_builds", "after_builds"],
                                                    sort=False):
        w = f"{color} {before} -> {after}"
        if w in fits.done and not time_only:
            continue
        t0 = time.time()
        df = r.load_h3(con, color, before, after)
        t_load = time.time() - t0
        real = h3[(h3.color == color) & (h3.before_builds == before) & (h3.after_builds == after)]
        jobs = [("real", x.card_patch_id, None, x.fit_on) for x in real.itertuples()]
        jobs += [("placebo", x.card_patch_id, x.pseudo_card, x.fit_on) for x in g.itertuples()]
        if time_only:
            jobs = jobs[:3] + [j for j in jobs if j[0] == "placebo"][:7]
        rows, t1 = [], time.time()
        for kind, cp, pseudo, fit_on in jobs:
            up = True if fit_on == "upgraded offers" else None
            row = dict(window=w, patch=PATCH[after], color=color, kind=kind, card_patch_id=cp,
                       pseudo_card=pseudo or "", fit_on=fit_on, error="")
            try:
                row.update(fit_band(df, cp, pseudo, up))
            except Exception as e:
                row["error"] = f"{type(e).__name__}: {e}"
            rows.append(row)
        if time_only:
            t = (time.time() - t1) / len(rows)
            n = len(h3) + len(pairs)
            print(f"part 1 timing ({w}, {len(df):,} offers): load {t_load:.0f} s, {t:.2f} s per "
                  f"fit; {n} fits and 9 loads: about {(n * t + 9 * t_load) / 60:.0f} min", flush=True)
            print(pd.DataFrame(rows)[["kind", "card_patch_id", "pseudo_card", "error"]].to_string())
            return
        fits.add(w, rows)
        print(f"  {w}: {len(rows)} fits ({len(real)} real), {time.time() - t0:.0f} s", flush=True)
        del df


def change_sign(inv):
    s = np.sign(inv.direction * inv.stable_ln)
    return s.where(inv.stable_ln.notna(), np.sign(inv.direction))


def pool(x, se):
    w = 1 / se ** 2
    est = float(np.sum(w * x) / np.sum(w))
    s = float(1 / np.sqrt(np.sum(w)))
    return est, s


def part1_tables():
    f = Store("v_band_fits", P1_COLS).read()
    ok = f[f.error.fillna("").eq("") & (f.se_diff > 0)].copy()
    for c in ["diff", "se_diff"] + [f"{k}_{b}" for b in BAND_NAMES for k in ("beta", "se")]:
        ok[c] = 100 * ok[c]
    ok["z_diff"] = ok["diff"] / ok.se_diff
    for b in BAND_NAMES:
        ok[f"z_{b}"] = ok[f"beta_{b}"] / ok[f"se_{b}"]
    pl, re_ = ok[ok.kind == "placebo"], ok[ok.kind == "real"].copy()
    cal = []
    for patch, g in pl.groupby("patch"):
        tau, lo, hi = tau_ci(g.assign(beta=g["diff"] / 100, se=g.se_diff / 100))
        row = dict(patch=patch, n_pairs=len(g), robust_sd_z_diff=q.robust_sd(g.z_diff),
                   sd_z_diff=g.z_diff.std(), tau_diff_pp=tau, tau_diff_lo=lo, tau_diff_hi=hi,
                   median_se_diff_pp=g.se_diff.median())
        bt = q.cluster_boot(g.pseudo_card.to_numpy(), lambda i: q.robust_sd(g.z_diff.to_numpy()[i]))
        row["robust_sd_lo"], row["robust_sd_hi"] = q.pct(bt)
        for b in BAND_NAMES:
            row[f"robust_sd_z_{b}"] = q.robust_sd(g[f"z_{b}"])
            row[f"tau_{b}_pp"] = q.mle(g[f"beta_{b}"], g[f"se_{b}"])[0]
        cal.append(row)
    cal = pd.DataFrame(cal)
    inv = pd.read_csv(f"{OUT}/v_inventory.csv").set_index("card_patch_id")
    re_["sign"] = re_.card_patch_id.map(change_sign(inv))
    c = cal.set_index("patch")
    re_["factor_diff"] = re_.patch.map(c.robust_sd_z_diff)
    re_["tau_diff_pp"] = re_.patch.map(c.tau_diff_pp)
    re_["se_diff_mult"] = re_.se_diff * re_.factor_diff.clip(lower=1)
    re_["se_diff_add"] = np.sqrt(re_.se_diff ** 2 + re_.tau_diff_pp ** 2)
    for b in BAND_NAMES:
        re_[f"se_{b}_mult"] = re_[f"se_{b}"] * re_.patch.map(c[f"robust_sd_z_{b}"]).clip(lower=1)
    pooled = []
    for patch, g in list(re_.groupby("patch")) + [("both", re_)]:
        for err in ("mult", "add"):
            se = g[f"se_diff_{err}"]
            for signed in (True, False):
                x = g["diff"] * (g.sign if signed else 1)
                est, s = pool(x, se)
                pooled.append(dict(patch=patch, calibration=err, signed=signed, n=len(g),
                                   pooled_diff_pp=est, se_pp=s, z=est / s,
                                   outcome=("differs by band" if abs(est / s) > 2 else
                                            "not shown") if signed else ""))
    cols = (["card_patch_id", "patch", "color", "fit_on", "sign", "n_offers"]
            + [c_ for b in BAND_NAMES for c_ in (f"beta_{b}", f"se_{b}", f"se_{b}_mult",
                                                  f"treated_after_{b}")]
            + ["diff", "se_diff", "se_diff_mult", "se_diff_add", "z_diff"])
    return re_[cols], cal, pd.DataFrame(pooled)


# ------------------------------------------------------------------------------------ part 2

P2_COLS = ["unit", "design", "boundary", "color", "fit_on", "card_patch_id", "pseudo_card",
           "beta", "se", "z", "n_offers", "n_runs", "treated_offers_before",
           "treated_offers_after", "rate_before", "rate_after", "n_control_cards", "n_eligible",
           "error"]
MIN_PAIRS = 10


def all_groups():
    return {g["label"]: g for br in ("beta", "stable") for g in groups(br)}


def label_of(builds):
    for lab, g in all_groups().items():
        if " ".join(g["builds"]) == builds:
            return lab
    raise KeyError(builds)


def units(inv, cnt):
    """Every (design, boundary, color, fit_on) part 2 fits, with its real tweaks."""
    kept = kept_tweaks(inv)
    rows = []
    for c in cnt.itertuples():
        t = inv.loc[c.card_patch_id]
        if c.design == "beta" and c.card_patch_id not in kept:
            continue
        if c.design == "cross-branch" and t.window != "cross-branch only":
            continue
        if c.design == "stable weeks 0-3":
            continue
        bd = f"{label_of(c.before)} -> {label_of(c.after)}"
        rows.append(dict(card_patch_id=c.card_patch_id, design=c.design, boundary=bd,
                         color=c.color, fit_on=c.fit_on, before=label_of(c.before),
                         after=label_of(c.after)))
    u = pd.DataFrame(rows)
    u["unit"] = u.design + "|" + u.boundary + "|" + u.color + "|" + u.fit_on
    return u


def kept_tweaks(inv):
    """Part 0's thresholds: T1 >= 51 treated offers in each beta block, T2 envelope SE
    <= 2.0 pp."""
    cnt = pd.read_csv(f"{OUT}/v_counts.csv")
    pw = pd.read_csv(f"{OUT}/v_power.csv")
    b = cnt[cnt.design == "beta"].merge(pw[pw.design == "beta"][["card_patch_id", "se_envelope_pp"]],
                                        on="card_patch_id")
    ok = (b.treated_offers_before >= q.MIN_OFFERS) & (b.treated_offers_after >= q.MIN_OFFERS) \
        & (b.se_envelope_pp <= 2.0)
    return set(b.card_patch_id[ok])


def unit_key(u, card):
    """A window row for did's model code: the real card (or none) with the controls
    unchanged across the unit's boundary."""
    g = all_groups()
    old, new = g[u.before], g[u.after]
    changed, flagged = did.window_changes(" ".join(old["builds"]), " ".join(new["builds"]))
    key = f"V:{u.unit}:{card}"
    q.FAKE_ROWS[key] = dict(card_id=card, control_exclusions=" ".join(sorted(changed - {card})),
                            control_behavior_flags=" ".join(sorted(flagged)), before_builds="",
                            after_builds="")
    return key, changed, dict(old=old, new=new)


def fit_real(df, key, upgraded=None):
    d, _ = did._subset(df, key, upgraded=upgraded)
    f = did._feols("picked ~ treat_post | " + " + ".join(did._fixed_effects(d, None, False)), d)
    t = d[d.is_treated]
    rr = did._rates(d)
    return dict(beta=float(f.coef()["treat_post"]), se=float(f.se()["treat_post"]),
                n_offers=int(f._N), n_runs=int(d.run_key.nunique()),
                treated_offers_before=int((~t.after).sum()),
                treated_offers_after=int(t.after.sum()), rate_before=rr["treated_rate_before"],
                rate_after=rr["treated_rate_after"],
                n_control_cards=int(d.card_id[~d.is_treated].nunique()))


def r_reusable(u):
    """R part 1 fitted this unit (an all-offers beta or revision unit R used)."""
    return u.design in ("beta", "revision") and u.fit_on == "all offers" and \
        u.boundary in set(r_units_used().boundary)


_RU = {}


def r_units_used():
    if not _RU:
        ub = pd.read_csv(f"{OUT}/r_unit_tau.csv")
        ub = ub[~ub.boundary.map(lambda s: bool(sealed_in_text(s)))]
        _RU["u"] = ub[ub.status == "used"]
    return _RU["u"]


def r_fits(boundary, color):
    f = pd.read_csv(f"{OUT}/r_dose_fits.csv")
    f = f[~f.boundary.map(lambda s: bool(sealed_in_text(s)))]
    return f[(f.boundary == boundary) & (f.color == color)]


def part2_fits(con, inv, cnt, time_only=False, gate=False):
    fits = Store("v_beta_fits", P2_COLS)
    U = units(inv, cnt)
    for unit, g in U.groupby("unit", sort=False):
        u = g.iloc[0]
        if unit in fits.done and not time_only and not gate:
            continue
        t0 = time.time()
        reuse = r_reusable(u)
        if gate and not reuse:
            continue
        k0, changed, bd = unit_key(u, g.card_patch_id.iloc[0].split("@")[0])
        sides = {bd[s]["label"]: r.load_side(con, u.color, bd[s]) for s in ("old", "new")}
        df = r.unit_df(sides, bd)
        up = True if u.fit_on == "upgraded offers" else None
        base = dict(unit=unit, design=u.design, boundary=u.boundary, color=u.color,
                    fit_on=u.fit_on)
        rows = []
        for cp in g.card_patch_id:
            key, _, _ = unit_key(u, cp.split("@")[0])
            row = dict(base, card_patch_id=cp, pseudo_card="", error="")
            try:
                row.update(fit_real(df, key, up))
                row["z"] = row["beta"] / row["se"]
            except Exception as e:
                row["error"] = f"{type(e).__name__}: {e}"
            rows.append(row)
        el = q.eligible(df, k0, q.card_order(u.color), upgraded=up)
        if reuse:
            rf = r_fits(u.boundary, u.color)
            if gate:
                for c in rf.pseudo_card[:2]:
                    got = q.fit(df, k0, c, upgraded=up)
                    sv = rf[rf.pseudo_card == c].iloc[0]
                    print(f"gate {unit} {c}: beta {got['beta']:.10f} vs R {sv.beta:.10f}; se "
                          f"{got['se']:.10f} vs R {sv.se:.10f}; R's cards == eligible[:20]: "
                          f"{list(rf.pseudo_card) == el[:q.N_PSEUDO]}", flush=True)
                return
            for x in rf.itertuples():
                rows.append(dict(base, card_patch_id="(R part 1)", pseudo_card=x.pseudo_card,
                                 beta=x.beta, se=x.se, z=x.z, n_offers=x.n_offers,
                                 n_runs=x.n_runs, treated_offers_before=x.pseudo_offers_before,
                                 treated_offers_after=x.pseudo_offers_after,
                                 rate_before=x.rate_before, rate_after=x.rate_after,
                                 n_control_cards=x.n_control_cards, n_eligible=x.n_eligible,
                                 error=x.error if isinstance(x.error, str) else ""))
        else:
            todo = el[:3] if time_only else el[:q.N_PSEUDO]
            t1 = time.time()
            for c in todo:
                row = dict(base, card_patch_id="", pseudo_card=c, n_eligible=len(el), error="")
                try:
                    row.update(_placebo(df, k0, c, up))
                    row["z"] = row["beta"] / row["se"]
                except Exception as e:
                    row["error"] = f"{type(e).__name__}: {e}"
                rows.append(row)
            if time_only:
                t = (time.time() - t1) / max(len(todo), 1)
                print(f"part 2 timing ({unit}, {len(df):,} offers): load+real "
                      f"{t1 - t0:.0f} s, {t:.2f} s per placebo fit", flush=True)
                return t, t1 - t0
        fits.add(unit, rows)
        print(f"  {unit}: {len(g)} real, {len(rows) - len(g)} placebo, {time.time() - t0:.0f} s",
              flush=True)


def _placebo(df, key, pseudo, up):
    x = q.fit(df, key, pseudo, upgraded=up)
    return dict(beta=x["beta"], se=x["se"], n_offers=x["n_offers"], n_runs=x["n_runs"],
                treated_offers_before=x["pseudo_offers_before"],
                treated_offers_after=x["pseudo_offers_after"], rate_before=x["rate_before"],
                rate_after=x["rate_after"], n_control_cards=x["n_control_cards"])


def part2_tables(inv):
    f = Store("v_beta_fits", P2_COLS).read()
    f["error"] = f.error.fillna("")
    pl = f[(f.pseudo_card.fillna("") != "") & f.error.eq("") & np.isfinite(f.z)]
    re_ = f[f.pseudo_card.fillna("") == ""].copy()
    pb = pd.read_csv(f"{OUT}/r_posthoc_boundary.csv")
    pb = pb[~pb.boundary.map(lambda s: bool(sealed_in_text(s)))].set_index("boundary")
    ut = []
    for unit, g in pl.groupby("unit", sort=False):
        tau, lo, hi = tau_ci(g)
        ut.append(dict(unit=unit, design=g.design.iloc[0], boundary=g.boundary.iloc[0],
                       color=g.color.iloc[0], fit_on=g.fit_on.iloc[0], n_pairs=len(g),
                       robust_sd_z=q.robust_sd(g.z), sd_z=g.z.std(), tau_pp=tau, tau_lo=lo,
                       tau_hi=hi, median_se_pp=100 * g.se.median(),
                       source="R part 1 (reused)" if (g.card_patch_id == "(R part 1)").all()
                       else "new fits"))
    ut = pd.DataFrame(ut)
    # pooled per boundary (a mu per unit), for the fallback and beside R's boundary tau
    bt = []
    for (design, bd, fit_on), g in pl.groupby(["design", "boundary", "fit_on"], sort=False):
        tau, lo, hi = tau_ci(g, unit="unit")
        bt.append(dict(design=design, boundary=bd, fit_on=fit_on, n_units=g.unit.nunique(),
                       n_pairs=len(g), robust_sd_z=q.robust_sd(g.z), tau_pp=tau, tau_lo=lo,
                       tau_hi=hi, r_boundary_tau_pp=pb.tau_pp.get(bd, np.nan),
                       r_boundary_robust_sd_z=pb.robust_sd_z.get(bd, np.nan)))
    bt = pd.DataFrame(bt)
    uu = ut.set_index("unit")
    bb = bt.set_index(["design", "boundary", "fit_on"])
    re_ = re_[re_.error.eq("")].copy()
    for c in ("beta", "se"):
        re_[c] = 100 * re_[c]
    own = re_.unit.map(uu.n_pairs).fillna(0) >= MIN_PAIRS
    bkey = list(zip(re_.design, re_.boundary, re_.fit_on))
    re_["calibration_from"] = np.where(own, "window's own placebos", "boundary pooled")
    re_["factor"] = np.where(own, re_.unit.map(uu.robust_sd_z),
                             [bb.robust_sd_z.get(k, np.nan) for k in bkey])
    re_["tau_pp"] = np.where(own, re_.unit.map(uu.tau_pp), [bb.tau_pp.get(k, np.nan) for k in bkey])
    re_["se_mult"] = re_.se * re_.factor.clip(lower=1)
    re_["se_add"] = np.sqrt(re_.se ** 2 + re_.tau_pp ** 2)
    re_["r_boundary_tau_pp"] = re_.boundary.map(pb.tau_pp)
    h3 = did_h3()
    re_["stable_beta_pp"] = re_.card_patch_id.map(100 * h3.beta)
    re_["stable_se_pp"] = re_.card_patch_id.map(100 * h3.se)
    pat = re_.card_patch_id.map(inv.patch)
    re_["patch"] = pat
    re_["stable_se_mult"] = re_.stable_se_pp * pat.map(q.FACTORS)
    re_["stable_se_add"] = np.sqrt(re_.stable_se_pp ** 2 + pat.map(TAU_Q) ** 2)
    re_["beta_dose"] = re_.card_patch_id.map(inv.beta_old.astype(str) + " -> " + inv.beta_new.astype(str))
    re_["stable_dose"] = re_.card_patch_id.map(inv.stable_old.astype(str) + " -> "
                                               + inv.stable_new.astype(str))
    rev = inv[inv.label == "revised"]
    for cp, t in rev.iterrows():          # the revision step's dose on revision rows
        m = (re_.card_patch_id == cp) & (re_.design == "revision")
        re_.loc[m, "beta_dose"] = f"{t.revision_old:g} -> {t.revision_new:g}"
    re_["label"] = np.where(re_.design == "cross-branch", "CROSS-BRANCH (descriptive)",
                            np.where(re_.design == "revision", "revision step (3c only)",
                                     "beta window"))
    cols = ["card_patch_id", "patch", "label", "design", "boundary", "color", "fit_on", "beta",
            "se", "se_mult", "se_add", "calibration_from", "factor", "tau_pp",
            "r_boundary_tau_pp", "beta_dose", "stable_dose", "stable_beta_pp", "stable_se_pp",
            "stable_se_mult", "stable_se_add", "n_offers", "n_runs", "treated_offers_before",
            "treated_offers_after", "n_control_cards"]
    return re_[cols], ut, bt


# ------------------------------------------------------------------------------------ part 3

def york(x, y, sx, sy, intercept=True):
    """Errors-in-both-variables line (York / weighted Deming): minimise
    sum (y - a - b x)^2 / (sy^2 + b^2 sx^2)."""
    from scipy import optimize
    x, y, sx, sy = (np.asarray(v, float) for v in (x, y, sx, sy))

    def obj(b):
        w = 1 / (sy ** 2 + b * b * sx ** 2)
        a = np.sum(w * (y - b * x)) / np.sum(w) if intercept else 0.0
        return np.sum(w * (y - a - b * x) ** 2), a

    grid = np.linspace(-10, 10, 401)          # a grid, then a bounded search beside its best
    b0 = grid[np.argmin([obj(b)[0] for b in grid])]
    res = optimize.minimize_scalar(lambda b: obj(b)[0], bounds=(b0 - 0.05, b0 + 0.05),
                                   method="bounded", options=dict(xatol=1e-8))
    return float(res.x), float(obj(res.x)[1])


def slope_row(d, err, intercept, label):
    x, y = d.beta.to_numpy(), d.stable_beta_pp.to_numpy()
    sx, sy = d[f"se_{err}"].to_numpy(), d[f"stable_se_{err}"].to_numpy()
    b, a = york(x, y, sx, sy, intercept)
    rng = np.random.default_rng(q.BOOT_SEED)
    bt = []
    for _ in range(q.N_BOOT):
        i = rng.integers(0, len(d), len(d))
        if len(set(i)) < 3:
            continue
        bt.append(york(x[i], y[i], sx[i], sy[i], intercept)[0])
    lo, hi = q.pct(bt)
    read = ("no positive relation" if hi <= 0 else
            "not informative" if lo <= 0 and hi >= 1 else
            "same effect, consistent" if lo <= 1 <= hi else
            "smaller on stable" if hi < 1 else "larger on stable")
    return dict(set=label, calibration=err, intercept=intercept, n=len(d), slope=b, slope_lo=lo,
                slope_hi=hi, intercept_pp=a, reading=read)


def sign_row(d, err, label):
    from scipy import stats
    zb, zs = d.beta / d[f"se_{err}"], d.stable_beta_pp / d[f"stable_se_{err}"]
    both = (zb.abs() > 2) & (zs.abs() > 2)
    agree = int((np.sign(zb[both]) == np.sign(zs[both])).sum())
    n = int(both.sum())
    p = stats.binomtest(agree, n, 0.5, alternative="greater").pvalue if n else np.nan
    return dict(set=label, calibration=err, n=len(d), n_both_clear=n, n_same_sign=agree,
                p_one_sided=p, n_beta_clear=int((zb.abs() > 2).sum()),
                n_stable_clear=int((zs.abs() > 2).sum()))


def naive_forecasts(inv):
    """The patch's dose-response line, leave one out, on the other line tweaks: meta-
    regression of beta_lo on x with se_lo x the patch's factor; at the tweak's dose, in pp
    (times p (1 - p) of the stable before rate)."""
    from common import fit as meta_fit, on_line, all_tweaks
    sys.path.insert(0, "triage/scripts")
    d = on_line(all_tweaks("h3"))
    out = {}
    for cp, t in d.iterrows():
        g = d[(d.patch == t.patch) & (d.index != cp)]
        se = g.se_lo * q.FACTORS[t.patch]
        X = np.column_stack([np.ones(len(g)), g.x])
        b, cov, tau2, _, _ = meta_fit(g.beta_lo, se, X)
        p = t.treated_rate_before
        out[cp] = 100 * (b[0] + b[1] * t.x) * p * (1 - p)
    return pd.Series(out)


def forecast(d, err):
    from scipy import stats
    s = np.sqrt(d[f"se_{err}"] ** 2 + d[f"stable_se_{err}"] ** 2)
    res = d.stable_beta_pp - d.beta
    rows = []
    for lvl in (0.80, 0.95):
        z = stats.norm.ppf(0.5 + lvl / 2)
        k, n = int((res.abs() <= z * s).sum()), len(d)
        lo, hi = stats.binom.ppf([0.025, 0.975], n, lvl)
        rows.append(dict(level=lvl, covered=k, n=n, share=k / n if n else np.nan,
                         nominal_range=f"{int(lo)}-{int(hi)} of {n}",
                         reading="intervals honest" if lo <= k <= hi else
                         "overconfident" if k < lo else "intervals too wide"))
    return rows


def reweighted(bw):
    """bw with stable_beta_pp / stable_se_* replaced by the part 1 band effects weighted to
    the beta after block's offer shares by band (all characters)."""
    f = Store("v_band_fits", P1_COLS).read()
    f = f[(f.kind == "real") & f.error.fillna("").eq("")].set_index("card_patch_id")
    asc = pd.read_csv(f"{OUT}/v_ascension.csv")
    g = all_groups()
    out = bw.copy()
    for i, x in out.iterrows():
        b, a = x.boundary.split(" -> ")
        scope = f"beta: {' '.join(g[b]['builds'])} -> {' '.join(g[a]['builds'])}"
        s_ = asc[(asc.scope == scope) & (asc.block == "after")]
        w = np.array([s_[(s_.ascension >= lo) & (s_.ascension <= hi)].share.sum()
                      for _, lo, hi in BANDS])
        r_ = f.loc[x.card_patch_id]
        bvec = np.array([r_[f"beta_{k}"] for k in BAND_NAMES])
        V = np.diag([r_[f"se_{k}"] ** 2 for k in BAND_NAMES])
        V[0, 1] = V[1, 0] = r_.v_low_mid
        V[0, 2] = V[2, 0] = r_.v_low_high
        V[1, 2] = V[2, 1] = r_.v_mid_high
        est, se = 100 * w @ bvec, 100 * np.sqrt(w @ V @ w)
        out.loc[i, "stable_beta_pp"] = est
        out.loc[i, "stable_se_mult"] = se * q.FACTORS[x.patch]
        out.loc[i, "stable_se_add"] = np.sqrt(se ** 2 + TAU_Q[x.patch] ** 2)
    return out


def part3c(inv):
    """Revised tweaks, descriptive: the stable effect against the cross-branch first step
    (unscaled and x stable ln / first-step ln) and against the revision step, in calibrated
    z of the gap (multiplicative)."""
    p2 = pd.read_csv(f"{OUT}/v_beta_estimates.csv")
    rows = []
    for cp, t in inv[inv.label == "revised"].iterrows():
        e = p2[p2.card_patch_id == cp].set_index("design")
        st, sst = e.stable_beta_pp.iloc[0], e.stable_se_mult.iloc[0]
        rev_ln = _ln(t.revision_old, t.revision_new)
        for name, b, s_, ratio in (
                ("cross-branch first step, unscaled", e.beta["cross-branch"],
                 e.se_mult["cross-branch"], 1.0),
                ("cross-branch first step x stable/beta dose", e.beta["cross-branch"],
                 e.se_mult["cross-branch"], t.stable_ln / t.beta_ln),
                ("revision step, unscaled", e.beta["revision"], e.se_mult["revision"], 1.0),
                ("revision step x stable/revision dose", e.beta["revision"],
                 e.se_mult["revision"], t.stable_ln / rev_ln)):
            f_, sf = b * ratio, abs(s_ * ratio)
            rows.append(dict(card_patch_id=cp, patch=t.patch, stable_dose=f"{t.stable_old} -> {t.stable_new}",
                             first_step=f"{t.beta_old} -> {t.beta_new}",
                             revision_step=f"{t.revision_old:g} -> {t.revision_new:g}",
                             forecast=name, dose_ratio=ratio, forecast_pp=f_, forecast_se_mult=sf,
                             stable_beta_pp=st, stable_se_mult=sst,
                             z_gap=(st - f_) / np.sqrt(sf ** 2 + sst ** 2)))
    return pd.DataFrame(rows)


def part3(inv):
    p2 = pd.read_csv(f"{OUT}/v_beta_estimates.csv")
    bw = p2[p2.design == "beta"].copy()
    sets = {"all kept": bw, "first": bw[bw.patch == "first"], "second": bw[bw.patch == "second"],
            "variant: R's run rule (no patch-1 windows)": bw[bw.patch == "second"],
            "variant: no v0.107.0 tweaks (date reading)": bw[~bw.boundary.str.endswith("v0.107.0")]}
    slopes, signs, cover = [], [], []
    for label, d in sets.items():
        for err in ("mult", "add"):
            signs.append(sign_row(d, err, label))
            for icpt in (True, False):
                if len(d) >= 3:
                    slopes.append(slope_row(d, err, icpt, label))
            for row in forecast(d, err):
                cover.append(dict(set=label, calibration=err, **row))
    # stable effects reweighted to the beta after block's band mix (part 1), descriptive
    rw = reweighted(bw)
    sets_rw = {"variant: stable reweighted to beta band mix": rw}
    for label, d in sets_rw.items():
        for err in ("mult", "add"):
            signs.append(sign_row(d, err, label))
            for icpt in (True, False):
                slopes.append(slope_row(d, err, icpt, label))
            for row in forecast(d, err):
                cover.append(dict(set=label, calibration=err, **row))
    # MAE against the naive dose line
    nv = naive_forecasts(inv)
    mae = []
    for label, d in sets.items():
        d = d[d.card_patch_id.isin(nv.index)]
        if len(d) < 2:
            continue
        eb = (d.stable_beta_pp - d.beta).abs().to_numpy()
        en = (d.stable_beta_pp - d.card_patch_id.map(nv)).abs().to_numpy()
        rng = np.random.default_rng(q.BOOT_SEED)
        bt = [np.mean(eb[i] - en[i]) for i in (rng.integers(0, len(d), len(d))
                                                for _ in range(q.N_BOOT))]
        lo, hi = q.pct(bt)
        mae.append(dict(set=label, n=len(d), mae_beta_pp=eb.mean(), mae_naive_pp=en.mean(),
                        diff_pp=eb.mean() - en.mean(), diff_lo=lo, diff_hi=hi,
                        reading="beta better" if hi < 0 else "beta worse" if lo > 0 else
                        "no better or worse"))
    per = bw[["card_patch_id", "patch", "boundary", "beta", "se_mult", "se_add",
              "stable_beta_pp", "stable_se_mult", "stable_se_add"]].copy()
    per["naive_pp"] = per.card_patch_id.map(nv)
    per["pi95_lo"] = per.beta - 1.96 * np.sqrt(per.se_mult ** 2 + per.stable_se_mult ** 2)
    per["pi95_hi"] = per.beta + 1.96 * np.sqrt(per.se_mult ** 2 + per.stable_se_mult ** 2)
    per["z_gap_mult"] = (per.stable_beta_pp - per.beta) / np.sqrt(per.se_mult ** 2
                                                                  + per.stable_se_mult ** 2)
    return (pd.DataFrame(slopes), pd.DataFrame(signs), pd.DataFrame(cover), pd.DataFrame(mae),
            per)


# ------------------------------------------------------- post hoc (Phil's PR #10 review)
# POST HOC: computed after the results were read, in answer to review comments. Nothing here
# changes a rule, a declared outcome or any table above; it writes only v_posthoc_*.csv.

def _line(y, se, x):
    """Meta-regression of y on [1, x] (common.fit): coefficients, covariance, tau2."""
    from common import fit as meta_fit
    X = np.column_stack([np.ones(len(x)), np.asarray(x, float)])
    b, cov, tau2, _, _ = meta_fit(y, se, X)
    return b, cov, tau2


def posthoc_forecasts(inv):
    """Four forecasts of each kept tweak's stable weeks 0-3 effect (pp):
    raw beta; the same-release benchmark (the patch's stable dose line, leave one out,
    = part 3b's naive line); the beta dose line (leave one out on the patch's beta tweaks);
    patch 1's stable dose line applied to patch 2's doses. Lines are fitted in log-odds
    units (beta / p(1-p), p the block's treated rate before) with multiplicative-calibrated
    SEs and converted back with the stable before rate, as part 3b. 'slope' forecasts use
    slope x dose (the reviewer's wording); 'line' forecasts add the intercept.
    Forecast variance: the line's parameter variance at the dose plus its tau2 (0 for raw
    beta: its own calibrated SE instead)."""
    from common import all_tweaks, on_line
    h = on_line(all_tweaks("h3"))
    p2 = pd.read_csv(f"{OUT}/v_beta_estimates.csv")
    bw = p2[p2.design == "beta"].set_index("card_patch_id")
    fits = Store("v_beta_fits", P2_COLS).read()
    fits = fits[(fits.pseudo_card.fillna("") == "") & (fits.design == "beta")]
    bw["rate_before_beta"] = fits.set_index("card_patch_id").rate_before.reindex(bw.index)
    bw["x"] = h.x.reindex(bw.index)
    pb = bw.rate_before_beta * (1 - bw.rate_before_beta)
    bw["beta_lo"] = bw.beta / 100 / pb
    bw["se_lo_mult"] = bw.se_mult / 100 / pb
    rows = []
    p1 = h[h.patch == "first"]
    b1, cov1, tau1 = _line(p1.beta_lo, p1.se_lo * q.FACTORS["first"], p1.x)
    for cp, t in bw.iterrows():
        ps = h.treated_rate_before.get(cp, np.nan)
        k = 100 * ps * (1 - ps)
        base = dict(card_patch_id=cp, patch=t.patch, x=t.x, stable_beta_pp=t.stable_beta_pp,
                    stable_se_mult=t.stable_se_mult, stable_se_add=t.stable_se_add)
        rows.append(dict(base, forecast="raw beta", pre_release=True, n_fit=np.nan,
                         forecast_pp=t.beta, forecast_se_mult=t.se_mult, forecast_se_add=t.se_add))
        if pd.isna(t.x):
            continue
        # same-release benchmark: the patch's stable line, leave one out (part 3b's naive)
        g = h[(h.patch == t.patch) & (h.index != cp)]
        b, cov, tau2 = _line(g.beta_lo, g.se_lo * q.FACTORS[t.patch], g.x)
        v = np.array([1.0, t.x])
        rows.append(dict(base, forecast="same-release benchmark (stable line, leave one out)",
                         pre_release=False, n_fit=len(g), forecast_pp=k * (v @ b),
                         forecast_se_mult=k * np.sqrt(v @ cov @ v + tau2)))
        # beta dose line, leave one out on the patch's kept beta tweaks on the line
        g = bw[(bw.patch == t.patch) & (bw.index != cp) & bw.x.notna()]
        b, cov, tau2 = _line(g.beta_lo, g.se_lo_mult, g.x)
        for kind, val, var in (("slope", b[1] * t.x, t.x ** 2 * cov[1, 1]),
                               ("line", v @ b, v @ cov @ v)):
            rows.append(dict(base, forecast=f"beta dose line ({kind}, leave one out)",
                             pre_release=True, n_fit=len(g), forecast_pp=k * val,
                             forecast_se_mult=k * np.sqrt(var + tau2)))
        if t.patch == "second":
            for kind, val, var in (("slope", b1[1] * t.x, t.x ** 2 * cov1[1, 1]),
                                   ("line", v @ b1, v @ cov1 @ v)):
                rows.append(dict(base, forecast=f"patch 1 stable line on patch 2 doses ({kind})",
                                 pre_release=True, n_fit=len(p1), forecast_pp=k * val,
                                 forecast_se_mult=k * np.sqrt(var + tau1)))
    d = pd.DataFrame(rows)
    d["forecast_se_add"] = d.forecast_se_add.fillna(d.forecast_se_mult)
    d["error_pp"] = d.stable_beta_pp - d.forecast_pp
    for err in ("mult", "add"):
        d[f"z_gap_{err}"] = d.error_pp / np.sqrt(d[f"forecast_se_{err}"] ** 2
                                                 + d[f"stable_se_{err}"] ** 2)
    return d


def posthoc_scores(d):
    """MAE (and its difference from raw beta on the same tweaks, tweak bootstrap) and 80/95%
    coverage of each forecast, per set. Sets: tweaks with every forecast in the set."""
    from scipy import stats
    out = []
    sets = {"all kept on the line (17)": d.patch.notna(), "first (3 on the line)": d.patch == "first",
            "second (14)": d.patch == "second"}
    for label, m in sets.items():
        s = d[m]
        has_x = s.groupby("card_patch_id").forecast.transform("size") > 1
        s = s[has_x]
        raw = s[s.forecast == "raw beta"].set_index("card_patch_id").error_pp.abs()
        for name, g in s.groupby("forecast", sort=False):
            g = g.set_index("card_patch_id")
            e = g.error_pp.abs()
            r_ = raw.reindex(e.index).to_numpy()
            rng = np.random.default_rng(q.BOOT_SEED)
            bt = [np.mean(e.to_numpy()[i] - r_[i]) for i in
                  (rng.integers(0, len(e), len(e)) for _ in range(q.N_BOOT))]
            lo, hi = q.pct(bt) if name != "raw beta" else (np.nan, np.nan)
            row = dict(set=label, forecast=name, pre_release=bool(g.pre_release.iloc[0]),
                       n=len(g), n_fit_per_line=g.n_fit.min(), mae_pp=e.mean(),
                       diff_from_raw_beta_pp=e.mean() - raw.reindex(e.index).mean(),
                       diff_lo=lo, diff_hi=hi)
            for err in ("mult", "add"):
                for lvl in (0.80, 0.95):
                    z = stats.norm.ppf(0.5 + lvl / 2)
                    kk = int((g[f"z_gap_{err}"].abs() <= z).sum())
                    a, b = stats.binom.ppf([0.025, 0.975], len(g), lvl)
                    row[f"cover{int(lvl * 100)}_{err}"] = kk
                    row[f"cover{int(lvl * 100)}_{err}_reading"] = (
                        "honest" if a <= kk <= b else "overconfident" if kk < a else "too wide")
            row["nominal80"] = "-".join(str(int(v)) for v in stats.binom.ppf([0.025, 0.975], len(g), 0.8))
            row["nominal95"] = "-".join(str(int(v)) for v in stats.binom.ppf([0.025, 0.975], len(g), 0.95))
            out.append(row)
    return pd.DataFrame(out)


def posthoc_offset():
    """Patch 1's -3.4 pp intercept (4 points): the weighted mean gap (stable - beta), each
    gap's calibrated z, and the York intercept and slope leaving out each tweak."""
    p2 = pd.read_csv(f"{OUT}/v_beta_estimates.csv")
    d = p2[(p2.design == "beta") & (p2.patch == "first")].reset_index(drop=True)
    rows = []
    for err in ("mult", "add"):
        s = np.sqrt(d[f"se_{err}"] ** 2 + d[f"stable_se_{err}"] ** 2)
        gap = d.stable_beta_pp - d.beta
        est, se = pool(gap, s)
        rows.append(dict(what="weighted mean gap, stable - beta", calibration=err, left_out="",
                         n=len(d), value_pp=est, se_pp=se, z=est / se, slope=np.nan))
        for i in range(len(d)):
            g = d.drop(index=i)
            b, a = york(g.beta, g.stable_beta_pp, g[f"se_{err}"], g[f"stable_se_{err}"])
            rows.append(dict(what="York intercept, leave one out", calibration=err,
                             left_out=d.card_patch_id[i], n=len(g), value_pp=a, se_pp=np.nan,
                             z=np.nan, slope=b))
        b, a = york(d.beta, d.stable_beta_pp, d[f"se_{err}"], d[f"stable_se_{err}"])
        rows.append(dict(what="York intercept, all four", calibration=err, left_out="", n=len(d),
                         value_pp=a, se_pp=np.nan, z=np.nan, slope=b))
    return pd.DataFrame(rows)


def posthoc_noise():
    """Noise floor by branch for the 18 kept tweaks: median calibrated SEs (pp), the
    calibration used, and the clear counts."""
    p2 = pd.read_csv(f"{OUT}/v_beta_estimates.csv")
    d = p2[p2.design == "beta"]
    rows = []
    for patch, g in list(d.groupby("patch")) + [("both", d)]:
        rows.append(dict(patch=patch, n=len(g),
                         beta_median_se_mult_pp=g.se_mult.median(),
                         stable_median_se_mult_pp=g.stable_se_mult.median(),
                         beta_median_se_add_pp=g.se_add.median(),
                         stable_median_se_add_pp=g.stable_se_add.median(),
                         beta_factor_range=f"{g.factor.min():.2f}-{g.factor.max():.2f}",
                         beta_tau_range_pp=f"{g.tau_pp.min():.2f}-{g.tau_pp.max():.2f}",
                         stable_factor=q.FACTORS.get(patch, np.nan),
                         stable_tau_pp=TAU_Q.get(patch, np.nan),
                         beta_clear_mult=int((g.beta.abs() > 2 * g.se_mult).sum()),
                         stable_clear_mult=int((g.stable_beta_pp.abs() > 2 * g.stable_se_mult).sum()),
                         beta_clear_at_stable_se=int((g.beta.abs() > 2 * g.stable_se_mult).sum()),
                         beta_clear_add=int((g.beta.abs() > 2 * g.se_add).sum()),
                         stable_clear_add=int((g.stable_beta_pp.abs() > 2 * g.stable_se_add).sum()),
                         beta_clear_at_stable_se_add=int((g.beta.abs() > 2 * g.stable_se_add).sum())))
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------- privacy check

BAD_COLUMN = ("uploader", "player", "run_key", "run_hash", "screen_id", "hash", "steam",
              "start_time", "token", "seed")


def _is_num(v):
    try:
        float(v)
        return True
    except ValueError:
        return False


def privacy():
    """Every v_*.csv: no column named like an identifier, no value that looks like a hash or
    a joined key. Prints a one-line verdict per file; raises if anything is found."""
    import glob
    import re
    hexlike = re.compile(r"\b[0-9a-f]{12,}\b")
    bad = []
    for path in sorted(glob.glob(f"{OUT}/v_*.csv")):
        d = pd.read_csv(path, dtype=str, keep_default_na=False)
        cols = [c for c in d.columns if any(b in c.lower() for b in BAD_COLUMN)]
        vals = {v for c in d.columns for v in d[c].unique() if not _is_num(v)
                and ((hexlike.search(v) and re.search("[a-f]", v)) or v.count("|") >= 4
                     or len(v) > 120)}
        if cols or vals:
            bad.append((path, cols, sorted(vals)[:5]))
        print(f"privacy: {path}: {len(d)} rows, {len(d.columns)} columns, "
              f"{'FLAGGED' if cols or vals else 'clean'}")
    if bad:
        raise SystemExit(f"privacy check failed: {bad}")


# ------------------------------------------------------------------------------------- main

def part0(con):
    inv = inventory()
    save(inv, "v_inventory")
    show("v_inventory", inv[["card_patch_id", "patch", "upgrade_only", "first_beta_group",
                             "beta_before_group", "stable_running_at_first_beta", "label",
                             "window", "beta_steps", "stable_old", "stable_new",
                             "why_not_beta_window"]])
    cnt = counts(con, inv)
    save(cnt, "v_counts")
    show("v_counts", cnt.drop(columns=["color", "fit_on"]))
    asc = ascension(con, cnt)
    save(asc, "v_ascension")
    bands, parts = bands_from(asc)
    piv = asc[asc.scope.str.startswith("stable")].pivot_table(
        index="ascension", columns=["scope", "block"], values="share")
    print("ascension shares, stable windows", piv.round(3).to_string(), sep="\n")
    print("bands (pooled stable windows):", bands, [round(p, 3) for p in parts], flush=True)
    pw = power(inv, cnt)
    save(pw, "v_power")
    show("v_power", pw)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--part", type=int, choices=(0, 1, 2, 3), action="append")
    ap.add_argument("--posthoc", action="store_true",
                    help="post hoc tables for the PR #10 review (saved tables only)")
    ap.add_argument("--time", action="store_true")
    ap.add_argument("--analyze", action="store_true")
    ap.add_argument("--gate", action="store_true", help="part 2: refit 2 of R's placebo fits")
    args = ap.parse_args()
    T0 = time.time()
    pd.set_option("display.width", 250, "display.max_columns", 60, "display.max_rows", 400,
                  "display.max_colwidth", 70, "display.float_format", "{:.3f}".format)
    if args.posthoc:                      # POST HOC (PR #10 review): saved tables only
        FC = posthoc_forecasts(pd.read_csv(f"{OUT}/v_inventory.csv").set_index("card_patch_id"))
        for t, name in ((FC, "v_posthoc_forecasts"), (posthoc_scores(FC), "v_posthoc_scores"),
                        (posthoc_offset(), "v_posthoc_offset"), (posthoc_noise(), "v_posthoc_noise")):
            save(t, name)
            show(name, t)
        if not args.part:
            privacy()
            raise SystemExit(f"done in {time.time() - T0:.0f} s")
    if not args.part:
        raise SystemExit("give --part or --posthoc")
    db.use_derived_colors()
    con = db.connect()
    if 0 in args.part:
        part0(con)
    if args.part != [0]:
        q.patch_did(con)
    if 1 in args.part:
        PAIRS = did.placebo_pairs(pd.read_parquet(q.PLACEBO))
        if len(PAIRS) != 463:
            raise SystemExit("placebo_h3 does not give 463 pairs")
        if not args.analyze:
            part1_fits(con, PAIRS, time_only=args.time)
        if not args.time:
            BE, CAL, POOL = part1_tables()
            save(BE, "v_band_effects"), save(CAL, "v_band_placebo"), save(POOL, "v_band_pooled")
            show("v_band_placebo", CAL)
            show("v_band_pooled", POOL)
            show("v_band_effects", BE)
    INV = pd.read_csv(f"{OUT}/v_inventory.csv").set_index("card_patch_id")
    if 2 in args.part:
        CNT = pd.read_csv(f"{OUT}/v_counts.csv")
        if args.gate:
            part2_fits(con, INV, CNT, gate=True)
        elif not args.analyze:
            part2_fits(con, INV, CNT, time_only=args.time)
        if not args.time and not args.gate:
            EST, UT, BT = part2_tables(INV)
            save(EST, "v_beta_estimates"), save(UT, "v_beta_placebo_units")
            save(BT, "v_beta_placebo_boundaries")
            show("v_beta_placebo_units", UT)
            show("v_beta_placebo_boundaries", BT)
            show("v_beta_estimates", EST)
    if 3 in args.part:
        SL, SG, CV, MAE, PER = part3(INV)
        REV = part3c(INV)
        for t, name in ((SL, "v_slope"), (SG, "v_sign"), (CV, "v_coverage"), (MAE, "v_mae"),
                        (PER, "v_forecast"), (REV, "v_revised")):
            save(t, name)
            show(name, t)
    privacy()
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 2 ** 30
    print(f"done in {time.time() - T0:.0f} s; peak RSS {rss:.1f} GB")
