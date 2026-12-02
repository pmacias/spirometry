"""Save every dashboard chart as a PNG, for visual QA (TRIAGE.md section W).

For each page in dashboard/views.py, runs the page function outside Streamlit with its
widgets stubbed: a first pass with the defaults records every widget (radio, selectbox,
checkbox, toggle, slider) and its options, then the page is rerun for every combination of
them (sliders: min, default and max). Each chart the page passes to st.altair_chart is
rendered with vl-convert on the real committed tables (results/, else results_sample/, and
triage/out_final/) and saved to dashboard_snapshots/ (git-ignored). Identical charts are
saved once; index.csv lists every file with the settings that produced it.

    pip install -e ".[dashboard,dev]"            # vl-convert-python is a dev dependency
    python scripts/dashboard_snapshots.py        # from the repo root
    python scripts/dashboard_snapshots.py --pages scorecard beta-vs-stable --scale 1.5

Charts the app draws at full width ("stretch") get a fixed width here (--width), and the
ones it puts in columns a narrower one, so the PNGs are close to, not identical with, what
the browser shows (Streamlit's own Altair theme is not applied).
"""
import argparse
import contextlib
import csv
import hashlib
import itertools
import json
import logging
import pathlib
import re
import sys
import warnings

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "dashboard"))

logging.disable(logging.WARNING)       # Streamlit's bare-mode "no runtime / context" noise
import altair as alt  # noqa: E402
import streamlit as st  # noqa: E402
import vl_convert as vlc  # noqa: E402

import views  # noqa: E402

OUT = ROOT / "dashboard_snapshots"
WIDGETS = ["radio", "selectbox", "checkbox", "toggle", "slider"]
# Charts drawn inside st.columns: (page, chart title prefix) -> share of the page width.
COLUMN_SHARE = {("placebo", ""): 0.5, ("card", "Pick rate before"): 1 / 3,
                ("card", "Gap to unchanged"): 2 / 3}


class Stub:
    """Stands in for Streamlit's widgets and st.altair_chart while a page function runs.
    `chosen` maps a widget's key (or its label, if it has none) to the value to return;
    any other widget returns its default. Every widget seen is recorded in `seen`."""

    def __init__(self, chosen=None):
        self.chosen, self.seen, self.charts = dict(chosen or {}), {}, []

    def _ident(self, label, kw):
        return kw.get("key") or label

    def radio(self, label, options, index=0, **kw):
        return self._pick(label, list(options), index, kw)

    def selectbox(self, label, options, index=0, **kw):
        return self._pick(label, list(options), index, kw)

    def _pick(self, label, options, index, kw):
        k = self._ident(label, kw)
        self.seen.setdefault(k, options)
        return self.chosen.get(k, options[index] if options else None)

    def checkbox(self, label, value=False, **kw):
        k = self._ident(label, kw)
        self.seen.setdefault(k, [False, True])
        return self.chosen.get(k, value)

    toggle = checkbox

    def slider(self, label, min_value=0, max_value=100, value=None, step=None, **kw):
        k = self._ident(label, kw)
        value = min_value if value is None else value
        self.seen.setdefault(k, list(dict.fromkeys([min_value, value, max_value])))
        return self.chosen.get(k, value)

    def altair_chart(self, chart, width=None, **kw):
        self.charts.append((chart, width or "content"))


@contextlib.contextmanager
def stubbed(stub):
    saved = {n: getattr(st, n) for n in WIDGETS + ["altair_chart"]}
    try:
        for n in saved:
            setattr(st, n, getattr(stub, n))
        yield stub
    finally:
        for n, f in saved.items():
            setattr(st, n, f)


def run_page(fn, chosen=None):
    with stubbed(Stub(chosen)) as s:
        fn()
    return s


def combos(seen):
    keys = list(seen)
    for values in itertools.product(*(seen[k] for k in keys)):
        yield dict(zip(keys, values))


def _title(chart):
    t = getattr(chart, "title", alt.Undefined)
    if t is alt.Undefined and hasattr(chart, "vconcat"):
        t = getattr(chart.vconcat[0], "title", alt.Undefined)
    return "" if t is alt.Undefined else str(getattr(t, "text", t))


def sized(chart, width, url, page_width):
    """The chart with a fixed width when the app stretches it (or it has none)."""
    if width != "stretch":
        return chart
    title = _title(chart)
    share = next((v for (u, pre), v in COLUMN_SHARE.items()
                  if u == url and title.startswith(pre)), 1.0)
    w = int(page_width * share) - 40
    if hasattr(chart, "vconcat"):
        chart = chart.copy()
        chart.vconcat = [c.properties(width=w) for c in chart.vconcat]
        return chart
    if getattr(chart, "width", alt.Undefined) is alt.Undefined:
        return chart.properties(width=w)
    return chart


def slug(v):
    s = re.sub(r"[^A-Za-z0-9]+", "-", str(v)).strip("-").lower()
    return s[:40] or "x"


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--out", default=str(OUT))
    p.add_argument("--pages", nargs="*", help="url paths (default: every page)")
    p.add_argument("--width", type=int, default=1000, help="px for full-width charts")
    p.add_argument("--scale", type=float, default=1.0, help="PNG scale factor")
    a = p.parse_args()
    out = pathlib.Path(a.out)
    out.mkdir(exist_ok=True)
    urls = [u for _, _, u in views.PAGES if not a.pages or u in a.pages]
    # Old PNGs of the pages being redrawn are removed only in dashboard_snapshots/ itself;
    # any other --out folder is written into and never cleaned.
    if out.resolve() == OUT.resolve():
        for f in OUT.glob("*.png"):
            if f.name.split("__")[0] in urls:
                f.unlink()
    warnings.filterwarnings("ignore")

    rows, seen_specs = [], {}
    for fn, title, url in views.PAGES:
        if a.pages and url not in a.pages:
            continue
        widgets = run_page(fn).seen
        n_before = len(rows)
        for chosen in combos(widgets):
            for i, (chart, width) in enumerate(run_page(fn, chosen).charts):
                spec = sized(chart, width, url, a.width).to_dict()
                h = hashlib.sha1(json.dumps(spec, sort_keys=True, default=str)
                                 .encode()).hexdigest()[:10]
                settings = json.dumps(chosen, default=str, ensure_ascii=False)
                if h in seen_specs:
                    rows.append([seen_specs[h], url, i, settings, "duplicate"])
                    continue
                name = "__".join([url, f"c{i}"] + [slug(v) for v in chosen.values()]) or url
                name = f"{name}__{h}.png"
                (out / name).write_bytes(vlc.vegalite_to_png(spec, scale=a.scale))
                seen_specs[h] = name
                rows.append([name, url, i, settings, "saved"])
        saved = sum(r[4] == "saved" for r in rows[n_before:])
        print(f"{title}: {len(list(combos(widgets)))} settings, {saved} PNGs")
    index = out / "index.csv"
    kept = []                                     # other pages' rows from an earlier run
    if index.exists():
        with open(index, newline="") as f:
            kept = [r for r in list(csv.reader(f))[1:] if r and r[1] not in urls]
    with open(index, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["file", "page", "chart", "settings", "status"])
        w.writerows(kept + rows)
    print(f"{sum(r[4] == 'saved' for r in rows)} PNGs in {out}/ (index.csv lists settings)")


if __name__ == "__main__":
    main()
