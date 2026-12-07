import json

import pytest
from subnetbus import AABB

from java_forge_mcp.telemetry import subnetbus_core as sc


@pytest.fixture
def bus(tmp_path):
    root = tmp_path / "mod"
    (root / "src").mkdir(parents=True)
    return sc.ForgeBus(root, mountpoints=[])


def block(bus, op="emit_java", **over):
    b = {"frame_id": "0x0001", "time_slot": "SLOT_3_EXECUTE", "subnet": sc.FORGE_SUBNET, "op": op, "target": "%Repo",
         "ref": bus.registry.get("%Repo").ip, "exclude": list(sc.STANDARD_EXCLUDES)}
    b.update(over)
    return b


def raw(b):
    return json.dumps(b, separators=(",", ":"))


def rejected(bus, b, code, paths=("src/A.java",), op="write", **kw):
    with pytest.raises(sc.GateRejected) as e:
        bus.gate(b, paths, op, **kw)
    assert e.value.code == code, (e.value.gate, e.value.code, e.value.detail)


# ---- negative first
def test_fence_denies_build_and_wrapper_and_jars(bus):
    for p in ("build/classes/A.class", "gradlew", "gradle/wrapper/x.properties", "libs/x.jar", "run/logs/l"):
        rejected(bus, block(bus), "FENCE_DENY", paths=(p,))
    for p in (".git/config", ".cascade_java/r/a"):          # dot-directories: subnetbus' own segment rule rejects them first
        rejected(bus, block(bus), "PATH_SEGMENT", paths=(p,))


def test_fence_denies_unlisted_write_but_allows_read(bus):
    rejected(bus, block(bus), "FENCE_NOT_ALLOWED", paths=("secrets.txt",))
    bus.gate(block(bus), ("src/exists_or_not.java",), "read")


def test_traversal_and_absolute_paths_rejected(bus):
    with pytest.raises(sc.GateRejected):
        bus.gate(block(bus), ("src/../../etc/x",), "write")
    with pytest.raises(sc.GateRejected):
        bus.gate(block(bus), ("/etc/passwd",), "write")


def test_wrong_subnet_and_wrong_ref_rejected(bus):
    rejected(bus, block(bus, subnet="10.9.9.0/24"), "WRONG_SUBNET")
    with pytest.raises(sc.GateRejected) as e:
        bus.gate(block(bus, ref="10.2.1.200"), ("src/A.java",), "write")
    assert e.value.gate == "GI_1"


def test_unknown_target_rejected(bus):
    with pytest.raises(sc.GateRejected) as e:
        bus.gate(block(bus, target="%Ghost"), ("src/A.java",), "write")
    assert e.value.gate == "GI_1"


def test_mule_rejects_prose_fences_unknown_op_and_task_swap(bus):
    exp = bus.expected("0x0001", "emit_java")
    good = block(bus)
    for bad in ("Sure! " + raw(good), "```json\n" + raw(good) + "\n```", raw(block(bus, op="rm_rf")),
                raw(block(bus, op="write_file")),            # valid op, but not the op the harness asked for
                raw(block(bus, extra="x"))):
        with pytest.raises(sc.TaskRejected):
            bus.validate_reply(bad, exp)


def test_overlap_rejected_for_solid_node(tmp_path):
    root = tmp_path / "mod"
    (root / "src").mkdir(parents=True)
    bus = sc.ForgeBus(root, mountpoints=[])
    bus.registry.allocate("%Hull", sc.FORGE_SUBNET, kind="vehicle", bounds=AABB(0, 0, 10, 10))
    ref = bus.registry.get("%Hull").ip
    bus.registry.allocate("%Deck", sc.FORGE_SUBNET, kind="vehicle", bounds=AABB(20, 0, 10, 10))
    b = block(bus, target="%Hull", ref=ref)
    with pytest.raises(sc.GateRejected):
        bus.gate(b, bounds=AABB(18, 0, 10, 10))
    bus.gate(b, bounds=AABB(0, 20, 10, 10))


def test_toctou_registry_change_invalidates_verdict(bus):
    v = bus.gate(block(bus), ("src/A.java",), "write")
    assert bus.commit_still_valid(v)
    bus.registry.allocate("%New", sc.FORGE_SUBNET)
    assert not bus.commit_still_valid(v)


# ---- positive
def test_infra_hosts_reserved_and_workers_allocated(bus):
    for n in ("%Coder", "%Eyes", "%Brain", "%Image", "%Repo"):
        ip = bus.registry.get(n).ip
        assert ip.startswith("10.2.1.") and int(ip.rsplit(".", 1)[1]) >= 10


def test_admit_happy_path(bus):
    exp = bus.expected("0x0001", "emit_java")
    v = bus.admit(raw(block(bus)), exp, ("src/main/java/Ship.java",), "write")
    assert v.ok


def test_eyes_messages_fold_system_others_do_not(bus):
    eyes = bus.messages("audit this wireframe", "%Eyes", "0x0002", "audit_wireframe")
    coder = bus.messages("emit a block class", "%Coder", "0x0003", "emit_java")
    assert all(m["role"] != "system" for m in eyes)
    assert coder[0]["role"] == "system"
