"""Blueprint compiler front end: validate a node graph against grimoire/nodes.json and draw its topology.

A blueprint is {"nodes": [{"id", "type", "params"?}], "edges": [{"from": "node.pin", "to": "node.pin"}]}.
Validation fails closed and returns every error. Code generation (Java via Qwen) is a later phase.
CLI: python -m java_forge_mcp.harness.blueprint_compiler blueprint.json [--mermaid]
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List

CATALOG_PATH = Path(__file__).resolve().parent.parent / "grimoire" / "nodes.json"
_ID = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")


class BlueprintError(Exception):
    def __init__(self, errors: List[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


def load_catalog(path: Path = CATALOG_PATH) -> Dict[str, Any]:
    cat = json.loads(path.read_text(encoding="utf-8"))
    types, seen = set(cat["pin_types"]), set()
    for n in cat["nodes"]:
        if n["id"] in seen:
            raise BlueprintError([f"catalog: duplicate node type {n['id']}"])
        seen.add(n["id"])
        if n["category"] not in cat["categories"]:
            raise BlueprintError([f"catalog: {n['id']} has unknown category {n['category']}"])
        for pin in n["inputs"] + n["outputs"]:
            if pin["type"] not in types:
                raise BlueprintError([f"catalog: {n['id']}.{pin['name']} has unknown pin type {pin['type']}"])
    return {"meta": cat, "nodes": {n["id"]: n for n in cat["nodes"]}}


def _pin(spec: Any, side: str) -> tuple:
    if not isinstance(spec, str) or spec.count(".") != 1:
        return None, None
    return tuple(spec.split("."))


def validate(bp: Dict[str, Any], catalog: Dict[str, Any]) -> None:
    errs: List[str] = []
    nodes: Dict[str, Dict[str, Any]] = {}
    for n in bp.get("nodes", []):
        nid, typ = n.get("id"), n.get("type")
        if not isinstance(nid, str) or not _ID.fullmatch(nid):
            errs.append(f"bad node id {nid!r}")
        elif nid in nodes:
            errs.append(f"duplicate node id {nid}")
        elif typ not in catalog["nodes"]:
            errs.append(f"{nid}: unknown node type {typ!r}")
        else:
            nodes[nid] = n
            spec = catalog["nodes"][typ].get("params", {})
            for k, v in n.get("params", {}).items():
                if k not in spec:
                    errs.append(f"{nid}: unknown param {k}")
                    continue
                s = spec[k]
                if s.get("locked") and v != s["default"]:
                    errs.append(f"{nid}: param {k} is locked to {s['default']!r}")
                if "max" in s and isinstance(v, (int, float)) and v > s["max"]:
                    errs.append(f"{nid}: param {k}={v} exceeds max {s['max']}")
                if "enum" in s and v not in s["enum"]:
                    errs.append(f"{nid}: param {k}={v!r} not in {s['enum']}")
    fed: Dict[str, str] = {}
    exec_edges: Dict[str, List[str]] = {}
    for e in bp.get("edges", []):
        (fn, fp), (tn, tp) = _pin(e.get("from"), "out"), _pin(e.get("to"), "in")
        if fn is None or tn is None:
            errs.append(f"malformed edge {e!r}")
            continue
        if fn not in nodes or tn not in nodes:
            errs.append(f"edge {fn}.{fp}->{tn}.{tp}: unknown node")
            continue
        outs = {p["name"]: p["type"] for p in catalog["nodes"][nodes[fn]["type"]]["outputs"]}
        ins = {p["name"]: p["type"] for p in catalog["nodes"][nodes[tn]["type"]]["inputs"]}
        if fp not in outs or tp not in ins:
            errs.append(f"edge {fn}.{fp}->{tn}.{tp}: unknown pin")
            continue
        if outs[fp] != ins[tp]:
            errs.append(f"edge {fn}.{fp}->{tn}.{tp}: type mismatch {outs[fp]} -> {ins[tp]}")
            continue
        if ins[tp] != "exec":
            if f"{tn}.{tp}" in fed:
                errs.append(f"{tn}.{tp}: fed by both {fed[f'{tn}.{tp}']} and {fn}.{fp}")
            fed[f"{tn}.{tp}"] = f"{fn}.{fp}"
        else:
            exec_edges.setdefault(fn, []).append(tn)
    state: Dict[str, int] = {}

    def dfs(u: str) -> bool:
        state[u] = 1
        for v in exec_edges.get(u, []):
            if state.get(v) == 1 or (state.get(v) is None and dfs(v)):
                return True
        state[u] = 2
        return False
    if any(state.get(u) is None and dfs(u) for u in list(exec_edges)):
        errs.append("exec flow contains a cycle")
    if errs:
        raise BlueprintError(errs)


def to_ascii(bp: Dict[str, Any], catalog: Dict[str, Any]) -> str:
    lines = []
    for n in bp["nodes"]:
        t = catalog["nodes"][n["type"]]
        lines.append(f"[{n['id']}] {t['title']} <{n['type']}>")
        for e in bp.get("edges", []):
            if e["from"].startswith(n["id"] + "."):
                lines.append(f"   {e['from'].split('.')[1]} --> {e['to']}")
    return "\n".join(lines)


def to_mermaid(bp: Dict[str, Any], catalog: Dict[str, Any]) -> str:
    out = ["flowchart LR"]
    for n in bp["nodes"]:
        out.append(f'  {n["id"]}["{catalog["nodes"][n["type"]]["title"]}"]')
    for e in bp.get("edges", []):
        (fn, fp), (tn, tp) = e["from"].split("."), e["to"].split(".")
        out.append(f"  {fn} -->|{fp} to {tp}| {tn}")
    return "\n".join(out)


def main(argv: List[str] = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        print(__doc__)
        return 2
    cat = load_catalog()
    bp = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    try:
        validate(bp, cat)
    except BlueprintError as ex:
        for m in ex.errors:
            print("REJECTED:", m)
        return 1
    print(to_mermaid(bp, cat) if "--mermaid" in argv else to_ascii(bp, cat))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
