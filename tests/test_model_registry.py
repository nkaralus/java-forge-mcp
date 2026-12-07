import json
from pathlib import Path

import pytest

from java_forge_mcp.telemetry import model_registry as mr


class FakeOps(mr.ProcessOps):
    def __init__(self, procs=(), http=None, stubborn=False):
        self.procs, self.httpmap, self.killed, self.spawned, self.stubborn = list(procs), http or {}, [], [], stubborn

    def names(self):
        return list(self.procs)

    def kill(self, name):
        self.killed.append(name)
        if not self.stubborn:
            self.procs = [p for p in self.procs if p != name]

    def http(self, method, url, timeout=1.0):
        return self.httpmap.get((method, url))

    def spawn(self, argv):
        self.spawned.append(argv)


def discover(tmp_path, home, **kw):
    return mr.discover(home=home, env={}, ops=kw.pop('ops', FakeOps()), drive_root=tmp_path / 'drive', **kw)


def make_home(tmp_path, with_models=True):
    home = tmp_path / "home"
    models = home / "bedrock-settlement-runtime" / "tools" / "models"
    models.mkdir(parents=True)
    if with_models:
        for n in ("qwen2.5-3b-instruct-q4_k_m.gguf", "qwen2.5-coder-14b-instruct-q4_k_m.gguf", "other.gguf"):
            (models / n).write_bytes(b"x")
    return home


# ---- negative first
def test_missing_models_are_reported_missing_not_guessed(tmp_path):
    m = discover(tmp_path, make_home(tmp_path, False))
    assert all(w["status"] == "MISSING" and w["gguf_path"] is None for w in m["workers"].values())
    assert m["llama_server"]["status"] == "MISSING" or m["llama_server"]["path"]


def test_unrelated_gguf_is_not_matched_to_a_role(tmp_path):
    home = make_home(tmp_path)
    m = discover(tmp_path, home)
    assert m["workers"]["eyes"]["status"] == "MISSING"
    assert m["workers"]["brain"]["status"] == "FOUND"
    assert m["workers"]["coder"]["gguf_path"].endswith("qwen2.5-coder-14b-instruct-q4_k_m.gguf")


def test_lease_one_heavy_at_a_time():
    L = mr.VramLease()
    L.acquire("coder")
    with pytest.raises(mr.LeaseError):
        L.acquire("eyes")
    L.acquire("brain")                        # 9.0 + 2.5 = 11.5 fits the 11.5 GiB budget
    with pytest.raises(mr.LeaseError):
        L.acquire("bogus")


def test_image_is_exclusive_both_ways():
    L = mr.VramLease()
    L.acquire("brain")
    with pytest.raises(mr.LeaseError):
        L.acquire("image")
    L.release("brain")
    L.acquire("image")
    with pytest.raises(mr.LeaseError):
        L.acquire("brain")


def test_before_run_client_raises_when_llama_will_not_die():
    ops = FakeOps(procs=["llama-server.exe"], stubborn=True)
    with pytest.raises(mr.LeaseError):
        mr.before_run_client(ops)


def test_before_run_client_raises_when_invokeai_cache_fails():
    ops = FakeOps(http={("GET", mr.INVOKEAI_URL + "/api/v1/app/version"): 200,
                        ("POST", mr.INVOKEAI_URL + "/api/v2/models/empty_model_cache"): 500})
    with pytest.raises(mr.LeaseError):
        mr.before_run_client(ops)


def test_reclaim_is_loud_when_assets_missing(tmp_path):
    m = discover(tmp_path, make_home(tmp_path, False))
    with pytest.raises(mr.LeaseError):
        mr.VramLease().reclaim_brain(m, FakeOps())


def test_load_manifest_rejects_missing_and_wrong_schema(tmp_path):
    with pytest.raises(mr.LeaseError):
        mr.load_manifest(tmp_path / "nope.json")
    p = tmp_path / "m.json"
    p.write_text('{"schema": "x"}')
    with pytest.raises(mr.LeaseError):
        mr.load_manifest(p)


# ---- positive
def test_free_all_vram_stops_only_exact_llama_names():
    ops = FakeOps(procs=["llama-server.exe", "llama-server.exe", "llama-server-helper.exe", "Minecraft.Windows.exe"])
    r = mr.free_all_vram(ops)
    assert r["ok"] and r["stopped"] == ["llama-server.exe"] and "llama-server-helper.exe" in ops.procs


def test_before_run_client_ok_and_invokeai_cache_emptied():
    ops = FakeOps(procs=["llama-server.exe"], http={("GET", mr.INVOKEAI_URL + "/api/v1/app/version"): 200,
                                                      ("POST", mr.INVOKEAI_URL + "/api/v2/models/empty_model_cache"): 200})
    r = mr.before_run_client(ops)
    assert r["status"] == "FREE" and r["invokeai"]["cache_emptied"]


def test_reclaim_spawns_only_the_brain(tmp_path):
    home = make_home(tmp_path)
    exe = home / "llama.cpp" / "build" / "bin" / ("llama-server.exe" if mr.os.name == "nt" else "llama-server")
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"x")
    m = discover(tmp_path, home)
    ops = FakeOps()
    argv = mr.VramLease().reclaim_brain(m, ops)
    assert ops.spawned == [argv] and "8082" in argv and argv[argv.index("-m") + 1].endswith("qwen2.5-3b-instruct-q4_k_m.gguf")


def test_manifest_roundtrip_and_backup(tmp_path):
    m = discover(tmp_path, make_home(tmp_path))
    p = tmp_path / "out" / ".forge_models.json"
    p.parent.mkdir()
    mr.write_json_atomic(p, m)
    mr.write_json_atomic(p, m, backup=True)
    assert p.with_name(p.name + ".bak").is_file()
    assert mr.load_manifest(p)["target"]["minecraft"] == "1.21.1"


def test_template_has_no_local_paths_and_matches_committed_file():
    t = mr.template()
    blob = json.dumps(t)
    for bad in ("C:\\\\", "Users", "/home/", "Nkara", "nkara"):
        assert bad not in blob
    committed = Path(__file__).resolve().parent.parent / "docs" / "model_registry.template.json"
    assert json.loads(committed.read_text(encoding="utf-8")) == t, "run: python -m java_forge_mcp.telemetry.model_registry --template docs/model_registry.template.json"


def test_os_profile_scan_is_read_only_and_detects_drift(tmp_path):
    f = tmp_path / "os_profile.py"
    f.write_text('WORKER_PORTS = {8082: "router", 8081: "vision", 9999: "x"}\nGGUF_ROUTER = "a.gguf"\n')
    before = f.read_bytes()
    h = mr.parse_os_profile(f)
    assert h["worker_ports"][9999] == "x" and h["gguf_router"] == "a.gguf" and f.read_bytes() == before
    m = discover(tmp_path, make_home(tmp_path), os_profile=f)
    assert m["os_profile_hints"]["drift"]
