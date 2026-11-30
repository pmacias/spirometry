"""Triage U: the seal's disclosure list, and the open-build refresh comparison (counts only).

    python triage/scripts/u_refresh.py --part disclose   # files with rows for a sealed build
    python triage/scripts/u_refresh.py --part 3          # data/runs vs data/runs_v2, open builds

--part disclose scans every table under data/, results/, triage/out*/ and writeup/ (CSV,
Parquet, JSON; data/runs* as one entry per table) for rows that name a sealed build
(spirometry.blind: a version string after v0.107.1 in any text cell). It writes
triage/out_final/u_disclosure.csv: path, columns, the columns holding the sealed build names,
and the columns that are non-null on those rows. Names only: no value and no count of sealed
rows is printed or written. The child run tables have no build_id and are checked through
run_hash against runs.

--part 3 (after data/runs_v2 is built from the open per-build files) compares the two run
tables on open builds only, by counts: per build (u_builds.csv), per window block and horizon
(u_windows.csv), R part 2's token holders on both sides (u_tokens_both.csv), and the declared
expectation (u_expectation.csv). Startup gate: the two build_info tables share
key_fingerprint, and the old tables reproduce r_token_windows.csv's n_tokens_both for all ten
character windows. Card colors: db.derived_colors() on the old tables (open builds only),
used for both sides. Every query names its builds and passes them through
spirometry.blind.assert_open first.

Privacy: uploaders appear only as counts; every u_*.csv is checked for hash-, token- or
key-like columns and hex-looking values before the script finishes.
"""
import argparse, json, os, pathlib, re, sys, time

import duckdb
import numpy as np
import pandas as pd

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from spirometry import blind, did                          # noqa: E402
from spirometry.runs import PRIMARY_RUN_FILTER              # noqa: E402

OUT = pathlib.Path(os.environ.get("TRIAGE_OUT", "triage/out_final"))
OLD_DB = pathlib.Path(os.environ.get("U_OLD_DB", "data/runs/runs.duckdb"))
NEW_DB = pathlib.Path(os.environ.get("U_NEW_DB", "data/runs_v2/runs.duckdb"))
REF = pathlib.Path("reference")
WINDOWS = {"first": ("v0.99.1", "v0.103.2"), "second": ("v0.103.3", "v0.107.1")}
H3 = 3
VERSION_SQL = r"v[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z]+(\.[0-9A-Za-z]+)*)?"
SCAN_ROOTS = ["data", "results", "triage/out", "triage/out_final", "writeup"]
RUN_TABLES = ("runs", "run_players", "card_offers", "shop_offers")


def save(df, name):
    OUT.mkdir(parents=True, exist_ok=True)
    df.to_csv(OUT / f"{name}.csv", index=False)
    print(f"  wrote {OUT / name}.csv ({len(df)} rows)")


# ------------------------------------------------------------------------------ disclosure

def _q(name):
    return '"' + name.replace('"', '""') + '"'


def _scan_relation(con, rel):
    """(all columns, columns naming a sealed build, non-null columns on those rows) for a
    DuckDB relation expression; the last two empty when no row names a sealed build."""
    cols = con.execute(f"DESCRIBE SELECT * FROM {rel}").fetchall()
    names = [c[0] for c in cols]
    text = [c[0] for c in cols if c[1] == "VARCHAR"]
    sealed_tokens, key_cols = set(), []
    for c in text:
        toks = [t for (t,) in con.execute(
            f"SELECT DISTINCT unnest(regexp_extract_all({_q(c)}, '{VERSION_SQL}')) "
            f"FROM {rel}").fetchall()]
        s = {t for t in toks if blind.is_sealed(t)}
        if s:
            sealed_tokens |= s
            key_cols.append(c)
    if not key_cols:
        return names, [], []
    lst = "[" + ", ".join(f"'{t}'" for t in sorted(sealed_tokens)) + "]"
    cond = " OR ".join(f"list_has_any(regexp_extract_all({_q(c)}, '{VERSION_SQL}'), {lst})"
                       for c in key_cols)
    nn = con.execute("SELECT " + ", ".join(f"count({_q(c)}) > 0" for c in names) +
                     f" FROM {rel} WHERE {cond}").fetchone()
    return names, key_cols, [c for c, ok in zip(names, nn) if ok]


def _json_paths(obj, path=""):
    """Key paths in a JSON document whose key or string value names a sealed build."""
    out = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            p = f"{path}.{k}" if path else str(k)
            if blind.sealed_in_text(str(k)):
                out.add(p)
            out |= _json_paths(v, p)
    elif isinstance(obj, list):
        for v in obj:
            out |= _json_paths(v, path + "[]")
    elif isinstance(obj, str) and blind.sealed_in_text(obj):
        out.add(path)
    return out


def _run_table_dirs():
    return sorted({p.parent.parent for p in pathlib.Path("data").glob("*/runs/*.parquet")
                   if (p.parent.parent / "runs.duckdb").exists()})


def disclose():
    con = duckdb.connect()
    rows = []
    run_dirs = _run_table_dirs()
    for d in run_dirs:                                   # data/runs*: one entry per table
        runs_glob = f"read_parquet('{d / 'runs' / '*.parquet'}')"
        names, keys, _ = _scan_relation(con, f"(SELECT build_id FROM {runs_glob})")
        for t in RUN_TABLES:
            g = f"read_parquet('{d / t / '*.parquet'}')"
            cols = [c[0] for c in con.execute(f"DESCRIBE SELECT * FROM {g}").fetchall()]
            if not keys:
                continue
            if t == "runs":
                names_t, key_t, nn = _scan_relation(con, g)
            else:
                sealed = [b for (b,) in con.execute(
                    f"SELECT DISTINCT build_id FROM {runs_glob}").fetchall() if blind.is_sealed(b)]
                lst = "[" + ", ".join(f"'{b}'" for b in sealed) + "]"
                sub = f"(SELECT run_hash FROM {runs_glob} WHERE list_contains({lst}, build_id))"
                ok = con.execute("SELECT " + ", ".join(f"count({_q(c)}) > 0" for c in cols) +
                                 f" FROM {g} WHERE run_hash IN {sub}").fetchone()
                names_t, key_t, nn = cols, ["run_hash -> runs.build_id"], \
                    [c for c, o in zip(cols, ok) if o]
            if nn:
                rows.append(dict(path=f"{d / t}/*.parquet", kind="run table", columns=names_t,
                                 sealed_key=key_t, nonnull_on_sealed_rows=nn))
        rows.append(dict(path=str(d / "runs.duckdb"), kind="views over the tables above",
                         columns=[], sealed_key=["(views)"] if keys else [],
                         nonnull_on_sealed_rows=[]))
    skip = {d.resolve() for d in run_dirs}
    files = []
    for root in SCAN_ROOTS:
        for p in sorted(pathlib.Path(root).rglob("*")):
            if p.suffix not in (".csv", ".parquet", ".json") or not p.is_file():
                continue
            if any(s in p.resolve().parents for s in skip) and p.name != "build_info.parquet":
                continue
            files.append(p)
    for p in files:
        try:
            if p.suffix == ".json":
                paths = sorted(_json_paths(json.loads(p.read_text())))
                if paths:
                    rows.append(dict(path=str(p), kind="json", columns=[], sealed_key=paths,
                                     nonnull_on_sealed_rows=paths))
                continue
            rel = (f"read_parquet('{p}')" if p.suffix == ".parquet" else
                   f"read_csv('{p}', all_varchar = true, header = true, sample_size = -1)")
            names, keys, nn = _scan_relation(con, rel)
            if keys:
                rows.append(dict(path=str(p), kind=p.suffix[1:], columns=names,
                                 sealed_key=keys, nonnull_on_sealed_rows=nn))
        except Exception as e:                   # an unreadable file is listed, not skipped
            rows.append(dict(path=str(p), kind="unreadable", columns=[],
                             sealed_key=[f"{type(e).__name__}"], nonnull_on_sealed_rows=[]))
    con.close()
    df = pd.DataFrame(rows)
    df["outcome_columns"] = df.nonnull_on_sealed_rows.map(outcome_columns)
    df["holds"] = np.where(df.outcome_columns.map(len) > 0, "outcome",
                           np.where(df.sealed_key.map(len) > 0, "counts or labels only", ""))
    for c in ("columns", "sealed_key", "nonnull_on_sealed_rows", "outcome_columns"):
        df[c] = df[c].map(lambda v: "; ".join(v))
    print(f"  scanned {len(files)} files and {len(run_dirs)} run-table folders; "
          f"{(df.sealed_key != '').sum()} entries name a sealed build")
    save(df, "u_disclosure")
    return df


# a column holds an outcome when its name says it was computed from picks, wins, floors or
# fits; per-card, per-character, per-date breakdowns are flagged in the text, by hand
OUTCOME = re.compile(
    r"(^|_)(win|wins|won|picked|pick|picks|rate|rates|beta|se|z|tau|tau2|coef|p|pval|"
    r"floors?_reached|was_abandoned|killed_by|deck|relic|score|estimate|ci|lo|hi|odds|"
    r"share_picked|skip|abandon|itt|iv|fs|naive|effect|slope|resid|sigma|sd|mad)(_|$)",
    re.I)


def outcome_columns(cols):
    return [c for c in cols if OUTCOME.search(c)]


# ------------------------------------------------------------------------------ part 3

def release(build):
    b = pd.read_csv(REF / "builds.csv", dtype=str, keep_default_na=False).set_index("build_id")
    return pd.Timestamp(b.release_date[build])


def connect(db):
    if not pathlib.Path(db).exists():
        sys.exit(f"{db} not found: build it first (python -m spirometry.runs build ...)")
    return duckdb.connect(str(db), read_only=True)


def build_info(con):
    return dict(con.execute("SELECT key, value FROM build_info").fetchall())


def open_builds(*cons):
    got = set()
    for con in cons:
        got |= {b for (b,) in con.execute("SELECT DISTINCT build_id FROM runs").fetchall()}
    builds = sorted((b for b in got if b is not None and blind.is_open(b)), key=blind.version_key)
    return blind.assert_open(builds, "builds compared")


def per_build(con, builds, side):
    blind.assert_open(builds)
    a = con.execute("""
        SELECT build_id, count(*) AS records, count(DISTINCT run_key) AS distinct_runs,
               count(*) FILTER (WHERE has_player_token) AS records_token,
               count(DISTINCT uploader_hash) AS distinct_tokens
        FROM runs WHERE list_contains(?, build_id) GROUP BY 1""", [builds]).df()
    p = con.execute(f"""
        SELECT r.build_id, count(*) AS primary_runs FROM runs_dedup r
        WHERE list_contains(?, r.build_id) AND {PRIMARY_RUN_FILTER} GROUP BY 1""",
                    [builds]).df()
    d = a.merge(p, on="build_id", how="left").fillna({"primary_runs": 0})
    return d.set_index("build_id").add_prefix(f"{side}_")


def missing_hashes(old_dir, new_dir, builds):
    """run_hashes on one side only, by the build they carry on the side that has them."""
    blind.assert_open(builds)
    con = duckdb.connect()
    g = lambda d: f"read_parquet('{d / 'runs' / '*.parquet'}')"
    out = {}
    for name, a, b in (("old_not_in_new", old_dir, new_dir), ("new_not_in_old", new_dir, old_dir)):
        out[name] = con.execute(f"""
            SELECT x.build_id, count(*) AS n FROM {g(a)} x
            WHERE list_contains(?, x.build_id)
              AND x.run_hash NOT IN (SELECT run_hash FROM {g(b)})
            GROUP BY 1""", [builds]).df().set_index("build_id").n.rename(name)
    con.close()
    return pd.concat(out.values(), axis=1)


def week_sql(t0, col="start_time"):
    return f"floor((epoch({col}) - epoch(TIMESTAMP '{t0:%Y-%m-%d %H:%M:%S}')) / {did.WEEK})"


def block_counts(con, before, after):
    """Primary runs and primary offers per block, weeks 0-3 (after-block weeks <= 3, the
    whole before block, as did's fixed horizon) and all weeks."""
    blind.assert_open([before, after])
    t0 = release(after)
    rows = []
    for block, b in (("before", before), ("after", after)):
        for horizon in ("weeks 0-3", "all weeks"):
            cut = (f"AND {week_sql(t0, 'r.start_time')} <= {H3}"
                   if horizon == "weeks 0-3" and block == "after" else "")
            runs_n = con.execute(f"""SELECT count(*) FROM runs_dedup r
                WHERE r.build_id = ? AND {PRIMARY_RUN_FILTER} {cut}""", [b]).fetchone()[0]
            cut_o = cut.replace("r.start_time", "start_time")
            offers_n = con.execute(f"""SELECT count(*) FROM primary_offers
                WHERE build_id = ? {cut_o}""", [b]).fetchone()[0]
            rows.append(dict(block=block, build=b, horizon=horizon, primary_runs=runs_n,
                             primary_offers=offers_n))
    return rows


def tokens_both(con, color, cards, before, after):
    """R part 2's subset size: tokens with an offer of this character's own-color cards in
    each block, weeks 0-3 (did.load_block_data + r_dose.load_h3 + token_subset, as SQL)."""
    blind.assert_open([before, after])
    t0 = release(after)
    return con.execute(f"""
        SELECT count(*) FROM (
            SELECT r.uploader_hash FROM offers_with_version o JOIN runs r USING (run_hash)
            WHERE o.character = ? AND list_contains(?, o.build_id)
              AND list_contains(?, o.card_id) AND r.uploader_hash IS NOT NULL
              AND (o.build_id = ? OR {week_sql(t0, 'o.start_time')} <= {H3})
            GROUP BY 1
            HAVING bool_or(o.build_id = ?) AND bool_or(o.build_id = ?))""",
        [f"CHARACTER.{color.upper()}", [before, after], cards, before, before, after]
    ).fetchone()[0]


def part3():
    t_start = time.time()
    old, new = connect(OLD_DB), connect(NEW_DB)
    io, inew = build_info(old), build_info(new)
    if io["key_fingerprint"] != inew["key_fingerprint"]:
        sys.exit("gate: the two builds used different hashing keys (key_fingerprint)")
    if inew.get("input_format") != "build_files" or inew.get("include_sealed") != "False":
        sys.exit("gate: data/runs_v2 must be a per-build build without --include-sealed")
    os.environ.setdefault("TRIAGE_DB", str(OLD_DB))
    import db                                                # triage/scripts/db.py
    colors = db.derived_colors()
    saved = pd.read_csv(OUT / "r_token_windows.csv")
    tok = []
    for patch, (before, after) in WINDOWS.items():
        for color in did.CHARACTER_COLORS:
            cards = sorted(c for c, col in colors.items() if col == color)
            r = saved[saved.window == f"{color} {before} -> {after}"]
            tok.append(dict(window=f"{before} -> {after}", patch=patch, color=color,
                            r_saved=int(r.n_tokens_both.iloc[0]) if len(r) else None,
                            old=tokens_both(old, color, cards, before, after),
                            new=tokens_both(new, color, cards, before, after)))
    tok = pd.DataFrame(tok)
    bad = tok[tok.r_saved.notna() & (tok.old != tok.r_saved)]
    if len(tok[tok.r_saved.notna()]) != 10 or len(bad):
        save(tok.drop(columns="new"), "u_tokens_gate_failed")
        sys.exit(f"gate: old tables do not reproduce R's n_tokens_both for {len(bad)} windows")
    tok["growth"] = tok.new / tok.old - 1
    print(f"  gate passed: R's token subsets reproduced ({time.time() - t_start:.0f} s)")

    builds = open_builds(old, new)
    pb = per_build(old, builds, "old").join(per_build(new, builds, "new"), how="outer")
    pb = pb.join(missing_hashes(OLD_DB.parent, NEW_DB.parent, builds), how="left")
    pb = pb.reindex(builds).fillna(0).astype("int64")
    pb["new_token_share"] = pb.new_records_token / pb.new_records.where(pb.new_records > 0)
    pb["old_token_share"] = pb.old_records_token / pb.old_records.where(pb.old_records > 0)
    pb["distinct_runs_growth"] = pb.new_distinct_runs / pb.old_distinct_runs.where(
        pb.old_distinct_runs > 0) - 1
    pb["primary_runs_growth"] = pb.new_primary_runs / pb.old_primary_runs.where(
        pb.old_primary_runs > 0) - 1
    pb = pb.reset_index().rename(columns={"index": "build_id"})
    save(pb, "u_builds")

    win = []
    for patch, (before, after) in WINDOWS.items():
        o, n = block_counts(old, before, after), block_counts(new, before, after)
        for a, b in zip(o, n):
            win.append(dict(window=f"{before} -> {after}", patch=patch, block=a["block"],
                            build=a["build"], horizon=a["horizon"],
                            old_primary_runs=a["primary_runs"], new_primary_runs=b["primary_runs"],
                            old_primary_offers=a["primary_offers"],
                            new_primary_offers=b["primary_offers"]))
    win = pd.DataFrame(win)
    win["runs_growth"] = win.new_primary_runs / win.old_primary_runs - 1
    win["offers_growth"] = win.new_primary_offers / win.old_primary_offers - 1
    save(win, "u_windows")
    save(tok, "u_tokens_both")

    allw = win[win.horizon == "all weeks"].set_index("build")
    h3 = win[win.horizon == "weeks 0-3"].set_index("build")
    a = allw.offers_growth.idxmax() == "v0.107.1"
    added = allw.loc["v0.107.1", "new_primary_offers"] - allw.loc["v0.107.1", "old_primary_offers"]
    added_h3 = h3.loc["v0.107.1", "new_primary_offers"] - h3.loc["v0.107.1", "old_primary_offers"]
    late = (added - added_h3) / added if added > 0 else np.nan
    after_h3 = h3[h3.block == "after"].offers_growth
    exp = pd.DataFrame([
        dict(test="a", rule="v0.107.1 has the largest relative growth in primary offers, all "
             "weeks, of the four blocks", value=allw.offers_growth.idxmax(), holds=bool(a)),
        dict(test="b", rule="more than half of v0.107.1's added primary offers are in weeks "
             "4 and later", value=late, holds=bool(late > 0.5) if late == late else False),
        dict(test="c", rule="each after block's primary offers in weeks 0-3 grow by less "
             "than 10%", value=after_h3.max(), holds=bool((after_h3 < 0.10).all())),
    ])
    exp.loc[len(exp)] = dict(test="all", rule="the declared expectation holds (a, b and c)",
                             value=np.nan, holds=bool(exp.holds.all()))
    save(exp, "u_expectation")
    privacy_check()
    print(f"  part 3 done in {time.time() - t_start:.0f} s")


# ------------------------------------------------------------------------------ privacy

BAD_COL = re.compile(r"hash|token$|^token|run_key|seed|player|steam|uploader_hash", re.I)
HEX = re.compile(r"\b[0-9a-f]{12,}\b")


def privacy_check():
    ok = True
    for p in sorted(OUT.glob("u_*.csv")):
        d = pd.read_csv(p, dtype=str, keep_default_na=False)
        cols = [c for c in d.columns if BAD_COL.search(c) and not c.endswith(
            ("_tokens", "_token_share", "records_token")) and c not in ("old", "new")]
        vals = [v for c in d.columns for v in d[c] if HEX.search(v)]
        if cols or vals:
            ok = False
            print(f"  PRIVACY: {p.name}: columns {cols}, {len(vals)} hex-like values")
    print("  privacy check " + ("clean" if ok else "FAILED"))
    if not ok:
        sys.exit(1)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--part", choices=["disclose", "3"], required=True)
    a = ap.parse_args()
    if a.part == "disclose":
        disclose()
        privacy_check()
    else:
        part3()
