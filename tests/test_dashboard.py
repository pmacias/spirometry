"""The dashboard (section W): the gate, every page on the real committed tables and on
results_sample/, the seal on builds after v0.107.1, privacy, and the quoted readings.

Streamlit's AppTest can't switch to st.navigation pages defined as functions, so each page
function in dashboard/views.py is run on its own (a two-line script that imports views and
calls it). Skipped without the dashboard extra."""
import importlib
import pathlib
import sys

import pytest

pytest.importorskip("streamlit")
pytest.importorskip("altair")
from streamlit.testing.v1 import AppTest  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[1]
DASH = ROOT / "dashboard"
APP = DASH / "app.py"
sys.path.insert(0, str(DASH))
import diag_data as dd  # noqa: E402
import views  # noqa: E402

PAGES = [u for _, _, u in views.PAGES]
USES_RESULTS = {"scorecard", "placebo", "dose-response", "weekly", "card", "anticipation",
                "about"}


@pytest.fixture
def app_env(monkeypatch):
    monkeypatch.syspath_prepend(str(DASH))
    # Streamlit's script runner replaces __main__ with the app and leaves it there; undo that,
    # or spawned workers in later tests (test_runs.py) re-run the app and can't import charts.
    monkeypatch.setitem(sys.modules, "__main__", sys.modules["__main__"])
    return monkeypatch


def run_page(url):
    script = ("import views\n"
              f"dict((u, f) for f, _, u in views.PAGES)[{url!r}]()\n")
    return AppTest.from_string(script, default_timeout=120).run()


# ---------------------------------------------------------------------------- gate

def test_gate_reproduces_quoted_numbers():
    g = dd.gate()
    names = {r["check"] for r in g}
    assert len(g) == 9, names
    bad = [r for r in g if not r["ok"]]
    assert not bad, bad


# ----------------------------------------------------------------------- pages

@pytest.mark.parametrize("url", PAGES)
def test_page_renders_on_real_tables(app_env, url):
    at = run_page(url)
    assert not at.exception, [e.value for e in at.exception]
    assert at.title, "page has no title"
    assert not any("SAMPLE DATA" in w.value for w in at.warning)
    assert not any("is missing" in w.value for w in at.warning)


@pytest.mark.parametrize("url", sorted(USES_RESULTS))
def test_page_renders_on_sample(app_env, tmp_path, url):
    # data.load() reads results/ when it holds an export, so point that at an empty folder.
    app_env.setattr(importlib.import_module("data"), "RESULTS", tmp_path)
    at = run_page(url)
    assert not at.exception, [e.value for e in at.exception]
    assert any("SAMPLE DATA" in w.value for w in at.warning)


def test_app_landing_page_on_sample(app_env, tmp_path):
    app_env.setattr(importlib.import_module("data"), "RESULTS", tmp_path)
    at = AppTest.from_file(str(APP), default_timeout=120).run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.title[0].value == "Patch scorecard"
    assert any("results_sample" in c.value for c in at.sidebar.caption)


def test_missing_table_disables_page(app_env, tmp_path):
    app_env.setitem(dd.TABLES, "v_ascension", tmp_path / "nope.csv")
    at = run_page("ascension")
    assert not at.exception
    assert any("v_ascension" in w.value or "nope.csv" in w.value for w in at.warning)


# ------------------------------------------------------------------ seal, privacy

def _frames():
    out = {n: dd.load(n) for n in dd.TABLES if dd.available(n)}
    out["shake_rows"] = dd.shake_rows(with_units=True)
    out["ascension"] = dd.ascension_shares(levels=True)
    out["bp_table"] = dd.bp_table()
    if dd.available("aa_fits") and dd.available("aa_weekly"):
        jt = dd.jump_trend_pairs(include_fake=True)
        out["jump or trend pairs"] = jt
        out["jump or trend weekly"] = dd.jump_trend_weekly(dd.default_pair(jt))[0]
    for interval in dd.INTERVALS:
        out[f"beta_vs_stable {interval}"] = dd.beta_vs_stable(interval, include_cross=True)
        s = dd.placebo_offenders(interval, 2.0)
        out[f"offenders {interval}"] = s
        out[f"offenders by character {interval}"] = dd.offenders_by_character(s)
        out[f"offenders by rarity {interval}"] = dd.offenders_by_cell(s, "rarity")
        out[f"offenders by bin {interval}"] = dd.offenders_by_cell(s, "bin_offers")
        out[f"repeat offenders {interval}"] = dd.repeat_offenders(s)
    return out


def test_no_sealed_build_in_any_loaded_frame():
    for name, df in _frames().items():
        assert not dd.sealed_rows(df).any(), name
        dd.assert_open_frame(df, name)
    # the seal actually bites where the raw tables hold sealed builds
    assert dd.sealed_dropped("r_unit_tau") > 0


def test_sealed_rows_are_dropped():
    import pandas as pd
    df = pd.DataFrame({"boundary": ["v0.104.0 -> v0.105.0", "v0.107.0 -> v0.108.0"],
                       "x": [1, 2]})
    assert dd.sealed_rows(df).tolist() == [False, True]


def test_privacy_no_identifier_columns():
    for name, df in _frames().items():
        bad = [c for c in df.columns if dd.PRIVACY.search(str(c))]
        assert not bad, (name, bad)


# ------------------------------------------------------------------ docs, naming

def test_quotes_are_verbatim():
    for key, (doc, *_ , text) in views.QUOTES.items():
        assert dd.quoted(text, dd.ROOT / ("triage/TRIAGE.md" if doc == "TRIAGE.md" else doc)), key


def test_naming():
    assert dd.boundary_name("v0.104.0 -> v0.105.0 (+v0.105.1)") == "BP5 → BP6"
    assert dd.boundary_name("v0.99.1 -> v0.100.0") == "v0.99.1 → BP1"
    assert dd.boundary_name("v0.103.2 -> v0.103.3") == "MP1 → v0.103.3"
    assert [dd.patch_name(p) for p in ["first", "second"]] == ["MP1", "MP2"]
    t = dd.naming_table().set_index("name")
    assert t.loc["MP1", "date"] == "2026-04-16" and t.loc["MP2", "date"] == "2026-06-18"
    assert t.loc["BP8", "date"] == "2026-06-04"


# ------------------------------------------------------------- chart QA (section W)

def _marks(spec):
    """Every mark type in a chart spec (layers and concats flattened)."""
    out = []
    if isinstance(spec, dict):
        m = spec.get("mark")
        if m is not None:
            out.append(m if isinstance(m, str) else m.get("type"))
        for k in ("layer", "vconcat", "hconcat"):
            for s in spec.get(k, []):
                out += _marks(s)
    return out


def test_scorecard_axis_is_clipped_and_serpent_form_marked():
    import charts
    import data
    eff = dd.weeks03(data.load()["pick_rate_did"], "calibrated multiplicative")
    lim = charts.robust_limit(eff.toward_lo, eff.toward_hi, eff.toward_pp)
    serpent = eff[eff.card_id == "SERPENT_FORM"].iloc[0]
    assert serpent.toward_hi > lim and serpent.toward_lo < -lim
    others = eff[eff.card_id != "SERPENT_FORM"]
    assert (others.toward_pp.abs() <= lim).all()
    g = eff[eff.patch == serpent.patch]
    spec = charts.forest_signed(g, "t", [-lim, lim], ["a", "b"]).to_dict()
    assert "off-scale: to" in str(spec)
    assert "clear (|z| > 2)" in str(spec) and "not clear" in str(spec)   # legend entries


def test_beta_vs_stable_lines():
    import charts
    v = dd.beta_vs_stable("calibrated multiplicative")
    line = __import__("pandas").DataFrame({"x": [-1, 1], "y": [-1, 1]})
    with_pts = _marks(charts.beta_stable(v, line, "t").to_dict())
    no_pts = _marks(charts.beta_stable(v, line, "t", show_points=False).to_dict())
    assert "point" in with_pts and "point" not in no_pts and "text" not in no_pts


def test_beta_vs_stable_page_modes(app_env):
    at = AppTest.from_string("import views\nviews.beta_vs_stable()\n",
                             default_timeout=120).run()
    at.radio(key="bvs_interval").set_value("raw clustered").run()
    assert not at.exception
    assert not any("York slope" in m.value for m in at.markdown)
    assert any("No York line with raw clustered" in c.value for c in at.caption)
    at.radio(key="bvs_interval").set_value("calibrated multiplicative").run()
    at.selectbox(key="bvs_set").set_value(
        "stable reweighted to beta's ascension mix (18)").run()
    assert any("Points hidden" in c.value for c in at.caption)


# ------------------------------------------------ unchanged cards that moved (section X)

def test_offenders_gate():
    g = dd.offenders_gate()
    assert len(g) == 9, [r["check"] for r in g]
    bad = [r for r in g if not r["ok"]]
    assert not bad, bad


def test_offenders_counts_and_identities():
    s = dd.load("s_placebo_z")
    assert s.pseudo_card.notna().all()          # the Defect card named NULL stays a card
    assert (s.pseudo_card == "NULL").sum() == 1
    for interval, col in [("raw clustered", "z"), ("calibrated multiplicative", "z_mult"),
                          ("calibrated additive", "z_add_all")]:
        o = dd.placebo_offenders(interval, 4.0)
        assert (o.z_sel - o[col]).abs().max() < 1e-9, interval   # bars match the table's z
        assert ((o.lo > 0) | (o.hi < 0)).eq(o.z_sel.abs() > 2).all()
    raw = dd.placebo_offenders("raw clustered", 4.0)
    assert raw.groupby("patch").passes.sum().to_dict() == {"first": 70, "second": 43}
    n, r = dd.cross_patch_corr(raw)
    assert n == 95 and f"{r:+.2f}" == "+0.62"
    rep = dd.repeat_offenders(raw)
    assert len(rep) == 12 and "Pillar of Creation" in set(rep.card)


@pytest.mark.parametrize("interval", dd.INTERVALS)
@pytest.mark.parametrize("cut", list(dd.OFFENDER_CUTS))
def test_offenders_page_settings(app_env, interval, cut):
    at = AppTest.from_string("import views\nviews.offenders()\n", default_timeout=120).run()
    at.radio(key="off_interval").set_value(interval).run()
    at.radio(key="off_cut").set_value(cut).run()
    assert not at.exception, [e.value for e in at.exception]
    nothing = [m.value for m in at.markdown if "no unchanged card reaches" in m.value]
    if interval != "raw clustered" and cut == "|z| ≥ 4":
        assert len(nothing) == 2                           # one per patch
        assert any("expected to pass" in c.value for c in at.caption)
    if interval == "raw clustered":
        assert not nothing
        assert any("70 of 217" in m.value for m in at.markdown) or cut != "|z| ≥ 4"
    at.checkbox(key="off_all").set_value(True).run()
    assert not at.exception, [e.value for e in at.exception]


def test_offenders_chart_marks_rarity_and_offscale():
    import charts
    s = dd.placebo_offenders("raw clustered", 4.0)
    d = s[s.patch == "first"]
    spec = str(charts.forest_placebo(d, "t", 8.0, "x", "|z| ≥ 4").to_dict())
    assert "off-scale: to" in spec                        # Pillar of Creation runs past 8
    assert "below the cut" in spec and all(k in spec for k in charts.RARITY_COLOR)
    only = str(charts.forest_placebo(d[d.passes], "t", 30.0, "x", "|z| ≥ 4").to_dict())
    assert "below the cut" not in only and "off-scale" not in only


# ------------------------------------------------------------- jump or trend (AA)

def test_display_names():
    assert dd.display_name("PILLAR_OF_CREATION") == "Pillar of Creation"
    assert dd.display_name("MONARCHS_GAZE") == "Monarch's Gaze"          # from the patch notes
    assert dd.display_name("PARRY@v0.103.2/patch") == dd.display_name("PARRY")
    assert dd._fallback_name("DODGE_AND_ROLL") == "Dodge and Roll"         # fallback rule
    assert dd._fallback_name("OF_THE_DEEP") == "Of the Deep"               # first word kept


def test_jump_trend_tables_and_line():
    pairs = dd.jump_trend_pairs()
    assert set(pairs.patch) == {"first", "second"}
    assert pairs.groupby("patch").size().to_dict() == {"first": 217, "second": 246}
    assert "fake" in set(dd.jump_trend_pairs(include_fake=True).patch)
    pid = dd.default_pair(pairs)
    top = pairs[pairs.patch == "first"].z.abs().max()
    assert abs(pairs.set_index("pair_id").loc[pid].z) == top
    cells, line, fit = dd.jump_trend_weekly(pid)
    assert len(cells) and (cells.hi_pp >= cells.lo_pp).all()
    assert ((cells.hi_pp - cells.coef_pp) - 1.96 * cells.se_pp).abs().max() < 1e-9
    # the line jumps by d at the release and climbs s per week on each side
    b, a = line[line.side == "before"], line[line.side == "after"]
    w0 = fit.a + fit.d
    assert a.set_index("week").fit_pp.loc[0] == pytest.approx(w0)
    assert b.set_index("week").fit_pp.loc[-1] == pytest.approx(fit.a - fit.s)


def test_jump_trend_lss_line_and_drops():
    if not (dd.available("ab_fits") and dd.available("ab_tests")):
        pytest.skip("triage AB tables missing")
    pairs = dd.jump_trend_pairs(include_fake=True)
    assert pairs[dd.AB_TESTS].notna().all().all()                    # every pair has its drops
    assert (pairs[dd.AB_TESTS] >= 0).all().all()                     # nested fits: drops >= 0
    pid = dd.default_pair(pairs)
    _, line0, _ = dd.jump_trend_weekly(pid)
    assert set(line0.model) == {dd.AB_LINE_NAME["LS"]}
    _, line, _ = dd.jump_trend_weekly(pid, lss=True)
    q = dd.load("ab_fits")
    q = q[dd.pair_id(q) == pid].iloc[0]
    l2 = line[line.model == dd.AB_LINE_NAME["LSS"]].set_index("week").fit_pp
    # two slopes + step: a + s w before; a + d + (s + c) w from week 0
    assert l2.loc[-1] == pytest.approx(q.LSS_a - q.LSS_s)
    assert l2.loc[0] == pytest.approx(q.LSS_a + q.LSS_d)
    assert l2.loc[3] - l2.loc[0] == pytest.approx(3 * (q.LSS_s + q.LSS_c))


def test_jump_trend_page_lss_toggle(app_env):
    at = AppTest.from_string("import views\nviews.jump_trend()\n", default_timeout=120).run()
    assert not at.exception, [e.value for e in at.exception]
    if not (dd.available("ab_fits") and dd.available("ab_tests")):
        pytest.skip("triage AB tables missing")
    assert any("T_step" in m.value and "T_fade" in m.value for m in at.markdown)
    at.checkbox(key="jt_lss").set_value(True).run()
    assert not at.exception, [e.value for e in at.exception]


def test_jump_trend_page_fake_toggle(app_env):
    at = AppTest.from_string("import views\nviews.jump_trend()\n", default_timeout=120).run()
    assert not at.exception, [e.value for e in at.exception]
    assert any("Pillar of Creation" in h.value for h in at.subheader)     # default: top MP1 |z|
    at.checkbox(key="jt_fake").set_value(True).run()
    assert not at.exception, [e.value for e in at.exception]
