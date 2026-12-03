"""notebooks/07_error_bars.ipynb (TRIAGE.md section Y): the gate on the helpers it calls,
and the committed notebook's hygiene (no outputs, no absolute paths, code cells unchanged
since pass 1, house-style headings)."""
import hashlib
import json
import pathlib
import re
import sys

import numpy as np
import pytest

pytest.importorskip("streamlit")
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "dashboard"))
import diag_data as dd  # noqa: E402
import error_bars as eb  # noqa: E402

NB = ROOT / "notebooks" / "07_error_bars.ipynb"
NEED = [dd.TABLES["pick_rate_did"], dd.TABLES["q_tau"], dd.TABLES["s_placebo_z"], eb.G3, eb.G4]
tables = pytest.mark.skipif(not all(p.exists() for p in NEED),
                            reason="committed results/ or triage/out_final/ tables missing")


@tables
def test_gate_reproduces_the_printed_numbers():
    rows = eb.gate()
    bad = [r for r in rows if not r["ok"]]
    assert not bad, bad
    assert len(rows) == 8


@tables
def test_g4_comparison_is_labelled_and_complete():
    c = eb.g4_comparison(eb.g4_placebo(), eb.g3_real())
    assert set(c.subset) == {"all", "MP1", "MP2"}
    assert {"triage_out_printed", "out_final_recomputed"} <= set(c.columns)
    assert c[c.statistic == "n"].out_final_recomputed.tolist() == [45, 20, 25]


@tables
def test_frames_pass_privacy_and_seal():
    prd = eb.pick_rate_did()
    frames = {"design_effects": eb.design_effects(prd), "g4": eb.g4_placebo(),
              "g3": eb.g3_real(), "flips": eb.verdict_flips(prd),
              "z": eb.placebo_z_three_ways(eb.placebo_pairs()),
              "bins": eb.share_by_bin(eb.placebo_pairs())}
    if eb.z_available():
        frames.update({n: eb.z_table(n) for n in eb.Z_TABLES})
    for name, f in frames.items():
        eb.checked(f, name)
        assert not [c for c in f.columns if dd.PRIVACY.search(str(c))], name


@tables
def test_verdict_flips_are_triage_s_list():
    f = eb.verdict_flips(eb.pick_rate_did())
    assert sorted(f.tweak) == sorted(["Anticipate", "Collision Course", "Glitterstream",
                                      "Patter (v0.103.2)", "Refine Blade", "Uproar",
                                      "Unrelenting"])
    assert f.clear_mult.all() and not f.clear_add.any()


def test_running_median():
    x, m = eb.running_median(np.arange(100), np.arange(100.0), k=11)
    assert np.allclose(m[10:90], x[10:90])


def _cells():
    return json.loads(NB.read_text())["cells"]


def test_notebook_has_no_outputs():
    for c in _cells():
        if c["cell_type"] == "code":
            assert c.get("outputs", []) == [] and c.get("execution_count") is None


def test_notebook_has_no_absolute_paths():
    text = NB.read_text()
    assert not re.search(r"/Users/|/home/|/private/|/tmp/|[A-Z]:\\\\", text)


# sha256 of the code cells' sources joined by "\n\u241e\n": pass 2 (markdown only) left
# every code cell as pass 1 wrote it. Change it only with a deliberate code change.
CODE_SHA256 = "5a312574ca53bc18248c8055790025d5d7bbc57f909317c17b1576185e95e2f9"


def test_code_cells_unchanged_since_pass_1():
    code = ["".join(c["source"]) for c in _cells() if c["cell_type"] == "code"]
    assert len(code) == 18
    assert hashlib.sha256("\n\u241e\n".join(code).encode()).hexdigest() == CODE_SHA256


def test_house_style_structure():
    cells = _cells()
    text = ["".join(c["source"]) for c in cells if c["cell_type"] == "markdown"]
    assert text[0].startswith("# 07 · Error bars: ")
    assert "**No database, no refitting: it should run in seconds.**" in text[0]
    assert "**The question.**" in text[0]
    heads = [t.splitlines()[0] for t in text if re.match(r"## \d\. ", t)]
    assert [h[3] for h in heads] == [str(k) for k in range(9)]
    assert heads[0] == "## 0. Setup"
    assert heads[-1] == "## 8. What these error bars don't capture"
    assert not any("Phil's reading" in t for t in text)
    # every code cell has markdown right before it
    for a, b in zip(cells, cells[1:]):
        if b["cell_type"] == "code":
            assert a["cell_type"] == "markdown", "".join(b["source"])[:60]
