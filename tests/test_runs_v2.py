"""Parser 1.8.0: per-build input files (parts, source_file / source_line), the seal on builds
after v0.107.1 (spirometry.blind) in the build, and page builds reproducing parser 1.7.0.

These tests use a stub reference folder made from the fixture's own ids (builds.csv and
card_versions.csv copied from reference/, the game lists in raw/ built from the ids the
fixture uses), so they run without reference/raw/. Both parsers see the same stub, so the
comparison with 1.7.0 is like for like."""
import gzip
import importlib.util
import json
import pathlib
import re
import shutil
import subprocess

import duckdb
import pytest

from spirometry import blind, runs

HERE = pathlib.Path(__file__).parent
REPO = HERE.parent
FIXTURE = HERE / "fixtures" / "sample_runs.jsonl"
KEY = b"spirometry-test-key"
OLD_COMMIT = "c96d62b"            # origin/main before parser 1.8.0 (parser 1.7.0)
# keys that describe the build run rather than the data
VOLATILE = {"parser_version", "built_at_utc", "snapshot_dir", "builds_dir", "workers",
            "python", "duckdb", "pyarrow", "parse_seconds_total_cpu", "wall_seconds",
            "parse_seconds_per_part_cpu"}


def lines():
    return [l for l in FIXTURE.read_text().splitlines() if l.strip()]


def open_lines():
    return [l for l in lines() if not blind.is_sealed(json.loads(l)["build_id"])]


@pytest.fixture(scope="module")
def ref(tmp_path_factory):
    """reference/ without raw/, plus a raw/ holding exactly the fixture's game ids."""
    d = tmp_path_factory.mktemp("ref")
    for f in ("builds.csv", "card_versions.csv"):
        shutil.copy(REPO / "reference" / f, d / f)
    text = FIXTURE.read_text()
    raw = d / "raw"
    raw.mkdir()
    cards = sorted(set(re.findall(r'"CARD\.([A-Z0-9_]+)"', text)))
    (raw / "cards.json").write_text(json.dumps(
        [{"id": c, "color": "colorless" if c in ("FASTEN", "BELIEVE_IN_YOU") else "regent"}
         for c in cards]))
    (raw / "enchantments.json").write_text(json.dumps(
        [{"id": e} for e in sorted(set(runs.ENCHANTMENT_RE.findall(text)))]))
    ents = set(runs.ENTITY_RE.findall(text))
    for prefix, name in runs.ENTITY_LISTS.items():
        (raw / f"{name}.json").write_text(json.dumps(
            [{"id": e.split(".", 1)[1]} for e in sorted(ents) if e.startswith(prefix + ".")]))
    return d


def write_gz(path, recs):
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt") as f:
        f.write("\n".join(recs) + "\n")


def by_build(recs):
    out = {}
    for r in recs:
        out.setdefault(json.loads(r)["build_id"], []).append(r)
    return out


def build_files(tmp_path, ref, files, **kw):
    """files: {build_id: [record lines]} written as <build_id>.jsonl.gz."""
    d, out = tmp_path / "builds", tmp_path / "out_v2"
    for b, recs in files.items():
        write_gz(d / f"{b}.jsonl.gz", recs)
    kw.setdefault("workers", 1)
    info, res = runs.build(builds_dir=d, out=out, key=KEY, key_source="test", ref=ref,
                           quiet=True, **kw)
    return info, duckdb.connect(str(out / "runs.duckdb"), read_only=True), out


def build_pages(tmp_path, ref, pages, name="out_pages", module=runs, **kw):
    snap, out = tmp_path / f"snap_{name}", tmp_path / name
    for n, recs in enumerate(pages):
        write_gz(snap / f"page_{n:05d}.jsonl.gz", recs)
    info, _ = module.build(snap, out, workers=1, key=KEY, key_source="test", ref=ref,
                           quiet=True, **kw)
    return info, duckdb.connect(str(out / "runs.duckdb"), read_only=True)


def q(con, sql):
    return con.execute(sql).fetchall()


# ------------------------------------------------------------------ per-build input

def test_build_files_match_pages_on_content(tmp_path, ref):
    recs = open_lines()
    info_p, con_p = build_pages(tmp_path, ref, [recs])
    info_b, con_b, out = build_files(tmp_path, ref, by_build(recs), part_size=2)
    assert info_b["input_format"] == "build_files" and info_p["input_format"] == "pages"
    assert info_b["records_read"] == info_p["records_read"] == len(recs)
    for k in ["rows_runs", "rows_run_players", "rows_card_offers", "rows_shop_offers",
              "combat_lists", "combat_lists_set_idx_null", "solo_run_keys_multi_record",
              "primary_offers_dedup_removed", "deck_start_checked", "runs_not_neow_start",
              "key_fingerprint"]:
        assert info_b[k] == info_p[k], k
    cols = "run_hash, run_key, build_id, win, floors_reached, uploader_tag, is_modded"
    assert q(con_b, f"SELECT {cols} FROM runs ORDER BY run_hash") == \
        q(con_p, f"SELECT {cols} FROM runs ORDER BY run_hash")
    oc = "run_hash, player_idx, floor, list_pos, card_id, picked, set_idx, deck_size_before"
    assert q(con_b, f"SELECT {oc} FROM primary_offers ORDER BY ALL") == \
        q(con_p, f"SELECT {oc} FROM primary_offers ORDER BY ALL")
    assert q(con_b, "SELECT count(*) FROM offers_with_version") == \
        q(con_p, "SELECT count(*) FROM offers_with_version")


def test_parts_and_source_columns(tmp_path, ref):
    recs = open_lines()
    files = by_build(recs)
    info, con, out = build_files(tmp_path, ref, files, part_size=1)
    names = sorted(p.name for p in (out / "runs").glob("*.parquet"))
    expect = sorted(f"{b}.part_{k:05d}.parquet" for b, rs in files.items() for k in range(len(rs)))
    assert names == expect
    assert info["parts_parsed"] == len(recs)
    cols = [r[0] for r in q(con, "DESCRIBE runs")]
    assert "source_file" in cols and "source_page" not in cols
    for t in ("run_players", "card_offers", "shop_offers"):
        assert "source_file" in [r[0] for r in q(con, f"DESCRIBE {t}")]
    got = q(con, "SELECT source_file, source_line, run_hash FROM runs ORDER BY 1, 2")
    want = sorted((f"{b}.jsonl.gz", i, json.loads(r)["run_hash"])
                  for b, rs in files.items() for i, r in enumerate(rs))
    assert got == want                      # line within the whole file, not the part


def test_max_parts_and_part_size(tmp_path, ref):
    recs = open_lines()
    info, con, out = build_files(tmp_path, ref, {"v0.98.3": recs}, part_size=2, max_parts=2)
    assert info["records_read"] == 4 and info["parts_parsed"] == 2
    assert q(con, "SELECT max(source_line) FROM runs") == [(3,)]


def test_workers_give_the_same_tables(tmp_path, ref):
    files = by_build(open_lines())
    i1, c1, _ = build_files(tmp_path / "a", ref, files, part_size=1)
    i2, c2, _ = build_files(tmp_path / "b", ref, files, part_size=1, workers=2)
    assert {k: v for k, v in i1.items() if k not in VOLATILE} == \
        {k: v for k, v in i2.items() if k not in VOLATILE}
    sql = "SELECT * EXCLUDE (player_hash) FROM card_offers ORDER BY ALL"
    assert q(c1, sql) == q(c2, sql)


def test_parallel_path_with_a_thread_pool(tmp_path, ref, monkeypatch):
    """The pool code path (bounded queue, collect, failed parts) without processes, which
    some sandboxes forbid; test_workers_give_the_same_tables runs it with processes."""
    import concurrent.futures
    recs = open_lines()
    bad = json.loads(recs[0])
    bad["run_hash"], bad["players"] = "b" * 16, 5
    files = by_build(recs)
    files["v0.98.3"] = files["v0.98.3"] + [json.dumps(bad)]
    i1, c1, _ = build_files(tmp_path / "a", ref, files, part_size=1)
    monkeypatch.setattr(runs.concurrent.futures, "ProcessPoolExecutor",
                        concurrent.futures.ThreadPoolExecutor)
    i2, c2, _ = build_files(tmp_path / "b", ref, files, part_size=1, workers=3)
    assert i2["workers"] == 3 and i2["parts_failed"] == i1["parts_failed"] != ""
    assert {k: v for k, v in i1.items() if k not in VOLATILE} == \
        {k: v for k, v in i2.items() if k not in VOLATILE}
    sql = "SELECT * EXCLUDE (player_hash) FROM card_offers ORDER BY ALL"
    assert q(c1, sql) == q(c2, sql)


def test_repeats_dropped_across_files_and_parts(tmp_path, ref):
    recs = open_lines()
    files = by_build(recs)
    files["v0.98.3"] = files["v0.98.3"] + [files["v0.100.0"][0]]   # a copy in another file
    info, con, out = build_files(tmp_path, ref, files, part_size=1)
    assert info["duplicate_records_dropped"] == 1
    assert info["records_build_mismatch"] == 1                      # v0.100.0 in v0.98.3's file
    assert q(con, "SELECT count(*), count(DISTINCT run_hash) FROM runs") == [(len(recs),) * 2]
    # the kept copy is the first by (source_file, source_line): v0.100.0's own file
    kept = q(con, f"SELECT source_file FROM runs WHERE run_hash = "
                  f"'{json.loads(files['v0.100.0'][0])['run_hash']}'")
    assert kept == [("v0.100.0.jsonl.gz",)]


def test_failing_part_skipped_and_reported(tmp_path, ref, monkeypatch):
    recs = open_lines()
    bad = json.loads(recs[0])
    bad["run_hash"], bad["players"] = "b" * 16, 5                   # fails while parsing
    files = {"v0.98.3": [recs[0], json.dumps(bad), recs[2]]}
    d = tmp_path / "builds"
    write_gz(d / "v0.98.3.jsonl.gz", files["v0.98.3"])
    monkeypatch.setenv(runs.SALT_ENV, "test")
    monkeypatch.chdir(tmp_path)
    shutil.copytree(ref, tmp_path / "reference")
    with pytest.raises(SystemExit) as e:
        runs.main(["build", "--builds-dir", str(d), "--part-size", "1", "--workers", "1"])
    assert e.value.code == 1
    con = duckdb.connect(str(tmp_path / "data/runs_v2/runs.duckdb"), read_only=True)
    meta = dict(q(con, "SELECT key, value FROM build_info"))
    assert meta["parts_failed"] == "v0.98.3.jsonl.gz#1" and "b" * 16 in meta["parts_failed_detail"]
    assert meta["records_read"] == "2"
    assert not (tmp_path / "data/runs_v2/runs/v0.98.3.part_00001.parquet").exists()


def test_truncated_build_file_reported(tmp_path, ref):
    recs = open_lines()
    d = tmp_path / "builds"
    write_gz(d / "v0.98.3.jsonl.gz", recs)
    data = gzip.compress(("\n".join(recs * 50)).encode())
    (d / "v0.99.1.jsonl.gz").write_bytes(data[: len(data) // 2])
    info, _ = runs.build(builds_dir=d, out=tmp_path / "o", workers=1, key=KEY,
                         key_source="test", ref=ref, quiet=True, part_size=10)
    assert info["parts_failed"].startswith("v0.99.1.jsonl.gz#")
    assert "read error" in info["parts_failed_detail"]
    assert info["records_read"] >= len(recs)


# ------------------------------------------------------------------ the seal in the build

def test_sealed_build_file_skipped_unopened(tmp_path, ref):
    files = by_build(open_lines())
    d = tmp_path / "builds"
    d.mkdir()
    (d / "v0.108.0.jsonl.gz").write_bytes(b"not gzip: would fail if opened")
    (d / "v0.113.0-rc.8.jsonl.gz").write_bytes(b"not gzip either")
    (d / "v0.107.1.jsonl.gz.part").write_bytes(b"partial download, ignored")
    info, con, out = build_files(tmp_path, ref, files)
    assert info["build_files_sealed_skipped"] == "v0.108.0.jsonl.gz,v0.113.0-rc.8.jsonl.gz"
    assert info["parts_failed"] == "" and info["include_sealed"] is False
    assert info["sealed_after"] == "v0.107.1"
    assert not list((out / "runs").glob("v0.108*")) and not list((out / "runs").glob("v0.113*"))
    assert all(not blind.is_sealed(b) for (b,) in q(con, "SELECT DISTINCT build_id FROM runs"))


def test_sealed_records_skipped_inside_open_files_and_pages(tmp_path, ref):
    recs = lines()                                  # 2 of 7 carry v0.111.0
    info, con, _ = build_files(tmp_path, ref, {"v0.98.3": recs})
    assert info["records_sealed_skipped"] == 2 and info["records_read"] == 5
    assert info["records_build_mismatch"] == 3      # one v0.99.1 and two v0.100.0 records
    info_p, con_p = build_pages(tmp_path, ref, [recs])
    assert info_p["records_sealed_skipped"] == 2 and info_p["records_read"] == 5
    assert q(con_p, "SELECT count(*) FROM runs WHERE build_id = 'v0.111.0'") == [(0,)]
    nobuild = json.loads(recs[0])
    nobuild["run_hash"], nobuild["build_id"] = "c" * 16, None
    info_n, _ = build_pages(tmp_path, ref, [recs[:1] + [json.dumps(nobuild)]], name="nb")
    assert info_n["records_unparseable_build_skipped"] == 1 and info_n["records_read"] == 1


def test_include_sealed_keeps_them(tmp_path, ref):
    info, con = build_pages(tmp_path, ref, [lines()], include_sealed=True)
    assert info["records_sealed_skipped"] == 0 and info["records_read"] == 7
    assert q(con, "SELECT count(*) FROM runs WHERE build_id = 'v0.111.0'") == [(2,)]


def test_check_no_sealed_catches_a_sealed_build_in_the_tables(tmp_path, ref):
    _, con = build_pages(tmp_path, ref, [lines()], include_sealed=True)
    con.close()
    with pytest.raises(blind.SealedBuildError):
        runs.check_no_sealed(tmp_path / "out_pages")


# ------------------------------------------------------------------ pages reproduce 1.7.0

@pytest.fixture(scope="module")
def parser_170(tmp_path_factory):
    try:
        src = subprocess.run(["git", "show", f"{OLD_COMMIT}:src/spirometry/runs.py"],
                             cwd=REPO, capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip(f"git or commit {OLD_COMMIT} not available")
    path = tmp_path_factory.mktemp("old") / "runs_170.py"
    path.write_text(src)
    spec = importlib.util.spec_from_file_location("runs_170", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.PARSER_VERSION == "1.7.0"
    return mod


@pytest.mark.parametrize("pages", [
    "fixture_one_page", "fixture_three_pages_with_repeats"])
def test_page_build_info_reproduces_parser_170(tmp_path, ref, parser_170, pages):
    recs = lines()
    pg = [recs] if pages == "fixture_one_page" else [recs[:3], recs[3:], [recs[1], recs[0]]]
    old, con_old = build_pages(tmp_path, ref, pg, name="old", module=parser_170)
    new, con_new = build_pages(tmp_path, ref, pg, name="new", include_sealed=True)
    assert new["parser_version"] == "1.8.0"
    for k, v in old.items():
        if k not in VOLATILE:
            assert new[k] == v, k
    added = set(new) - set(old)
    assert added == {"input_format", "include_sealed", "sealed_after",
                     "records_sealed_skipped", "records_unparseable_build_skipped"}
    for t in ("runs", "run_players", "card_offers", "shop_offers", "runs_dedup",
              "primary_offers", "offers_with_version"):
        assert q(con_new, f"SELECT * FROM {t} ORDER BY ALL") == \
            q(con_old, f"SELECT * FROM {t} ORDER BY ALL"), t


def test_page_build_without_sealed_reproduces_on_open_pages(tmp_path, ref, parser_170):
    """Pages with no sealed record (the early snapshot pages) reproduce without the flag."""
    pg = [open_lines()]
    old, _ = build_pages(tmp_path, ref, pg, name="old", module=parser_170)
    new, _ = build_pages(tmp_path, ref, pg, name="new")
    for k, v in old.items():
        if k not in VOLATILE:
            assert new[k] == v, k
