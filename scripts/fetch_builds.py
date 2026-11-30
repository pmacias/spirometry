"""Download Spire Codex's per-build run export files, checksummed against the manifest.

The export publishes one static gzipped JSONL file per game build, listed with its runs,
bytes and sha256 in GET /api/exports/runs/manifest (refreshed daily). This script:

  1. fetches the manifest and saves it verbatim to
     reference/exports_manifest/<generated_at date>.json (committed);
  2. downloads the selected builds' files into
       sts2_builds/<manifest date>/<build_id>.jsonl.gz     open builds (v0.107.1 and earlier)
       sts2_sealed/<manifest date>/<build_id>.jsonl.gz     sealed builds (spirometry.blind)
     streaming to <file>.part, verifying size and sha256, then renaming. A .part is resumed
     (HTTP Range); a file whose sha256 already matches is skipped; a file that fails its
     checksum is kept as <file>.bad and reported, the others continue, and the exit code is 1.

Sealed files are only checksummed: their bytes are read raw (no Content-Encoding decoding)
and never decompressed or parsed. The log line for every file is build_id, bytes, sha256 ok,
manifest runs, and nothing else.

Rate limits: at least MIN_GAP seconds between requests to spire-codex.com (10 per minute
for non-export endpoints); on 429 or 503 the script waits until the time in Retry-After,
measured on the wall clock (as snapshot_export.py), so a Mac that sleeps resumes on time.
One download per output folder at a time (lock file with the process id).

Usage (from the repo root):
    python scripts/fetch_builds.py --plan                    # selection and sizes, no download
    python scripts/fetch_builds.py --open                    # every open build (rc included)
    python scripts/fetch_builds.py --sealed                  # every sealed build (checksum only)
    python scripts/fetch_builds.py --builds v0.107.1-rc.2 v0.109.0-rc.1
    python scripts/fetch_builds.py --open --manifest reference/exports_manifest/2026-11-30.json

--manifest uses a saved manifest instead of fetching a new one (the files must still be the
ones it lists: the server replaces them when it regenerates the dump, and a mismatch then
shows as a checksum failure).
"""
import argparse, datetime, hashlib, json, os, pathlib, sys, time

import requests

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "src"))
from spirometry.blind import SEALED_AFTER, is_sealed, version_key   # noqa: E402

BASE = "https://spire-codex.com"
MANIFEST_URL = BASE + "/api/exports/runs/manifest"
MANIFEST_DIR = pathlib.Path("reference/exports_manifest")
OPEN_ROOT = pathlib.Path("sts2_builds")
SEALED_ROOT = pathlib.Path("sts2_sealed")
MIN_GAP = 6.0                  # seconds between requests (10 per minute)
POLL = 60                      # seconds between wall-clock checks while waiting
CHUNK = 1 << 20
MAX_ATTEMPTS = 20             # requests per file before giving up (the .part is kept)
TIMEOUT = (30, 300)
_last_request = [0.0]


def now():
    return datetime.datetime.now().astimezone()


def log(msg, logfile=None):
    line = f"{now():%Y-%m-%d %H:%M:%S%z} {msg}"
    print(line, flush=True)
    if logfile is not None:
        with open(logfile, "a") as f:
            f.write(line + "\n")


def wait_until(deadline):
    """Sleep in short steps until the wall clock passes `deadline` (see snapshot_export)."""
    while True:
        left = deadline - time.time()
        if left <= 0:
            return
        time.sleep(min(POLL, left))


def pace():
    wait_until(_last_request[0] + MIN_GAP)
    _last_request[0] = time.time()


def get(url, session, **kw):
    """GET with pacing; waits out 429 / 503 by their Retry-After (wall clock) and retries."""
    while True:
        pace()
        r = session.get(url, timeout=TIMEOUT, **kw)
        if r.status_code in (429, 503):
            wait = int(r.headers.get("Retry-After", 60))
            r.close()
            until = time.time() + wait
            log(f"{r.status_code} from server: waiting {wait}s, until "
                f"{datetime.datetime.fromtimestamp(until).astimezone():%Y-%m-%d %H:%M %Z}")
            wait_until(until)
            continue
        return r


# ------------------------------------------------------------------------------ manifest

def manifest_date(m):
    return m["generated_at"][:10]


def save_manifest(raw, out_dir=MANIFEST_DIR):
    """Save the manifest bytes verbatim as <generated_at date>.json. If a different manifest
    from the same day is already saved, the new one gets <date>T<HHMMSS>.json. Returns
    (parsed manifest, path)."""
    m = json.loads(raw)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{manifest_date(m)}.json"
    if path.exists() and path.read_bytes() != raw:
        stamp = m["generated_at"][:19].replace(":", "").replace("-", "")
        path = out_dir / f"{manifest_date(m)}T{stamp[9:15]}.json"
    if not path.exists() or path.read_bytes() != raw:
        path.write_bytes(raw)
    return m, path


def fetch_manifest(session, out_dir=MANIFEST_DIR):
    r = get(MANIFEST_URL, session)
    r.raise_for_status()
    return save_manifest(r.content, out_dir)


def select(manifest, want_open=False, want_sealed=False, names=()):
    """build_ids to download, in version order. Unknown names raise."""
    versions = manifest["versions"]
    unknown = [b for b in names if b not in versions]
    if unknown:
        raise SystemExit(f"not in the manifest: {', '.join(unknown)}")
    chosen = set(names)
    for b in versions:
        if (want_open and not is_sealed(b)) or (want_sealed and is_sealed(b)):
            chosen.add(b)
    return sorted(chosen, key=lambda b: (version_key(b) is None, version_key(b) or (), b))


def folder_for(build_id, date, root="."):
    root = pathlib.Path(root)
    return root / (SEALED_ROOT if is_sealed(build_id) else OPEN_ROOT) / date


def plan(manifest, builds):
    """(n files, bytes, runs) for the open and the sealed part of `builds`."""
    out = {}
    for side in ("open", "sealed"):
        bs = [b for b in builds if is_sealed(b) == (side == "sealed")]
        out[side] = (len(bs), sum(manifest["versions"][b]["bytes"] for b in bs),
                     sum(manifest["versions"][b]["runs"] for b in bs))
    return out


# ------------------------------------------------------------------------------ files

def pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def take_lock(folder):
    lock = folder / ".lock"
    if lock.exists():
        try:
            pid = int(lock.read_text().split()[0])
        except (ValueError, IndexError):
            pid = None
        if pid and pid != os.getpid() and pid_alive(pid):
            raise SystemExit(f"another download (pid {pid}) is writing to {folder}/; "
                             f"stop it first (pkill -f fetch_builds)")
    lock.write_text(f"{os.getpid()} {now().isoformat()}\n")
    return lock


def sha256_of(path, h=None):
    h = h or hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            h.update(chunk)
    return h


def download(build_id, entry, folder, session):
    """Download one build's file into `folder`. Returns 'skipped', 'ok' or 'bad'. Bytes are
    written as received (raw stream, no decoding): nothing here decompresses a file."""
    final = folder / f"{build_id}.jsonl.gz"
    part = final.with_name(final.name + ".part")
    want_sha, want_bytes = entry["sha256"], entry["bytes"]
    if final.exists():
        if final.stat().st_size == want_bytes and sha256_of(final).hexdigest() == want_sha:
            return "skipped"
        final.rename(final.with_name(final.name + ".bad"))      # stale or corrupt: keep aside
    h = hashlib.sha256()
    have = 0
    if part.exists():
        have = part.stat().st_size
        if have > want_bytes:
            part.unlink()
            have = 0
        else:
            sha256_of(part, h)
    url = BASE + entry["url"] if entry["url"].startswith("/") else entry["url"]
    attempts = 0
    while have < want_bytes:
        attempts += 1
        if attempts > MAX_ATTEMPTS:
            raise RuntimeError(f"{build_id}: gave up after {MAX_ATTEMPTS} attempts at "
                               f"{have:,} of {want_bytes:,} bytes (the .part is kept)")
        headers = {"Accept-Encoding": "identity"}
        if have:
            headers["Range"] = f"bytes={have}-"
        r = get(url, session, headers=headers, stream=True)
        if r.status_code == 200 and have:          # server ignored Range: start over
            h, have = hashlib.sha256(), 0
            part.unlink(missing_ok=True)
        elif r.status_code not in (200, 206):
            r.raise_for_status()
            raise RuntimeError(f"{build_id}: unexpected HTTP {r.status_code}")
        try:
            with open(part, "ab") as f:
                for chunk in r.raw.stream(CHUNK, decode_content=False):
                    f.write(chunk)
                    h.update(chunk)
                    have += len(chunk)
        except (requests.RequestException, OSError) as e:   # dropped connection: resume
            log(f"{build_id}: connection lost at {have:,} bytes ({type(e).__name__}); resuming")
            continue
        finally:
            r.close()
        if have < want_bytes and r.status_code in (200, 206):
            log(f"{build_id}: stream ended at {have:,} of {want_bytes:,} bytes; resuming")
    if have == want_bytes and h.hexdigest() == want_sha:
        part.rename(final)
        return "ok"
    part.rename(final.with_name(final.name + ".bad"))
    return "bad"


def run(builds, manifest, root=".", session=None):
    """Download `builds` (each into its open or sealed folder). Returns {build_id: status}."""
    session = session or requests.Session()
    date = manifest_date(manifest)
    status, locks = {}, {}
    try:
        for b in builds:
            folder = folder_for(b, date, root)
            folder.mkdir(parents=True, exist_ok=True)
            if folder not in locks:
                locks[folder] = take_lock(folder)
            e = manifest["versions"][b]
            try:
                status[b] = download(b, e, folder, session)
            except Exception as ex:                  # report, keep going with the others
                status[b] = "error"
                log(f"{b}: ERROR {type(ex).__name__}: {ex}", folder / "download.log")
                continue
            log(f"{b}: bytes {e['bytes']:,}, sha256 ok {status[b] in ('ok', 'skipped')}"
                f"{' (already had it)' if status[b] == 'skipped' else ''}, "
                f"manifest runs {e['runs']:,}", folder / "download.log")
    finally:
        for lock in locks.values():
            lock.unlink(missing_ok=True)
    return status


def gb(n):
    return f"{n / 1e9:.2f} GB"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--open", action="store_true", help=f"every build up to {SEALED_AFTER}")
    ap.add_argument("--sealed", action="store_true", help=f"every build after {SEALED_AFTER}")
    ap.add_argument("--builds", nargs="+", default=[], help="these build_ids")
    ap.add_argument("--manifest", type=pathlib.Path, help="use this saved manifest")
    ap.add_argument("--plan", action="store_true", help="print selection and sizes only")
    ap.add_argument("--root", default=".", help="folder that holds sts2_builds/, sts2_sealed/")
    ap.add_argument("--manifest-dir", type=pathlib.Path, default=MANIFEST_DIR,
                    help=f"where the fetched manifest is saved (default {MANIFEST_DIR})")
    a = ap.parse_args(argv)
    session = requests.Session()
    if a.manifest:
        raw = a.manifest.read_bytes()
        m, path = json.loads(raw), a.manifest
    else:
        m, path = fetch_manifest(session, a.manifest_dir)
    log(f"manifest {path} (generated {m['generated_at']}, {len(m['versions'])} versions)")
    if a.plan and not (a.open or a.sealed or a.builds):
        a.open = a.sealed = True
    builds = select(m, a.open, a.sealed, a.builds)
    p = plan(m, builds)
    date = manifest_date(m)
    for side, root in (("open", OPEN_ROOT), ("sealed", SEALED_ROOT)):
        n, nbytes, nruns = p[side]
        if n:
            log(f"{side}: {n} files, {gb(nbytes)}, {nruns:,} manifest runs -> {root / date}/")
    if a.plan or not builds:
        return 0
    status = run(builds, m, a.root, session)
    bad = sorted(b for b, s in status.items() if s in ("bad", "error"))
    log(f"done: {sum(s == 'ok' for s in status.values())} downloaded, "
        f"{sum(s == 'skipped' for s in status.values())} already complete, {len(bad)} failed"
        + (f" ({', '.join(bad)})" if bad else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
