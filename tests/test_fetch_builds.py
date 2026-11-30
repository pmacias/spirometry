"""scripts/fetch_builds.py against a fake server: checksums, resume, skip, failures, 429,
open/sealed folders, raw bytes (no decoding). No network."""
import gzip
import hashlib
import importlib.util
import json
import pathlib

import pytest

SCRIPT = pathlib.Path(__file__).parent.parent / "scripts" / "fetch_builds.py"


@pytest.fixture
def fb(monkeypatch):
    spec = importlib.util.spec_from_file_location("fetch_builds", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "MIN_GAP", 0)
    monkeypatch.setattr(mod, "CHUNK", 7)
    waits = []
    monkeypatch.setattr(mod, "wait_until", lambda t: waits.append(t))
    mod.waits = waits
    return mod


FILES = {b: gzip.compress(f'{{"build_id": "{b}", "run_hash": "x{i}"}}\n'.encode() * (i + 3))
         for i, b in enumerate(["v0.107.0-rc.1", "v0.107.1-rc.2", "v0.107.1",
                                "v0.108.0-rc.1", "v0.113.0-rc.8"])}


def manifest(files=FILES, generated="2026-11-30T08:39:56Z"):
    return {"generated_at": generated, "runs": 99, "bytes": 1, "sha256": "0" * 64,
            "versions": {b: {"runs": len(d), "bytes": len(d),
                             "sha256": hashlib.sha256(d).hexdigest(),
                             "url": f"/exports/runs-{b}.jsonl.gz", "data_through": "x"}
                         for b, d in files.items()}}


class Raw:
    def __init__(self, body, cut=None):
        self.body, self.cut = body, cut

    def stream(self, n, decode_content=True):
        assert decode_content is False          # bytes are never decoded
        body = self.body if self.cut is None else self.body[:self.cut]
        for i in range(0, len(body), n):
            yield body[i:i + n]


class Resp:
    def __init__(self, status, body=b"", headers=None, cut=None):
        self.status_code, self.headers = status, headers or {}
        self.content, self.raw = body, Raw(body, cut)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def close(self):
        pass


class Server:
    """Serves FILES by URL; `script` maps URL -> list of canned responses used first."""
    def __init__(self, files=FILES, script=None, honor_range=True, man=None):
        self.files, self.script, self.honor_range = files, script or {}, honor_range
        self.calls, self.man = [], man

    def get(self, url, timeout=None, headers=None, stream=False):
        headers = headers or {}
        self.calls.append((url, dict(headers)))
        if self.script.get(url):
            return self.script[url].pop(0)
        if url.endswith("/manifest"):
            return Resp(200, json.dumps(self.man or manifest()).encode())
        b = url.split("/runs-")[1][:-len(".jsonl.gz")]
        body = self.files[b]
        rng = headers.get("Range")
        if rng and self.honor_range:
            start = int(rng.split("=")[1].rstrip("-"))
            return Resp(206, body[start:])
        return Resp(200, body)


def test_open_and_sealed_go_to_their_folders(fb, tmp_path):
    m = manifest()
    builds = fb.select(m, want_open=True)
    assert builds == ["v0.107.0-rc.1", "v0.107.1-rc.2", "v0.107.1"]
    assert fb.select(m, want_sealed=True) == ["v0.108.0-rc.1", "v0.113.0-rc.8"]
    status = fb.run(fb.select(m, True, True), m, tmp_path, Server())
    assert set(status.values()) == {"ok"}
    for b, d in FILES.items():
        side = "sts2_sealed" if b in ("v0.108.0-rc.1", "v0.113.0-rc.8") else "sts2_builds"
        f = tmp_path / side / "2026-11-30" / f"{b}.jsonl.gz"
        assert f.read_bytes() == d
    assert not list(tmp_path.rglob(".lock")) and not list(tmp_path.rglob("*.part"))
    log = (tmp_path / "sts2_sealed" / "2026-11-30" / "download.log").read_text()
    assert "v0.113.0-rc.8: bytes" in log and "sha256 ok True" in log and "manifest runs" in log


def test_named_build_goes_by_seal_not_by_flag(fb, tmp_path):
    m = manifest()
    fb.run(fb.select(m, names=["v0.113.0-rc.8"]), m, tmp_path, Server())
    assert (tmp_path / "sts2_sealed/2026-11-30/v0.113.0-rc.8.jsonl.gz").exists()
    assert not (tmp_path / "sts2_builds").exists()
    with pytest.raises(SystemExit):
        fb.select(m, names=["v9.9.9"])


def test_skip_when_checksum_matches_and_replace_when_not(fb, tmp_path):
    m, srv = manifest(), Server()
    b = "v0.107.1"
    assert fb.run([b], m, tmp_path, srv) == {b: "ok"}
    n = len(srv.calls)
    assert fb.run([b], m, tmp_path, srv) == {b: "skipped"}
    assert len(srv.calls) == n                      # no request for a complete file
    f = tmp_path / "sts2_builds/2026-11-30" / f"{b}.jsonl.gz"
    f.write_bytes(b"corrupt")
    assert fb.run([b], m, tmp_path, srv) == {b: "ok"}
    assert f.read_bytes() == FILES[b] and f.with_name(f.name + ".bad").exists()


def test_resume_a_part_with_range(fb, tmp_path):
    m, b = manifest(), "v0.107.1"
    folder = tmp_path / "sts2_builds/2026-11-30"
    folder.mkdir(parents=True)
    (folder / f"{b}.jsonl.gz.part").write_bytes(FILES[b][:10])
    srv = Server()
    assert fb.run([b], m, tmp_path, srv) == {b: "ok"}
    assert srv.calls[-1][1]["Range"] == "bytes=10-"
    assert (folder / f"{b}.jsonl.gz").read_bytes() == FILES[b]


def test_resume_when_server_ignores_range_restarts(fb, tmp_path):
    m, b = manifest(), "v0.107.1"
    folder = tmp_path / "sts2_builds/2026-11-30"
    folder.mkdir(parents=True)
    (folder / f"{b}.jsonl.gz.part").write_bytes(FILES[b][:10])
    assert fb.run([b], m, tmp_path, Server(honor_range=False)) == {b: "ok"}
    assert (folder / f"{b}.jsonl.gz").read_bytes() == FILES[b]


def test_short_stream_is_resumed(fb, tmp_path):
    m, b = manifest(), "v0.107.1"
    url = fb.BASE + f"/exports/runs-{b}.jsonl.gz"
    srv = Server(script={url: [Resp(200, FILES[b], cut=9)]})
    assert fb.run([b], m, tmp_path, srv) == {b: "ok"}
    assert srv.calls[-1][1]["Range"] == "bytes=9-"


def test_checksum_failure_kept_as_bad_and_others_continue(fb, tmp_path):
    files = dict(FILES)
    m = manifest()
    d = bytearray(files["v0.107.1"])
    d[len(d) // 2] ^= 0xFF                                       # same size, wrong bytes
    files["v0.107.1"] = bytes(d)
    status = fb.run(["v0.107.0-rc.1", "v0.107.1", "v0.107.1-rc.2"], m, tmp_path, Server(files))
    assert status == {"v0.107.0-rc.1": "ok", "v0.107.1": "bad", "v0.107.1-rc.2": "ok"}
    folder = tmp_path / "sts2_builds/2026-11-30"
    assert (folder / "v0.107.1.jsonl.gz.bad").exists()
    assert not (folder / "v0.107.1.jsonl.gz").exists()


def test_http_error_reported_and_others_continue(fb, tmp_path):
    m = manifest()
    url = fb.BASE + "/exports/runs-v0.107.1-rc.2.jsonl.gz"
    status = fb.run(["v0.107.1-rc.2", "v0.107.1"], m, tmp_path,
                    Server(script={url: [Resp(404)]}))
    assert status == {"v0.107.1-rc.2": "error", "v0.107.1": "ok"}
    assert "ERROR" in (tmp_path / "sts2_builds/2026-11-30/download.log").read_text()


def test_429_waits_by_retry_after_on_the_wall_clock(fb, tmp_path):
    m, b = manifest(), "v0.107.1"
    url = fb.BASE + f"/exports/runs-{b}.jsonl.gz"
    srv = Server(script={url: [Resp(429, headers={"Retry-After": "3600"}),
                               Resp(503, headers={"Retry-After": "60"})]})
    t0 = fb.time.time()
    assert fb.run([b], m, tmp_path, srv) == {b: "ok"}
    big = [w for w in fb.waits if w - t0 > 30]
    assert len(big) == 2 and 3590 < big[0] - t0 < 3610 and 50 < big[1] - t0 < 70


def test_lock_refuses_a_second_live_process(fb, tmp_path):
    folder = tmp_path / "f"
    folder.mkdir()
    (folder / ".lock").write_text("1 2026-11-30\n")          # pid 1 is always alive
    with pytest.raises(SystemExit, match="another download"):
        fb.take_lock(folder)


def test_manifest_saved_verbatim_by_date(fb, tmp_path):
    raw = json.dumps(manifest(), indent=1).encode()
    m, p = fb.save_manifest(raw, tmp_path)
    assert p.name == "2026-11-30.json" and p.read_bytes() == raw
    assert fb.save_manifest(raw, tmp_path)[1] == p                   # same content: same file
    raw2 = json.dumps(manifest(generated="2026-11-30T20:01:02Z")).encode()
    _, p2 = fb.save_manifest(raw2, tmp_path)
    assert p2.name == "2026-11-30T200102.json" and p.read_bytes() == raw


def test_main_plan_prints_sizes_without_downloading(fb, tmp_path, capsys, monkeypatch):
    path = tmp_path / "m.json"
    path.write_text(json.dumps(manifest()))
    monkeypatch.chdir(tmp_path)
    assert fb.main(["--plan", "--manifest", str(path)]) == 0
    out = capsys.readouterr().out
    assert "open: 3 files" in out and "sealed: 2 files" in out
    assert not (tmp_path / "sts2_builds").exists()


def test_sealed_files_never_decompressed():
    src = SCRIPT.read_text()
    assert "import gzip" not in src and "gzip." not in src and "decode_content=False" in src
