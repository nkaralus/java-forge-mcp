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
    L.free_all(FakeOps())
    L.acquire("coder", FakeOps())
    with pytest.raises(mr.LeaseError):
        L.acquire("eyes")
    L.acquire("brain")                        # 7.0 + 3.3 = 10.3 fits the 11.5 GiB budget
    with pytest.raises(mr.LeaseError):
        L.acquire("bogus")


def test_qwen3_8b_coder_boots_only_after_free_all_vram_and_never_beside_minecraft():
    L = mr.VramLease()
    with pytest.raises(mr.LeaseError, match="free_all_vram"):
        L.acquire("coder", FakeOps())                         # nothing freed the GPU yet
    L.acquire("brain")
    with pytest.raises(mr.LeaseError, match="free_all_vram"):
        L.acquire("coder", FakeOps())                         # the brain still holds it
    ops = FakeOps(procs=["llama-server.exe", "javaw.exe"])
    rep = L.free_all(ops)                                     # kills llama-server, but Minecraft is still running
    assert rep["ok"] and rep["minecraft_running"] and L.held == {}
    with pytest.raises(mr.LeaseError, match="Minecraft"):
        L.acquire("coder", ops)
    L.free_all(FakeOps())
    L.acquire("coder", FakeOps())                             # clear GPU, no Minecraft: allowed
    L.release("coder")
    with pytest.raises(mr.LeaseError, match="free_all_vram"):
        L.acquire("coder", FakeOps())                         # one free_all authorises one boot


def test_new_gguf_models_resolve_with_zero_missing_and_the_right_launch_args(tmp_path):
    home = make_home(tmp_path, with_models=False)
    models = tmp_path / "drive" / "ai-models"
    touch(models / "gemma" / "google_gemma-4-E2B-it-Q4_K_M.gguf")
    touch(models / "qwen" / "Qwen_Qwen3-8B-Q4_K_M.gguf")
    touch(tmp_path / "drive" / "InvokeAI" / "Qwen_3_4b-Q6_K.gguf")
    m = discover(tmp_path, home)
    w = m["workers"]
    assert w["coder"]["status"] == "FOUND" and w["coder"]["gguf_path"].endswith("Qwen_Qwen3-8B-Q4_K_M.gguf") and w["coder"]["port"] == 8080
    assert w["eyes"]["status"] == "FOUND" and w["eyes"]["gguf_path"].endswith("google_gemma-4-E2B-it-Q4_K_M.gguf") and w["eyes"]["vision"] is False
    assert w["eyes"]["fold_system"] is True and w["eyes"]["args"] == "--no-mmap -c 2048" and w["eyes"]["extra_args"] == ["--no-mmap", "-c", "2048"]
    assert w["brain"]["status"] == "FOUND" and w["brain"]["gguf_path"].endswith("Qwen_3_4b-Q6_K.gguf") and w["brain"]["port"] == 8082
    assert w["coder"]["gated_by_free_all_vram"] is True
    assert [r for r in ("coder", "eyes", "brain") if w[r]["status"] == "MISSING"] == []
    # :8081 + :8082 together stay far below the 12 GB card, and the 8B alone also fits
    assert w["eyes"]["est_gib"] + w["brain"]["est_gib"] < mr.VRAM_GIB - 3.0 and w["coder"]["est_gib"] + w["brain"]["est_gib"] <= mr.VRAM_GIB - mr.HEADROOM_GIB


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


# ---- scanner: every drive, Ollama, HuggingFace, image installs, binaries
def touch(p, size=1):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x" * size)
    return p


def test_eyes_needs_model_and_mmproj_partial_when_only_one(tmp_path):
    home = make_home(tmp_path, False)
    touch(home / "bedrock-settlement-runtime" / "tools" / "models" / "gemma-4-E4B-it-Q4_0.gguf")
    m = discover(tmp_path, home)
    assert m["workers"]["eyes"]["status"] == "PARTIAL" and m["workers"]["eyes"]["mmproj_path"] is None
    touch(home / "bedrock-settlement-runtime" / "tools" / "models" / "mmproj-gemma-4-E4B-it-BF16.gguf")
    m = discover(tmp_path, home)
    assert m["workers"]["eyes"]["status"] == "FOUND" and m["workers"]["eyes"]["gguf"] == "gemma-4-E4B-it-Q4_0.gguf"


def test_mmproj_is_never_bound_as_the_model(tmp_path):
    home = make_home(tmp_path, False)
    touch(home / "bedrock-settlement-runtime" / "tools" / "models" / "mmproj-gemma-4-E4B-it-BF16.gguf")
    m = discover(tmp_path, home)
    assert m["workers"]["eyes"]["gguf_path"] is None and m["workers"]["eyes"]["status"] == "PARTIAL"


def test_coder_fallback_is_flagged_and_exact_name_wins(tmp_path):
    home = make_home(tmp_path, False)
    d = home / "bedrock-settlement-runtime" / "tools" / "models"
    touch(d / "deepseek-coder-7b.gguf", 10)
    m = discover(tmp_path, home)
    assert m["workers"]["coder"]["fallback"] and m["workers"]["coder"]["status"] == "FOUND"
    touch(d / "qwen2.5-coder-14b.gguf")
    assert "fallback" not in discover(tmp_path, home)["workers"]["coder"]


def test_other_drives_are_scanned(tmp_path):
    home = make_home(tmp_path, False)
    touch(tmp_path / "drive" / "mule_models" / "qwen2.5-3b-instruct-q4_k_m.gguf")
    assert discover(tmp_path, home)["workers"]["brain"]["status"] == "FOUND"


def test_ollama_manifest_without_blob_is_manifest_only_and_never_bound(tmp_path):
    home = make_home(tmp_path, False)
    man = home / ".ollama" / "models" / "manifests-v2" / "ollama.com" / "library" / "qwen2.5-coder" / "14b"
    man.parent.mkdir(parents=True)
    man.write_text(json.dumps({"layers": [{"mediaType": "application/vnd.ollama.image.model", "digest": "sha256:abc", "size": 9 * 2**30}]}))
    m = discover(tmp_path, home)
    assert m["ollama"]["models"][0]["status"] == "MANIFEST_ONLY" and m["workers"]["coder"]["status"] == "MISSING"
    touch(home / ".ollama" / "models" / "blobs" / "sha256-abc", 5)
    m = discover(tmp_path, home)
    assert m["ollama"]["models"][0]["status"] == "PRESENT" and m["workers"]["coder"]["gguf_path"].endswith("sha256-abc")


def test_image_install_preferred_drive_root_and_classification(tmp_path):
    home = make_home(tmp_path, False)
    for root in (tmp_path / "drive" / "InvokeAI", home / "invokeai"):
        touch(root / "invokeai.yaml")
        touch(root / "models" / "id1" / "z_image_turbo-Q4_K.gguf", 5)
    touch(tmp_path / "drive" / "InvokeAI" / "models" / "id2" / "Qwen_3_4b-Q6_K.gguf", 3)
    touch(tmp_path / "drive" / "InvokeAI" / "models" / "vae" / "ae.safetensors", 3)
    touch(tmp_path / "drive" / "InvokeAI" / "models" / "lora" / "style_lora.safetensors", 3)
    m = discover(tmp_path, home)
    img = m["workers"]["image"]
    assert img["gguf_path"].startswith(str(tmp_path / "drive" / "InvokeAI")) and len(img["installs"]) == 2
    assert img["text_encoders"] and img["vaes"] and img["loras"]
    assert any("z_image_turbo-Q4_K.gguf" in k for k in m["duplicates"])


def test_acquire_hints_present_when_missing_and_binary_is_not_copied_from_linux(tmp_path):
    m = discover(tmp_path, make_home(tmp_path, False))
    a = m["workers"]["coder"]["acquire"]
    assert "Qwen2.5-Coder-14B-Instruct-GGUF" in a["download"] and "/mnt/c/Users/home/" in a["linux_copy"]
    ls = m["llama_server"]["acquire"]
    assert ls["linux_copy"] is None and "ELF" in ls["note"] and "vulkan" in ls["download"]


def test_inventory_table_lists_binaries_and_missing(tmp_path):
    home = make_home(tmp_path)
    t = mr.format_inventory(discover(tmp_path, home))
    assert "llama-server: MISSING" in t and "ollama: MISSING" in t and "qwen2.5-3b-instruct-q4_k_m.gguf" in t


def test_deep_walk_skips_system_trees_and_finds_stray_models(tmp_path):
    touch(tmp_path / "drive" / "stuff" / "x" / "stray.gguf")
    touch(tmp_path / "drive" / "Windows" / "hidden.gguf")
    touch(tmp_path / "drive" / "node_modules" / "n.gguf")
    names = {p.name for p in mr.deep_walk([tmp_path / "drive"])}
    assert "stray.gguf" in names and "hidden.gguf" not in names and "n.gguf" not in names
    m = mr.discover(home=make_home(tmp_path, False), env={}, ops=FakeOps(), drive_root=tmp_path / "drive", deep=True)
    assert any(e["path"].endswith("stray.gguf") for e in m["inventory"])
