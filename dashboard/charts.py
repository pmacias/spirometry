"""Chart functions for the dashboard (Altair). Each takes a tidy DataFrame and returns a
chart; no data wrangling beyond unit conversion happens here.

Colors: Okabe-Ito blue / vermillion for buff / nerf; dark goldenrod / purple for the first
and second patch, always paired with a marker shape so color is never the only cue. All
pairs pass a colorblind-separation check on a light background (the app pins Streamlit's
light theme in .streamlit/config.toml).
"""
import altair as alt
import numpy as np
import pandas as pd

BUFF, NERF, NO_DIRECTION = "#0072B2", "#D55E00", "#767676"
PATCH_COLOR = {"first": "#B8860B", "second": "#6A3D9A"}
PATCH_SHAPE = {"first": "circle", "second": "square"}
BEFORE, AFTER = "#767676", "#0072B2"
TREATED, CONTROLS = "#000000", "#999999"
GRID = "#bbbbbb"


def _patch_scales(patches):
    patches = [p for p in PATCH_COLOR if p in set(patches)]
    color = alt.Scale(domain=patches, range=[PATCH_COLOR[p] for p in patches])
    shape = alt.Scale(domain=patches, range=[PATCH_SHAPE[p] for p in patches])
    return color, shape


def _zero(axis="x"):
    """A thin reference line at zero."""
    enc = alt.X("zero:Q") if axis == "x" else alt.Y("zero:Q")
    return alt.Chart(pd.DataFrame({"zero": [0]})).mark_rule(color=GRID).encode(enc)


# Open (hollow) versions of the circle, square and diamond as filled SVG paths, so filled vs
# open can be a shape in a legend (the hole is the inner path, wound the other way).
RING = {"circle": "M-1,0A1,1,0,1,1,1,0A1,1,0,1,1,-1,0Z"
                  "M-0.58,0A0.58,0.58,0,1,0,0.58,0A0.58,0.58,0,1,0,-0.58,0Z",
        "square": "M-1,-1H1V1H-1ZM-0.6,-0.6V0.6H0.6V-0.6Z",
        "diamond": "M0,-1L1,0L0,1L-1,0ZM0,-0.58L-0.58,0L0,0.58L0.58,0Z"}
SOLID = {"circle": "circle", "square": "square", "diamond": "diamond"}


def robust_limit(lo, hi, est=None, k=4.0, pad=1.05):
    """A symmetric axis limit that one very wide interval can't set: the largest |end| (and
    |estimate|) among the rows whose interval is at most k times the median width. Rows
    beyond it are drawn clipped and marked off-scale by the chart."""
    lo, hi = np.asarray(lo, float), np.asarray(hi, float)
    w = hi - lo
    keep = w <= k * np.nanmedian(w) if np.isfinite(w).any() else np.ones(len(w), bool)
    vals = [np.abs(lo[keep]), np.abs(hi[keep])]
    if est is not None:
        vals.append(np.abs(np.asarray(est, float)[keep]))
    v = np.concatenate(vals) if len(vals[0]) else np.array([1.0])
    return float(np.nanmax(v)) * pad if np.isfinite(v).any() else 1.0


def nice_limit(lim, steps=(1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10)):
    """lim rounded up to a round number (so the end ticks land on the axis ends)."""
    if not lim or not np.isfinite(lim):
        return 1.0
    mag = 10 ** np.floor(np.log10(lim))
    return float(next(s * mag for s in steps if s * mag >= lim))


def _offscale(df, lo, hi, est, lim):
    """Ends of bars beyond ±lim, as marker rows: pos (the axis end), the true value, the
    side, plus every column of the row (for y / colour / tooltips)."""
    rows = []
    for _, r in df.iterrows():
        for side, val in [(-1, min(r[lo], r[est])), (1, max(r[hi], r[est]))]:
            if side * val > lim:
                rows.append({**r.to_dict(), "pos": side * lim, "true_end": val,
                             "side": "low" if side < 0 else "high"})
    return pd.DataFrame(rows)


def forest(df, title, domain):
    """One row per tweak: effect in percentage points with its 95% interval.
    df: label, beta_pp, lo_pp, hi_pp, change (buff / nerf / ''), plus tooltip columns.
    domain: the x range (shared between panels so they compare directly)."""
    df = df.assign(change=df.change.replace("", "no single direction"))
    order = df.sort_values("beta_pp").label.tolist()
    color = alt.Color("change:N", title="Change",
                      scale=alt.Scale(domain=["buff", "nerf", "no single direction"],
                                      range=[BUFF, NERF, NO_DIRECTION]))
    y = alt.Y("label:N", sort=order, title=None, axis=alt.Axis(labelLimit=240))
    tooltip = [alt.Tooltip("label:N", title="card"),
               alt.Tooltip("beta_pp:Q", title="change (pp)", format="+.1f"),
               alt.Tooltip("lo_pp:Q", title="95% low", format="+.1f"),
               alt.Tooltip("hi_pp:Q", title="95% high", format="+.1f"),
               alt.Tooltip("rate_before_pp:Q", title="pick rate before (%)", format=".1f"),
               alt.Tooltip("rate_after_pp:Q", title="pick rate after (%)", format=".1f"),
               alt.Tooltip("n_treated_offers:Q", title="offers of the card", format=",")]
    base = alt.Chart(df).encode(y=y, color=color, tooltip=tooltip)
    interval = base.mark_rule(strokeWidth=2).encode(
        x=alt.X("lo_pp:Q", title="change in pick rate vs. unchanged cards "
                                  "(percentage points)", scale=alt.Scale(domain=domain)),
        x2="hi_pp:Q")
    point = base.mark_point(filled=True, size=70, opacity=1).encode(x="beta_pp:Q")
    return (_zero("x") + interval + point).properties(title=title, height=alt.Step(22))


def dose_response(points, lines, title):
    """Effect (log-odds) against size of change, one color and shape per patch. Filled
    points are on the fitted line; open points (mixed direction, upgrade-only) are not.
    points: label, x, y, y_lo, y_hi, patch, on_line (bool), kind.
    lines: x, y, patch ('first' / 'second', or 'all tweaks' for one line over both)."""
    groups = [g for g in ["first", "second", "all tweaks"]
              if g in set(points.patch) | set(lines.patch)]
    colors = {**PATCH_COLOR, "all tweaks": NO_DIRECTION}
    shapes = {**PATCH_SHAPE, "all tweaks": "diamond"}
    color = alt.Color("patch:N", title="Patch",
                      scale=alt.Scale(domain=groups, range=[colors[g] for g in groups]))
    shape = alt.Shape("patch:N", title="Patch",
                      scale=alt.Scale(domain=groups, range=[shapes[g] for g in groups]))
    x = alt.X("x:Q", title="size of change: direction × ln(new / old)")
    tooltip = [alt.Tooltip("label:N", title="card"), alt.Tooltip("kind:N", title="tweak"),
               alt.Tooltip("x:Q", title="size of change", format="+.2f"),
               alt.Tooltip("y:Q", title="effect (log-odds)", format="+.2f")]
    base = alt.Chart(points)
    bars = base.mark_rule(strokeWidth=1.5, opacity=0.5).encode(
        x=x, y=alt.Y("y_lo:Q", title="effect on pick rate (log-odds)"), y2="y_hi:Q",
        color=color)
    on = base.transform_filter("datum.on_line").mark_point(
        filled=True, size=70, opacity=1).encode(x=x, y="y:Q", color=color, shape=shape,
                                                tooltip=tooltip)
    off = base.transform_filter("!datum.on_line").mark_point(
        filled=False, size=90, strokeWidth=2, opacity=1).encode(
        x=x, y="y:Q", color=color, shape=shape, tooltip=tooltip)
    fitted = alt.Chart(lines).mark_line(strokeWidth=2).encode(
        x="x:Q", y="y:Q", color=color, detail="patch:N")
    return alt.layer(_zero("x"), _zero("y"), fitted, bars, on, off).properties(
        title=title, height=460)


def before_after(df, title):
    """Pick rate before and after, treated card vs. its unchanged controls (a slope chart).
    df: who ('this card' / 'unchanged': its controls), block ('before' / 'after'), rate_pp."""
    df = df.assign(block=pd.Categorical(df.block, ["before", "after"]))
    color = alt.Color("who:N", legend=None,          # labelled directly at the right
                      scale=alt.Scale(domain=["this card", "unchanged"],
                                      range=[TREATED, CONTROLS]))
    base = alt.Chart(df).encode(
        x=alt.X("block:N", sort=["before", "after"], title=None,
                axis=alt.Axis(labelAngle=0)),
        y=alt.Y("rate_pp:Q", title="pick rate (%)", scale=alt.Scale(zero=True)),
        color=color, detail="who:N",
        tooltip=[alt.Tooltip("who:N"), alt.Tooltip("block:N"),
                 alt.Tooltip("rate_pp:Q", title="pick rate (%)", format=".1f")])
    # End labels: when the two after-rates are closer than a line of text, push the higher
    # label up and the lower one down so they don't print over each other.
    height, line_px = 300, 13
    after = df[df.block == "after"].set_index("who").rate_pp
    ymax = float(df.rate_pp.max()) * 1.05 or 1.0
    gap_px = abs(after.get("this card", 0) - after.get("unchanged", 0)) / ymax * height
    push = max(0.0, (line_px - gap_px) / 2)
    upper = "this card" if after.get("this card", 0) >= after.get("unchanged", 0) \
        else "unchanged"
    labels = [base.transform_filter(f"datum.block == 'after' && datum.who == '{w}'")
              .mark_text(align="left", dx=8, dy=-push if w == upper else push)
              .encode(text="who:N") for w in ["this card", "unchanged"]]
    return alt.layer(base.mark_line(strokeWidth=2), base.mark_point(filled=True, size=70),
                     *labels).properties(title=title, height=height)


def weekly(df, title, extra=()):
    """The card's gap to its controls by week from the release (week 0 = release week),
    relative to the last week before it (week -1, drawn as an open square at 0). Cells with
    a very wide interval are clipped at the axis (robust_limit) and marked with an arrowhead
    and their true value. df: week, block, coef_pp, lo_pp, hi_pp, n_offers. extra: more
    layers drawn on top, on the same axes (jump_trend_weekly's fitted line)."""
    color = alt.Color("block:N", title="Build",
                      scale=alt.Scale(domain=["before", "after"], range=[BEFORE, AFTER]),
                      legend=alt.Legend(labelExpr="datum.label == 'before' ? "
                                                  "'old build' : 'new build'"))
    lim = nice_limit(robust_limit(df.lo_pp, df.hi_pp, df.coef_pp))
    ys = alt.Scale(domain=[-lim, lim], nice=False)
    x = alt.X("week_x:Q", title="weeks from the release (week 0 = release week)",
              axis=alt.Axis(tickMinStep=1))
    df = df.assign(week_x=df.week + np.where(df.block == "before", -0.12, 0.12))
    off = _offscale(df, "lo_pp", "hi_pp", "coef_pp", lim)
    df = df.assign(lo_c=df.lo_pp.clip(-lim, lim), hi_c=df.hi_pp.clip(-lim, lim),
                   pt_c=df.coef_pp.clip(-lim, lim))
    tooltip = [alt.Tooltip("week:Q"), alt.Tooltip("block:N", title="build"),
               alt.Tooltip("coef_pp:Q", title="gap vs. week −1 (pp)", format="+.1f"),
               alt.Tooltip("lo_pp:Q", title="95% low", format="+.1f"),
               alt.Tooltip("hi_pp:Q", title="95% high", format="+.1f"),
               alt.Tooltip("n_offers:Q", title="offers of the card", format=",")]
    base = alt.Chart(df).encode(x=x, color=color, tooltip=tooltip)
    bars = base.mark_rule(strokeWidth=1.5).encode(
        y=alt.Y("lo_c:Q", title="gap vs. week −1 (percentage points)", scale=ys), y2="hi_c:Q")
    pts = base.mark_point(filled=True, size=60, opacity=1).encode(y="pt_c:Q")
    ref = alt.Chart(pd.DataFrame({"week_x": [-1], "y": [0], "t": ["week −1 = 0"]}))
    ref = ref.mark_point(shape="square", filled=False, size=60, color=BEFORE,
                         strokeWidth=2).encode(x="week_x:Q", y=alt.Y("y:Q", scale=ys)) + \
        ref.mark_text(align="center", dy=14, fontSize=10, color="#555555").encode(
            x="week_x:Q", y=alt.Y("y:Q", scale=ys), text="t:N")
    release = alt.Chart(pd.DataFrame({"week_x": [-0.5], "text": ["release"]}))
    rule = release.mark_rule(strokeDash=[4, 4], color="#333333").encode(x="week_x:Q")
    text = release.mark_text(align="left", dx=4, dy=-6, color="#333333",
                             baseline="top").encode(x="week_x:Q", y=alt.value(0),
                                                    text="text:N")
    layers = [_zero("y"), rule, text, bars, pts, ref, *extra]
    if len(off):
        off = off.assign(note=[f"{v:+.0f}" for v in off.true_end])
        ob = alt.Chart(off).encode(x="week_x:Q", y=alt.Y("pos:Q", scale=ys), color=color)
        layers += [ob.transform_filter(f"datum.side == '{side}'").mark_point(
                       shape=f"triangle-{arrow}", filled=True, size=80, opacity=1)
                   for side, arrow in [("high", "up"), ("low", "down")]]
        # old build's number to the left of its arrow, new build's to the right
        for side, dy in [("high", 7), ("low", -7)]:
            for block, align, dx in [("before", "right", -6), ("after", "left", 6)]:
                layers.append(ob.transform_filter(
                    f"datum.side == '{side}' && datum.block == '{block}'").mark_text(
                    align=align, dx=dx, dy=dy, fontSize=10).encode(text="note:N"))
        title = alt.Title(title, subtitle="▲ / ▼ at the edge: the interval runs off the "
                                          "axis; the number is where it ends (pp)")
    return alt.layer(*layers).properties(title=title, height=320)


def anticipation(df, title):
    """Change at the first-beta date (old-card builds) against the main effect, with a
    y = x line. df: label, patch, main_pp, post_pp, lo_pp, hi_pp, lead_days."""
    color, shape = _patch_scales(df.patch)
    lim = nice_limit(float(np.nanmax(np.abs(np.r_[df.main_pp, df.lo_pp, df.hi_pp]))) * 1.05)
    domain = alt.Scale(domain=[-lim, lim], nice=False)
    legend = alt.Legend(symbolOpacity=1,
                        labelExpr="datum.label == 'first' ? 'MP1' : 'MP2'")
    diag = alt.Chart(pd.DataFrame({"x": [-lim, lim], "y": [-lim, lim]})).mark_line(
        strokeDash=[2, 3], color=NO_DIRECTION).encode(x="x:Q", y="y:Q")
    x = alt.X("main_pp:Q", title="main effect at the stable release (pp)", scale=domain,
              axis=alt.Axis(labelFlush=False))
    color = alt.Color("patch:N", title="Patch", scale=color, legend=legend)
    tooltip = [alt.Tooltip("label:N", title="card"),
               alt.Tooltip("main_pp:Q", title="main effect (pp)", format="+.1f"),
               alt.Tooltip("post_pp:Q", title="change at beta date (pp)", format="+.1f"),
               alt.Tooltip("lead_days:Q", title="lead time (days)")]
    base = alt.Chart(df)
    bars = base.mark_rule(strokeWidth=1.5, opacity=0.5).encode(
        x=x, y=alt.Y("lo_pp:Q", title="change at the first-beta date, old-card builds (pp)",
                     scale=domain), y2="hi_pp:Q", color=color)
    pts = base.mark_point(filled=True, size=70, opacity=1).encode(
        x=x, y="post_pp:Q", color=color, shape=alt.Shape("patch:N", title="Patch",
                                                          scale=shape, legend=legend),
        tooltip=tooltip)
    return alt.layer(_zero("x"), _zero("y"), diag, bars, pts).properties(
        title=title, height=460, width=460)


# ------------------------------------------------------------- diagnostic pages (section W)

SHAKE_COLOR = {"within beta": "#0072B2", "stable major update": "#6A3D9A",
               "fake patch (no card changes)": "#B8860B",
               "cross-branch (stable → beta)": "#D55E00"}
GROUP_COLOR = {**{"MP1": PATCH_COLOR["first"], "MP2": PATCH_COLOR["second"]},
               "CROSS-BRANCH": "#BBBBBB"}
GROUP_SHAPE = {"MP1": PATCH_SHAPE["first"], "MP2": PATCH_SHAPE["second"],
               "CROSS-BRANCH": "triangle-up"}
BAND_COLOR = {"A0-1": "#E69F00", "A2-6": "#56B4E9", "A7-10": "#009E73"}


def forest_signed(df, title, domain, x_title):
    """One row per tweak: the weeks 0-3 effect signed toward the change (pp) with ±2 of the
    chosen SE. Filled = clear (|z| > 2), open = not. Mixed-direction tweaks keep their raw
    sign and are grey. Bars beyond the domain are clipped at the axis end and marked with an
    arrowhead and their true end. df: label, toward_pp, toward_lo, toward_hi, change, kind,
    clear, z. x_title: str or list of lines."""
    lim = float(domain[1])
    df = df.assign(change=np.where(df.kind.str.startswith("mixed"), "mixed (raw sign)",
                                   df.change.fillna("")),
                   clear_txt=np.where(df.clear, "clear (|z| > 2)", "not clear"))
    off = _offscale(df, "toward_lo", "toward_hi", "toward_pp", lim)
    df = df.assign(lo_c=df.toward_lo.clip(-lim, lim), hi_c=df.toward_hi.clip(-lim, lim),
                   pt_c=df.toward_pp.clip(-lim, lim))
    order = df.sort_values("toward_pp").label.tolist()
    color = alt.Color("change:N", title="Change",
                      scale=alt.Scale(domain=["buff", "nerf", "mixed (raw sign)"],
                                      range=[BUFF, NERF, NO_DIRECTION]))
    shape = alt.Shape("clear_txt:N", title="Dot",
                      scale=alt.Scale(domain=["clear (|z| > 2)", "not clear"],
                                      range=[SOLID["circle"], RING["circle"]]))
    y = alt.Y("label:N", sort=order, title=None, axis=alt.Axis(labelLimit=260))
    tooltip = [alt.Tooltip("label:N", title="card"), alt.Tooltip("kind:N", title="tweak"),
               alt.Tooltip("toward_pp:Q", title="toward the change (pp)", format="+.2f"),
               alt.Tooltip("beta_pp:Q", title="raw effect (pp)", format="+.2f"),
               alt.Tooltip("se_pp:Q", title="chosen SE (pp)", format=".2f"),
               alt.Tooltip("toward_lo:Q", title="bar low (pp)", format="+.1f"),
               alt.Tooltip("toward_hi:Q", title="bar high (pp)", format="+.1f"),
               alt.Tooltip("z:Q", title="z", format="+.2f"),
               alt.Tooltip("clear_txt:N", title="|z| > 2")]
    xs = alt.Scale(domain=[-lim, lim], nice=False)
    base = alt.Chart(df).encode(y=y, color=color, tooltip=tooltip)
    interval = base.mark_rule(strokeWidth=2).encode(
        x=alt.X("lo_c:Q", title=x_title, scale=xs), x2="hi_c:Q")
    pts = base.mark_point(filled=True, size=70, opacity=1).encode(x="pt_c:Q", shape=shape)
    layers = [_zero("x"), interval, pts]
    if len(off):
        off = off.assign(note=[f"off-scale: to {v:+.0f}" for v in off.true_end])
        ob = alt.Chart(off).encode(y=y, x=alt.X("pos:Q", scale=xs), color=color)
        layers += [
            ob.transform_filter(f"datum.side == '{side}'").mark_point(
                shape=f"triangle-{arrow}", filled=True, size=90, opacity=1)
            for side, arrow in [("high", "right"), ("low", "left")]] + [
            ob.transform_filter("datum.side == 'high'").mark_text(
                align="right", dx=-9, dy=-8, fontSize=10).encode(text="note:N"),
            ob.transform_filter("datum.side == 'low'").mark_text(
                align="left", dx=9, dy=-8, fontSize=10).encode(text="note:N")]
    return alt.layer(*layers).properties(title=title, height=alt.Step(20))


def placebo_hist(placebo, treated, col, binwidth, domain, title):
    """Histogram of placebo z (counts) with the standard normal (sd 1) scaled to the same
    counts, and the treated tweaks' z as ticks below the axis. Values beyond the axis are
    piled in its end bins and counted in a note at each end. placebo / treated: a z column
    named `col`; treated also has label."""
    lo, hi = domain
    eps = binwidth / 1000
    p = placebo.assign(zz=placebo[col].clip(lo + eps, hi - eps))
    t = treated.assign(zz=treated[col].clip(lo + eps, hi - eps))
    n = len(p)
    xs = np.linspace(lo, hi, 241)
    keys = ["placebo pairs (unchanged cards)", "honest z: sd 1, same count",
            "treated tweaks (ticks below)"]
    what = alt.Color("what:N", title=None, scale=alt.Scale(domain=keys,
                                                           range=[CONTROLS, TREATED, BUFF]),
                     legend=alt.Legend(orient="top", symbolOpacity=1, labelLimit=220))
    curve = pd.DataFrame({"x": xs, "what": keys[1],
                          "y": n * binwidth * np.exp(-xs ** 2 / 2) / np.sqrt(2 * np.pi)})
    step = 4 if hi - lo > 16 else (2 if hi - lo > 8 else 1)
    axis = alt.Axis(values=list(np.arange(lo, hi + step / 2, step)), format="~g")
    scale = alt.Scale(domain=[lo, hi], nice=False)
    x = alt.X("zz:Q", bin=alt.Bin(step=binwidth, extent=[lo, hi]), scale=scale, axis=axis,
              title="z (effect ÷ SE, unitless)")
    hist = alt.Chart(p.assign(what=keys[0])).mark_bar(opacity=0.8).encode(
        x=x, y=alt.Y("count():Q", title="placebo pairs (count)"), color=what,
        tooltip=[alt.Tooltip("count():Q", title="pairs")])
    normal = alt.Chart(curve).mark_line(strokeWidth=2).encode(
        x=alt.X("x:Q", scale=scale), y="y:Q", color=what)
    notes = []
    for side, mask_p, mask_t, x0, align in [
            ("low", placebo[col] < lo, treated[col] < lo, lo, "left"),
            ("high", placebo[col] > hi, treated[col] > hi, hi, "right")]:
        if mask_p.any() or mask_t.any():
            sign = "<" if side == "low" else ">"
            notes.append({"x": x0, "align": align,
                          "t": f"{sign} {x0:+g}: {int(mask_p.sum())} placebo, "
                               f"{int(mask_t.sum())} treated (piled here)"})
    layers = [hist, normal]
    for nt in notes:
        layers.append(alt.Chart(pd.DataFrame([nt])).mark_text(
            align=nt["align"], baseline="top", dy=2, fontSize=10, color="#333333").encode(
            x=alt.X("x:Q", scale=scale), y=alt.value(0), text="t:N"))
    ticks = alt.Chart(t.assign(what=keys[2])).mark_tick(thickness=2, size=18,
                                                        opacity=0.9).encode(
        x=alt.X("zz:Q", scale=scale, axis=axis, title="treated tweaks' z (same scale)"),
        color=what,
        tooltip=[alt.Tooltip("label:N", title="treated card"),
                 alt.Tooltip(f"{col}:Q", title="z", format="+.2f")])
    top = alt.layer(*layers).properties(title=title, height=260)
    return alt.vconcat(top, ticks.properties(height=30)).resolve_scale(x="shared")


def shake(df, title):
    """Placebo tau (pp) with its 95% interval, one row per boundary (or character unit),
    grouped by kind. df: row, kind, level, tau, lo, hi, design, n_units, n_pairs, units,
    runs_before, runs_after, source."""
    kinds = [k for k in SHAKE_COLOR if k in set(df.kind)]
    color = alt.Color("kind:N", title="Kind of boundary",
                      scale=alt.Scale(domain=kinds, range=[SHAKE_COLOR[k] for k in kinds]))
    y = alt.Y("row:N", sort=df.row.tolist(), title=None, axis=alt.Axis(labelLimit=320))
    tooltip = [alt.Tooltip("row:N", title="boundary"), alt.Tooltip("kind:N", title="kind"),
               alt.Tooltip("design:N", title="design"),
               alt.Tooltip("tau:Q", title="τ (pp)", format=".2f"),
               alt.Tooltip("lo:Q", title="95% low", format=".2f"),
               alt.Tooltip("hi:Q", title="95% high", format=".2f"),
               alt.Tooltip("n_units:Q", title="units (characters)"),
               alt.Tooltip("units:N", title="which"),
               alt.Tooltip("n_pairs:Q", title="placebo pairs"),
               alt.Tooltip("runs_before:Q", title="runs, before block", format=","),
               alt.Tooltip("runs_after:Q", title="runs, after block", format=","),
               alt.Tooltip("source:N", title="table")]
    base = alt.Chart(df).encode(y=y, color=color, tooltip=tooltip)
    bars = base.mark_rule(strokeWidth=2).encode(
        x=alt.X("lo:Q", title="placebo τ: spread of unchanged cards' shifts (pp of pick rate)"),
        x2="hi:Q")
    pts = base.mark_point(filled=True, opacity=1).encode(
        x="tau:Q", size=alt.Size("level:N", scale=alt.Scale(
            domain=["boundary", "character unit"], range=[90, 30]), title="Level"),
        shape=alt.Shape("level:N", scale=alt.Scale(domain=["boundary", "character unit"],
                                                   range=["circle", "diamond"]),
                        title="Level"))
    return (_zero("x") + bars + pts).properties(title=title, height=alt.Step(20))


def dose_cal(points, lines, title):
    """Dose-response with calibrated error bars (±2 SE) and points sized by their weight
    1 / (SE² + τ²). Colour = patch; shape = patch and whether the tweak is on the fitted
    line (filled) or off it (open: mixed direction, upgrade only).
    points: label, x, y, y_lo, y_hi, patch, on_line, kind, weight."""
    groups = [g for g in ["first", "second", "all tweaks"]
              if g in set(points.patch) | set(lines.patch)]
    names = {"first": "MP1", "second": "MP2", "all tweaks": "all tweaks (one line)"}
    colors = {**PATCH_COLOR, "all tweaks": NO_DIRECTION}
    color = alt.Color("pname:N", title="Patch (colour)",
                      legend=alt.Legend(symbolOpacity=1, symbolType="square"),
                      scale=alt.Scale(domain=[names[g] for g in groups],
                                      range=[colors[g] for g in groups]))
    points = points.assign(
        pname=points.patch.map(names),
        point=points.patch.map(names) + np.where(points.on_line, ", on the line (filled)",
                                                 ", off the line (open)"))
    lines = lines.assign(pname=lines.patch.map(names))
    pdom, prange = [], []
    for g in [g for g in ["first", "second"] if g in set(points.patch)]:
        for on, lab in [(True, ", on the line (filled)"), (False, ", off the line (open)")]:
            pdom.append(names[g] + lab)
            prange.append((SOLID if on else RING)[PATCH_SHAPE[g]])
    shape = alt.Shape("point:N", title="Point", scale=alt.Scale(domain=pdom, range=prange),
                      legend=alt.Legend(labelLimit=260))
    x = alt.X("x:Q", title="size of change: direction × ln(new / old), unitless")
    size = alt.Size("weight:Q", title="weight 1/(SE² + τ²)", scale=alt.Scale(range=[20, 260]))
    tooltip = [alt.Tooltip("label:N", title="card"), alt.Tooltip("kind:N", title="tweak"),
               alt.Tooltip("x:Q", title="size of change", format="+.3f"),
               alt.Tooltip("y:Q", title="effect (log-odds)", format="+.3f"),
               alt.Tooltip("se:Q", title="chosen SE (log-odds)", format=".3f"),
               alt.Tooltip("weight:Q", title="weight", format=".1f")]
    base = alt.Chart(points)
    bars = base.mark_rule(strokeWidth=1.5, opacity=0.45).encode(
        x=x, y=alt.Y("y_lo:Q", title="effect on pick rate, weeks 0-3 (log-odds)"),
        y2="y_hi:Q", color=color)
    pts = base.mark_point(filled=True, opacity=0.9).encode(
        x=x, y="y:Q", color=color, shape=shape, size=size, tooltip=tooltip)
    fitted = alt.Chart(lines).mark_line(strokeWidth=2).encode(
        x="x:Q", y="y:Q", color=color, detail="patch:N")
    return alt.layer(_zero("x"), _zero("y"), fitted, bars, pts).properties(
        title=title, height=460)


def _label_mask(x, y, text, lim, width, height, dx=7, dy=-7, char_px=5.6, line_px=12):
    """Which point labels to draw so that no label overlaps another label or another
    point: greedy, outermost points first. Pixel sizes are estimates at fontSize 10."""
    px, py = width / (2 * lim), height / (2 * lim)
    r = 6                                             # half a marker, px
    dots = [((xi + lim) * px, (lim - yi) * py) for xi, yi in zip(x, y)]
    boxes, keep = [], np.zeros(len(x), bool)
    order = np.argsort(-(np.abs(np.asarray(x)) + np.abs(np.asarray(y))))
    for i in order:
        x0 = (x[i] + lim) * px + dx
        y0 = (lim - y[i]) * py + dy - line_px / 2
        b = (x0, y0, x0 + char_px * len(text[i]), y0 + line_px)
        if b[2] > width + 40:                         # would run past the plot: skip
            continue
        hits_dot = any(b[0] - r < cx < b[2] + r and b[1] - r < cy < b[3] + r
                       for j, (cx, cy) in enumerate(dots) if j != i)
        if not hits_dot and all(b[2] < o[0] or b[0] > o[2] or b[3] < o[1] or b[1] > o[3]
                                for o in boxes):
            boxes.append(b)
            keep[i] = True
    return keep


def beta_stable(df, line, title, show_points=True):
    """Stable weeks 0-3 effect (y) against the beta-window effect (x), pp, ±2 SE on both
    axes; dotted y = x; solid York line when given. Points are labelled where the labels
    don't collide (hover for the rest). show_points=False draws only the lines (for a line
    fitted to points that aren't in a table). df: card, group, x, y, sx, sy, window.
    line: DataFrame x, y (the York line) or None."""
    groups = [g for g in GROUP_COLOR if g in set(df.group)]
    color = alt.Color("group:N", title="Patch", legend=alt.Legend(symbolOpacity=1),
                      scale=alt.Scale(domain=groups, range=[GROUP_COLOR[g] for g in groups]))
    shape = alt.Shape("group:N", title="Patch",
                      scale=alt.Scale(domain=groups, range=[GROUP_SHAPE[g] for g in groups]))
    df = df.assign(x_lo=df.x - 2 * df.sx, x_hi=df.x + 2 * df.sx,
                   y_lo=df.y - 2 * df.sy, y_hi=df.y + 2 * df.sy)
    lim = nice_limit(float(np.nanmax(np.abs(np.r_[df.x_lo, df.x_hi, df.y_lo, df.y_hi]))) * 1.02)
    w, h = 560, 520
    df = df.assign(text=np.where(_label_mask(df.x.values, df.y.values, df.card.values, lim,
                                             w, h), df.card, ""))
    dom = alt.Scale(domain=[-lim, lim], nice=False)
    x = alt.X("x:Q", title="effect on the beta branch, beta window (pp)", scale=dom,
              axis=alt.Axis(labelFlush=False))
    y = alt.Y("y:Q", title="effect on stable, weeks 0-3 (pp)", scale=dom)
    tooltip = [alt.Tooltip("card:N"), alt.Tooltip("group:N", title="patch"),
               alt.Tooltip("window:N", title="beta window"),
               alt.Tooltip("x:Q", title="beta (pp)", format="+.2f"),
               alt.Tooltip("sx:Q", title="beta SE (pp)", format=".2f"),
               alt.Tooltip("y:Q", title="stable (pp)", format="+.2f"),
               alt.Tooltip("sy:Q", title="stable SE (pp)", format=".2f")]
    base = alt.Chart(df)
    xbar = base.mark_rule(opacity=0.5).encode(x=alt.X("x_lo:Q", scale=dom), x2="x_hi:Q",
                                               y="y:Q", color=color)
    ybar = base.mark_rule(opacity=0.5).encode(x="x:Q", y=alt.Y("y_lo:Q", scale=dom),
                                               y2="y_hi:Q", color=color)
    pts = base.mark_point(filled=True, size=80, opacity=1).encode(
        x=x, y=y, color=color, shape=shape, tooltip=tooltip)
    text = base.mark_text(align="left", dx=7, dy=-7, fontSize=10, color="#333333").encode(
        x="x:Q", y="y:Q", text="text:N")
    diag = alt.Chart(pd.DataFrame({"x": [-lim, lim], "y": [-lim, lim]})).mark_line(
        strokeDash=[2, 3], color=NO_DIRECTION).encode(x=x, y=y)
    layers = [_zero("x"), _zero("y"), diag]
    if line is not None:
        layers.append(alt.Chart(line).mark_line(color=TREATED, strokeWidth=2, clip=True)
                      .encode(x=x, y=y))
    if show_points:
        layers += [xbar, ybar, pts, text]
    return alt.layer(*layers).properties(title=title, height=h, width=w)


def ascension(df, levels, title):
    """Stacked offer share by ascension band (or level) per block. df: bar, what, share,
    offers, order, branch."""
    if levels:
        dom = [f"A{i}" for i in range(11)]
        color = alt.Color("what:N", title="Ascension", sort=dom,
                          scale=alt.Scale(domain=dom, scheme="viridis"))
    else:
        dom = list(BAND_COLOR)
        color = alt.Color("what:N", title="Ascension band", sort=dom,
                          scale=alt.Scale(domain=dom, range=[BAND_COLOR[b] for b in dom]))
    return alt.Chart(df).mark_bar().encode(
        y=alt.Y("bar:N", title=None, sort=list(dict.fromkeys(df.bar)),
                axis=alt.Axis(labelLimit=320)),
        x=alt.X("share:Q", title="share of the block's offers", stack="normalize",
                axis=alt.Axis(format="%")),
        color=color, order=alt.Order("order:Q"),
        tooltip=[alt.Tooltip("bar:N", title="block"), alt.Tooltip("what:N", title="ascension"),
                 alt.Tooltip("share:Q", title="share", format=".1%"),
                 alt.Tooltip("offers:Q", title="offers", format=",")]).properties(
        title=title, height=alt.Step(22))


def weekly_summary(df, title):
    """Median toward-change gap by week, one line per patch; weeks beyond 3 drawn lighter
    and marked as outside the primary horizon. df: week, median_toward_pp, tweaks,
    patch, patch_name."""
    color, shape = _patch_scales(df.patch)
    legend = alt.Legend(labelExpr="datum.label == 'first' ? 'MP1' : 'MP2'")
    color = alt.Color("patch:N", title="Patch", scale=color, legend=legend)
    x = alt.X("week:Q", title="weeks from the release (week 0 = release week)",
              axis=alt.Axis(tickMinStep=1))
    tooltip = [alt.Tooltip("patch_name:N", title="patch"), alt.Tooltip("week:Q"),
               alt.Tooltip("median_toward_pp:Q", title="median toward change (pp)",
                           format="+.2f"),
               alt.Tooltip("tweaks:Q", title="tweaks in this week"),
               alt.Tooltip("horizon:N")]
    shade = alt.Chart(pd.DataFrame({"x": [3.5], "x2": [float(df.week.max()) + 0.5]})).mark_rect(
        color="#eeeeee").encode(x="x:Q", x2="x2:Q")
    label = alt.Chart(pd.DataFrame({"x": [3.6], "t": ["beyond week 3: outside the primary "
                                                      "horizon"]})).mark_text(
        align="left", baseline="top", dy=4, color="#555555").encode(
        x="x:Q", y=alt.value(0), text="t:N")
    base = alt.Chart(df).encode(x=x, color=color, tooltip=tooltip)
    line = base.mark_line(strokeWidth=2).encode(y=alt.Y(
        "median_toward_pp:Q", title="median gap vs. week −1, toward the change (pp)"))
    pts = base.mark_point(filled=True, size=60, opacity=1).encode(
        y="median_toward_pp:Q", shape=alt.Shape("patch:N", scale=shape, legend=legend))
    return alt.layer(shade, label, _zero("y"), line, pts).properties(title=title, height=320)


def bands(df, title):
    """One tweak's band effects (pp) with ±2 SE. df: band, beta, lo, hi, which."""
    color = alt.Color("which:N", title="SE",
                      scale=alt.Scale(domain=["clustered", "calibrated (band placebos)"],
                                      range=[CONTROLS, TREATED]))
    x = alt.X("band:N", sort=list(BAND_COLOR), title="ascension band",
              axis=alt.Axis(labelAngle=0))
    base = alt.Chart(df).encode(x=x, color=color, xOffset="which:N",
                                tooltip=[alt.Tooltip("band:N"), alt.Tooltip("which:N"),
                                         alt.Tooltip("beta:Q", title="effect (pp)",
                                                     format="+.2f"),
                                         alt.Tooltip("lo:Q", format="+.2f"),
                                         alt.Tooltip("hi:Q", format="+.2f")])
    return alt.layer(
        _zero("y"),
        base.mark_rule(strokeWidth=2).encode(y=alt.Y("lo:Q", title="effect in the band (pp)"),
                                             y2="hi:Q"),
        base.mark_point(filled=True, size=60, opacity=1).encode(y="beta:Q")).properties(
        title=title, height=260)


# --------------------------------------------------- unchanged cards that moved (section X)

# Okabe-Ito blue / orange / reddish purple, each with its own marker shape. Every pair is
# 8 or more apart (OKLab ΔE × 100) under protan, deutan and tritan simulation (Machado
# 2009) and 21 or more with normal vision; pairs below the cut are light grey.
RARITY_COLOR = {"Common": "#0072B2", "Uncommon": "#E69F00", "Rare": "#CC79A7"}
RARITY_SHAPE = {"Common": "circle", "Uncommon": "square", "Rare": "diamond"}
BELOW_CUT = "#BBBBBB"


def forest_placebo(df, title, lim, x_title, cut_label, width=640):
    """One row per placebo pair, grouped by character (one panel each, stacked, x shared):
    the raw effect beta_pp (pp) with ± 2 of the chosen SE (lo, hi). Pairs that pass the cut
    are coloured and shaped by rarity; the rest (when shown) are grey. Bars beyond ±lim are
    clipped at the axis and marked off-scale with their true end.
    df: card, character, rarity, beta_pp, lo, hi, passes, plus the tooltip columns."""
    below = f"below the cut ({cut_label})"
    df = df.assign(key=np.where(df.passes, df.rarity, below),
                   lo_c=df.lo.clip(-lim, lim), hi_c=df.hi.clip(-lim, lim),
                   pt_c=df.beta_pp.clip(-lim, lim))
    keys = list(RARITY_COLOR) + ([below] if (~df.passes).any() else [])
    color = alt.Color("key:N", title="Rarity",
                      scale=alt.Scale(domain=keys, range=[RARITY_COLOR.get(k, BELOW_CUT)
                                                          for k in keys]),
                      legend=alt.Legend(symbolOpacity=1, labelLimit=260))
    shape = alt.Shape("rarity:N", title="Rarity (shape)",
                      scale=alt.Scale(domain=list(RARITY_SHAPE),
                                      range=list(RARITY_SHAPE.values())))
    xs = alt.Scale(domain=[-lim, lim], nice=False)
    tooltip = [alt.Tooltip("card:N"), alt.Tooltip("character:N"),
               alt.Tooltip("rarity:N"), alt.Tooltip("fit_on:N", title="fit on"),
               alt.Tooltip("n_treated_offers:Q", title="offers of the card", format=","),
               alt.Tooltip("bin_offers:Q", title="offer bin (1 = fewest, 6 = most)"),
               alt.Tooltip("beta_pp:Q", title="effect (pp)", format="+.2f"),
               alt.Tooltip("se_raw:Q", title="SE raw clustered (pp)", format=".2f"),
               alt.Tooltip("se_mult:Q", title="SE calibrated mult. (pp)", format=".2f"),
               alt.Tooltip("se_add:Q", title="SE calibrated add. (pp)", format=".2f"),
               alt.Tooltip("z:Q", title="z raw", format="+.2f"),
               alt.Tooltip("z_mult:Q", title="z calibrated mult.", format="+.2f"),
               alt.Tooltip("z_add_all:Q", title="z calibrated add.", format="+.2f"),
               alt.Tooltip("tau_all:Q", title="τ (pp)", format=".2f")]
    panels = []
    chars = sorted(df.character.unique())
    for i, ch in enumerate(chars):
        d = df[df.character == ch].sort_values("beta_pp")
        y = alt.Y("card:N", sort=d.card.tolist(), title=None, axis=alt.Axis(labelLimit=220))
        last = i == len(chars) - 1
        xa = alt.X("lo_c:Q", scale=xs, title=x_title if last else None,
                   axis=alt.Axis(labels=True, titleFontWeight="normal"))
        base = alt.Chart(d).encode(y=y, color=color, tooltip=tooltip,
                                   opacity=alt.condition("datum.passes", alt.value(1),
                                                         alt.value(0.55)))
        layers = [_zero("x"),
                  base.mark_rule(strokeWidth=2).encode(x=xa, x2="hi_c:Q"),
                  base.mark_point(filled=True, size=60).encode(x="pt_c:Q", shape=shape)]
        off = _offscale(d, "lo", "hi", "beta_pp", lim)
        if len(off):
            off = off.assign(note=[f"off-scale: to {v:+.0f}" for v in off.true_end])
            ob = alt.Chart(off).encode(y=y, x=alt.X("pos:Q", scale=xs), color=color)
            layers += [
                ob.transform_filter(f"datum.side == '{side}'").mark_point(
                    shape=f"triangle-{arrow}", filled=True, size=80, opacity=1)
                for side, arrow in [("high", "right"), ("low", "left")]] + [
                ob.transform_filter("datum.side == 'high'").mark_text(
                    align="right", dx=-9, dy=-7, fontSize=10, color="#333333").encode(
                    text="note:N"),
                ob.transform_filter("datum.side == 'low'").mark_text(
                    align="left", dx=9, dy=-7, fontSize=10, color="#333333").encode(
                    text="note:N")]
        panels.append(alt.layer(*layers).properties(
            title=alt.Title(ch, anchor="start", fontSize=12), width=width,
            height=alt.Step(16)))
    return alt.vconcat(*panels, spacing=14).resolve_scale(
        x="shared", color="shared", shape="shared").properties(
        title=alt.Title(title, anchor="start"))


# ----------------------------------------------------------- jump or trend (triage AA)

CHARACTER_COLOR = {"Defect": "#0072B2", "Ironclad": "#D55E00", "Necrobinder": "#009E73",
                   "Regent": "#E69F00", "Silent": "#CC79A7"}
FIT_LINE = "#000000"


def jump_trend_strip(df, default_id, title):
    """Every placebo pair as a dot on the raw-z axis, one row per patch × character (colour
    repeats the row's character, so colour is never the only cue). A click selects a pair
    (selection "pair", field pair_id; default_id selected at first). df: pair_id, row,
    character, card, patch_name, z, beta_pp, d, trend_pp; optional T_step_scaled,
    T_trend_scaled, T_fade_scaled (triage AB) go in the hover."""
    sel = alt.selection_point(name="pair", fields=["pair_id"], on="click",
                              value=[{"pair_id": default_id}])
    rank = df.groupby("row").cumcount()
    df = df.assign(jitter=((rank * 0.618034) % 1.0) - 0.5)       # deterministic spread
    chars = [c for c in CHARACTER_COLOR if c in set(df.character)]
    color = alt.Color("character:N", title="Character",
                      scale=alt.Scale(domain=chars, range=[CHARACTER_COLOR[c] for c in chars]))
    lim = nice_limit(float(np.nanmax(np.abs(df.z))) * 1.02) if len(df) else 1.0
    tooltip = [alt.Tooltip("card:N"), alt.Tooltip("character:N"),
               alt.Tooltip("patch_name:N", title="patch"),
               alt.Tooltip("z:Q", title="z (raw)", format="+.2f"),
               alt.Tooltip("beta_pp:Q", title="beta (pp)", format="+.2f"),
               alt.Tooltip("d:Q", title="step d (pp)", format="+.2f"),
               alt.Tooltip("trend_pp:Q", title="trend s × Δ (pp)", format="+.2f")]
    tooltip += [alt.Tooltip(f"{t}_scaled:Q", title=f"{t} (scaled χ² drop)", format=".1f")
                for t in ("T_step", "T_trend", "T_fade") if f"{t}_scaled" in df]
    pts = alt.Chart(df).mark_point(filled=True, opacity=0.85).encode(
        x=alt.X("z:Q", title="placebo z, raw (clustered SE), weeks 0-3",
                scale=alt.Scale(domain=[-lim, lim], nice=False)),
        y=alt.Y("row:N", title=None, sort=sorted(df.row.unique())),
        yOffset=alt.YOffset("jitter:Q", scale=alt.Scale(domain=[-0.9, 0.9])),
        color=color,
        size=alt.condition(sel, alt.value(170), alt.value(36)),
        stroke=alt.condition(sel, alt.value("#000000"), alt.value(None)),
        strokeWidth=alt.condition(sel, alt.value(2), alt.value(0)),
        tooltip=tooltip).add_params(sel)
    return alt.layer(_zero("x"), pts).properties(title=title,
                                                  height=34 * df.row.nunique() + 40)


def jump_trend_weekly(cells, line, title):
    """weekly()'s chart (gap to controls by week, 95% clustered intervals, dashed line at the
    release) with the pair's fitted broken line on top: one segment before the release and
    one from week 0. line: week, fit_pp, side and optionally model (one line per model, solid
    for AA's line + step, dashed for AB's two slopes + step; the dash, not colour, tells them
    apart)."""
    if line is None or not len(line):
        return weekly(cells, title)
    lim = nice_limit(robust_limit(cells.lo_pp, cells.hi_pp, cells.coef_pp))
    if "model" not in line or line.model.isna().all():
        line = line.assign(model="line + step (AA)")
    ln = line.assign(week_x=line.week.astype(float), fit_c=line.fit_pp.clip(-lim, lim),
                     seg=line.model.astype(str) + " " + line.side.astype(str))
    models = list(dict.fromkeys(ln.model))
    dash = alt.StrokeDash("model:N", title="Fitted line",
                          scale=alt.Scale(domain=models, range=[[1, 0], [6, 4]][:len(models)]),
                          legend=alt.Legend(orient="bottom") if len(models) > 1 else None)
    fit = alt.Chart(ln).mark_line(color=FIT_LINE, strokeWidth=1.5, opacity=0.8).encode(
        x="week_x:Q", y=alt.Y("fit_c:Q", scale=alt.Scale(domain=[-lim, lim], nice=False)),
        detail="seg:N", strokeDash=dash,
        tooltip=[alt.Tooltip("week:Q"), alt.Tooltip("model:N", title="fit"),
                 alt.Tooltip("fit_pp:Q", title="fitted line (pp)", format="+.2f")])
    return weekly(cells, title, extra=(fit,))
