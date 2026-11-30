import pandas as pd
import pytest

from spirometry import blind


@pytest.mark.parametrize("build,sealed", [
    ("v0.107.1", False), ("v0.107.0", False), ("v0.98.0", False), ("v0.99.1", False),
    ("v0.84.0", False), ("v0.103.3", False),
    ("v0.107.1-rc.2", False),            # a pre-release sorts before its release
    ("v0.107.0-rc.1", False), ("v0.106.0-rc.5", False), ("v0.98.0-beta", False),
    ("v0.108.0", True), ("v0.108.0-rc.1", True), ("v0.109.0-rc.1", True),
    ("v0.107.2", True), ("v0.107.2-rc.1", True),
    ("v0.110.0", True), ("v0.111.1", True), ("v0.113.0-rc.8", True), ("v0.114.0", True),
    ("v1.0.0", True), ("v0.1000.0", True),
    # not a version: fail closed
    (None, True), ("", True), ("?", True), ("dev", True), ("v0.108", True), (float("nan"), True),
])
def test_is_sealed(build, sealed):
    assert blind.is_sealed(build) is sealed


def test_version_order_numeric_and_prerelease():
    order = ["v0.9.0", "v0.98.0-beta", "v0.98.0", "v0.98.10", "v0.99.0", "v0.100.0",
             "v0.107.1-rc.2", "v0.107.1-rc.10", "v0.107.1", "v0.108.0-rc.1", "v0.108.0",
             "v0.110.1", "v0.113.0-rc.5", "v0.113.0-rc.8", "v0.113.0", "v0.114.0"]
    shuffled = order[::-1][3:] + order[::-1][:3]
    assert sorted(shuffled, key=blind.version_key) == order
    # v0.1xx.y versus v0.9x.y: integers, not strings
    assert blind.version_key("v0.100.0") > blind.version_key("v0.99.1")
    assert blind.version_key("v0.110.0") > blind.version_key("v0.109.1")


def test_sealed_after_is_the_last_open_build():
    assert blind.SEALED_AFTER == "v0.107.1"
    assert not blind.is_sealed(blind.SEALED_AFTER)


def test_assert_open_passes_open_windows_unchanged():
    assert blind.assert_open("v0.99.1") == ["v0.99.1"]
    assert blind.assert_open("v0.103.3 v0.107.1") == ["v0.103.3", "v0.107.1"]
    assert blind.assert_open(["v0.99.1", "v0.103.2"]) == ["v0.99.1", "v0.103.2"]
    s = pd.Series(["v0.99.1", "v0.103.3", "v0.103.0 v0.103.1"])
    assert blind.assert_open(s) == ["v0.99.1", "v0.103.3", "v0.103.0", "v0.103.1"]
    assert blind.assert_open([]) == []
    assert blind.assert_open(None) == []


@pytest.mark.parametrize("window", [
    "v0.107.1 v0.108.0", ["v0.103.3", "v0.109.0-rc.1"], pd.Series(["v0.99.1", "v0.110.1"]),
    [["v0.99.1"], ["v0.111.0"]], "v0.99.1 ?",
])
def test_assert_open_raises_on_a_sealed_build(window):
    with pytest.raises(blind.SealedBuildError, match="sealed build"):
        blind.assert_open(window)


def test_error_names_the_builds_and_how_to_lift():
    with pytest.raises(blind.SealedBuildError) as e:
        blind.assert_open("v0.103.3 v0.108.0 v0.109.0", what="window X")
    msg = str(e.value)
    assert "window X" in msg and "v0.108.0, v0.109.0" in msg and "SEALED_AFTER" in msg
    assert isinstance(e.value, ValueError)


def test_open_only_and_text_scan():
    assert blind.open_only("v0.103.3 v0.108.0 v0.107.1-rc.2") == ["v0.103.3", "v0.107.1-rc.2"]
    assert blind.sealed_in_text("ALIGNMENT@v0.111.0") == ["v0.111.0"]
    assert blind.sealed_in_text("v0.103.3 -> v0.107.1") == []
    assert blind.sealed_in_text("v0.107.1 -> v0.108.0-rc.1") == ["v0.108.0-rc.1"]
    assert blind.sealed_in_text(3.5) == []


# ------------------------------------------------------------------ guards at the entry points

import pathlib
import shutil

from spirometry import did, export, sensitivity, wins

REF = pathlib.Path(__file__).parent.parent / "reference"
SEALED_WINDOW = ("v0.107.1", "v0.108.0")


def test_did_loaders_refuse_sealed_builds():
    # the guard comes before any query, so no connection is needed to see it raise
    with pytest.raises(blind.SealedBuildError):
        did.window_changes(*SEALED_WINDOW)
    with pytest.raises(blind.SealedBuildError):
        did.load_block_data(None, "ironclad", *SEALED_WINDOW)
    with pytest.raises(blind.SealedBuildError):
        did._load_offers(None, "ironclad", ["v0.103.3", "v0.110.1"])
    with pytest.raises(blind.SealedBuildError):
        did._block_counts(None, *SEALED_WINDOW)
    with pytest.raises(blind.SealedBuildError):
        wins._params("ironclad", "v0.109.0 v0.109.1", 3)


def test_open_windows_run_unchanged():
    ts = pd.read_csv(REF / "tweak_sizes.csv", dtype=str, keep_default_na=False)
    for cp in ts.card_patch_id.head(5):
        w = did.window(cp)
        changed, _ = did.window_changes(w["before_builds"], w["after_builds"])
        assert isinstance(changed, set)
    assert wins._params("ironclad", "v0.103.3 v0.107.1", 3)["builds"] == ["v0.103.3", "v0.107.1"]


def test_did_window_refuses_a_sealed_card_patch_row(tmp_path):
    ref = tmp_path / "ref"
    shutil.copytree(REF, ref, ignore=shutil.ignore_patterns("raw"))
    w = pd.read_csv(ref / "windows.csv", dtype=str, keep_default_na=False)
    i = w.index[w.level == "card_patch"][0]
    w.loc[i, "after_builds"] = "v0.108.0"
    w.to_csv(ref / "windows.csv", index=False)
    with pytest.raises(blind.SealedBuildError, match="v0.108.0"):
        did.window(w.loc[i, "event_id"], ref=ref)


def test_sensitivity_and_export_refuse_sealed_windows(tmp_path):
    fits = pd.DataFrame(dict(card_patch_id=["A@v0.108.0"], before_builds=["v0.107.1"],
                             after_builds=["v0.108.0"], error=[""]))
    with pytest.raises(blind.SealedBuildError):
        sensitivity.prepare(fits)
    ref = tmp_path / "ref"
    ref.mkdir()
    for f in ("tweak_sizes.csv", "builds.csv"):
        shutil.copy(REF / f, ref / f)
    tw = pd.read_csv(ref / "tweak_sizes.csv", dtype=str, keep_default_na=False)
    export.tweaks(ref)                                   # open: unchanged
    tw.loc[0, "after_builds"] = "v0.109.0 v0.109.1"
    tw.to_csv(ref / "tweak_sizes.csv", index=False)
    with pytest.raises(blind.SealedBuildError):
        export.tweaks(ref)


def test_triage_load_fits_refuses_sealed_windows(tmp_path, monkeypatch):
    import sys
    monkeypatch.syspath_prepend(str(REF.parent / "triage" / "scripts"))
    import common
    monkeypatch.setattr(common, "AN", str(tmp_path))
    ok = pd.DataFrame(dict(card_patch_id=["A"], before_builds=["v0.103.3"],
                           after_builds=["v0.107.1"], error=[""]))
    ok.to_parquet(tmp_path / "did_ok.parquet")
    assert len(common.load_fits("ok")) == 1
    ok.assign(after_builds="v0.111.0").to_parquet(tmp_path / "did_bad.parquet")
    with pytest.raises(blind.SealedBuildError):
        common.load_fits("bad")
