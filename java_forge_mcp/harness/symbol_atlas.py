"""Offline NeoForge 1.21.1 symbol & route atlas plus the pre-flight static linter (runs BEFORE javac).

The atlas is built from three read-only sources and written as JSON (default `.cascade_java/symbol_atlas.json`):
  * the target repo's own Java sources (package + top-level type names, data-pack namespaces),
  * the model manifest `~/.forge_models.json` (worker ports, mappings, loader),
  * the Mule RAG route table (routes are a vetted constant: the live server has no OpenAPI route to introspect).

`lint_source` / `lint_path` return every finding (never raise), `preflight` raises `PreflightError` on any finding.
Fail closed: a project import that is in neither the atlas nor the run's planned files is a hallucinated class.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set

ATLAS_SCHEMA = "java-forge-atlas/1"

# Verified live routes of Mule RAG (mule-protocol/bridge/rag_server.py). /api/notes does not exist.
MULE_ROUTES: Dict[str, List[str]] = {
    "/api/rag/query": ["GET"],
    "/api/write": ["POST"],
    "/api/delete": ["POST"],
    "/api/dedupe": ["POST"],
    "/api/bus": ["POST"],
    "/api/cora/mind": ["GET", "POST", "DELETE"],
    "/api/cora/mind/delete": ["POST"],
    "/api/cora/mind/migrate": ["POST"],
}
DEAD_ROUTES = ("/api/notes",)

# Names that look plausible but do not exist in air-ship-java or NeoForge 1.21.1.
HALLUCINATED_CLASSES = ("PlatformBridgeState", "CoraHologramHands")

LEGACY_API = (
    (re.compile(r"\bnew\s+ResourceLocation\s*\("), "legacy_resource_location",
     "`new ResourceLocation(...)` was removed in 1.21: use ResourceLocation.fromNamespaceAndPath()/parse()"),
    (re.compile(r"\bnet\.minecraftforge\."), "legacy_forge_package",
     "`net.minecraftforge.*` is Forge, not NeoForge: use net.neoforged.*"),
    (re.compile(r"\bForgeRegistries\."), "legacy_forge_registries",
     "`ForgeRegistries` is gone on NeoForge 1.21.1: use BuiltInRegistries / DeferredRegister"),
    (re.compile(r"<\s*think\s*>", re.IGNORECASE), "think_block", "model <think> block leaked into generated source"),
    (re.compile(r"\.join\s*\(\s*\)|Thread\s*\.\s*sleep\s*\("), "main_thread_blocking",
     "main-thread blocking call (.join() / Thread.sleep())"),
)

# 1.21 singularised these data-pack folders; the plural form is silently ignored.
PLURAL_DATAPACK_DIRS = {
    "recipes": "recipe", "loot_tables": "loot_table", "advancements": "advancement", "structures": "structure",
    "tags/blocks": "tags/block", "tags/items": "tags/item", "tags/entity_types": "tags/entity_type",
    "tags/fluids": "tags/fluid", "tags/game_events": "tags/game_event",
}

_RE_DEAD_ROUTE = re.compile("|".join(re.escape(r) + r"(?![\w/])" for r in DEAD_ROUTES))
_RE_MULE_URL = re.compile(r"(?:127\.0\.0\.1|localhost):8765(/[\w/\-.]*)")
_RE_IMPORT = re.compile(r"^\s*import\s+(?:static\s+)?([\w.]+)\s*;", re.MULTILINE)
_RE_PACKAGE = re.compile(r"^\s*package\s+([\w.]+)\s*;", re.MULTILINE)
_RE_TYPE = re.compile(r"^\s*(?:public\s+|final\s+|abstract\s+|sealed\s+|non-sealed\s+|static\s+)*(?:class|interface|enum|record|@interface)\s+(\w+)", re.MULTILINE)


class PreflightError(ValueError):
    """Raised loudly when the pre-flight linter finds a hallucinated symbol, legacy API, bad path or dead endpoint."""

    def __init__(self, findings: List["Finding"]):
        self.findings = findings
        super().__init__("pre-flight lint failed: " + "; ".join(f"{f.rule}@{f.where}:{f.line} {f.message}" for f in findings))


@dataclass(frozen=True)
class Finding:
    rule: str
    where: str
    line: int
    message: str


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ----------------------------------------------------------------------------- atlas
def build_atlas(repo_root: Path, manifest: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Scan `repo_root` (air-ship-java) offline and return the atlas dict. Nothing is fetched over the network."""
    repo_root = Path(repo_root).resolve()
    classes: Dict[str, str] = {}              # simple name -> fully qualified name
    packages: Set[str] = set()
    java_root = repo_root / "src" / "main" / "java"
    if java_root.is_dir():
        for p in sorted(java_root.rglob("*.java")):
            text = p.read_text(encoding="utf-8", errors="replace")
            pm = _RE_PACKAGE.search(text)
            if not pm:
                continue
            packages.add(pm.group(1))
            for name in _RE_TYPE.findall(text):
                classes.setdefault(name, f"{pm.group(1)}.{name}")
    namespaces: Dict[str, List[str]] = {}
    data_root = repo_root / "src" / "main" / "resources" / "data"
    if data_root.is_dir():
        for ns in sorted(d for d in data_root.iterdir() if d.is_dir()):
            namespaces[ns.name] = sorted(c.name for c in ns.iterdir() if c.is_dir())
    target = (manifest or {}).get("target", {"loader": "NeoForge", "minecraft": "1.21.1", "mappings": "Mojang", "java": 21})
    workers = {r: {"port": w.get("port"), "model": w.get("model")} for r, w in (manifest or {}).get("workers", {}).items()}
    mule_url = ((manifest or {}).get("services", {}).get("mule_rag", {}) or {}).get("url", "http://127.0.0.1:8765")
    return {
        "schema": ATLAS_SCHEMA,
        "target": target,
        "project": {"classes": classes, "packages": sorted(packages), "namespaces": namespaces,
                    "namespace_roots": sorted(packages)},
        "models": workers,
        "routes": {"base": mule_url, "live": MULE_ROUTES, "dead": list(DEAD_ROUTES)},
        "forbidden": {"hallucinated_classes": list(HALLUCINATED_CLASSES), "plural_datapack_dirs": PLURAL_DATAPACK_DIRS},
    }


def write_atlas(atlas: Dict[str, Any], path: Path) -> str:
    """Atomic write; returns the SHA-256 of the file so callers can pin the atlas used for a run."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(atlas, indent=2, sort_keys=True) + "\n").encode("utf-8")
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(raw)
    os.replace(tmp, path)
    return _sha(raw)


def load_atlas(path: Path) -> Dict[str, Any]:
    p = Path(path)
    if not p.is_file():
        raise PreflightError([Finding("atlas_missing", str(p), 0, "symbol atlas not built: run build_atlas/write_atlas first")])
    data = json.loads(p.read_text(encoding="utf-8"))
    if data.get("schema") != ATLAS_SCHEMA:
        raise PreflightError([Finding("atlas_schema", str(p), 0, f"unsupported atlas schema {data.get('schema')!r}")])
    return data


def planned_symbols(sources: Dict[str, str]) -> Dict[str, str]:
    """Types declared by this run's own planned Java files (they may be imported by sibling files before they exist on disk)."""
    out: Dict[str, str] = {}
    for text in sources.values():
        pm = _RE_PACKAGE.search(text)
        if pm:
            for name in _RE_TYPE.findall(text):
                out[name] = f"{pm.group(1)}.{name}"
    return out


# ----------------------------------------------------------------------------- linting
def _line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def lint_path(rel_path: str) -> List[Finding]:
    """Plural data-pack folders (`recipes/`, `loot_tables/`, `tags/blocks/` ...) are silently ignored by 1.21.1."""
    norm = rel_path.replace("\\", "/").lstrip("./")
    out: List[Finding] = []
    if ".." in norm.split("/"):
        out.append(Finding("path_traversal", rel_path, 0, "path escapes the project root"))
    m = re.search(r"(?:^|/)data/[^/]+/(.+)$", norm)
    if m:
        sub = m.group(1)
        for plural, singular in PLURAL_DATAPACK_DIRS.items():
            if sub == plural or sub.startswith(plural + "/"):
                out.append(Finding("plural_datapack_dir", rel_path, 0,
                                   f"`{plural}/` is silently ignored in 1.21.1: use `{singular}/`"))
    return out


def lint_source(rel_path: str, text: str, atlas: Dict[str, Any], planned: Optional[Dict[str, str]] = None) -> List[Finding]:
    """Lint one generated file (Java or JSON/text). Returns all findings; empty list means clean."""
    out = list(lint_path(rel_path))
    is_java = rel_path.endswith(".java")
    for rx, rule, msg in LEGACY_API:
        if rule in ("legacy_resource_location", "legacy_forge_package", "legacy_forge_registries", "main_thread_blocking") and not is_java:
            continue
        for m in rx.finditer(text):
            out.append(Finding(rule, rel_path, _line_of(text, m.start()), msg))
    for name in atlas.get("forbidden", {}).get("hallucinated_classes", HALLUCINATED_CLASSES):
        for m in re.finditer(rf"\b{re.escape(name)}\b", text):
            out.append(Finding("hallucinated_class", rel_path, _line_of(text, m.start()),
                               f"`{name}` does not exist in the project or NeoForge 1.21.1"))
    for m in _RE_DEAD_ROUTE.finditer(text):
        out.append(Finding("dead_endpoint", rel_path, _line_of(text, m.start()),
                           "`/api/notes` is a dead Mule RAG route: POST /api/write {tag, body} or /api/cora/mind"))
    live = atlas.get("routes", {}).get("live", MULE_ROUTES)
    for m in _RE_MULE_URL.finditer(text):
        route = m.group(1).rstrip("/") or "/"
        if route not in live and not any(route.startswith(r + "/") for r in live) and not _RE_DEAD_ROUTE.fullmatch(route):
            out.append(Finding("unknown_route", rel_path, _line_of(text, m.start()), f"`{route}` is not a Mule RAG route in the atlas"))
    if is_java:
        known = dict(atlas.get("project", {}).get("classes", {}))
        known.update(planned or {})
        pkgs = atlas.get("project", {}).get("packages", [])
        roots = {".".join(p.split(".")[:3]) for p in pkgs}      # e.g. com.nkaralus.airship
        for m in _RE_IMPORT.finditer(text):
            fq = m.group(1)
            if any(fq == r or fq.startswith(r + ".") for r in roots):
                simple = fq.rsplit(".", 1)[-1]
                if simple != "*" and known.get(simple) != fq and fq not in known.values():
                    out.append(Finding("unknown_project_class", rel_path, _line_of(text, m.start()),
                                       f"import `{fq}` is in no source file of the atlas or this run"))
    return out


def preflight(files: Dict[str, str], atlas: Dict[str, Any]) -> None:
    """Lint every planned file; raise PreflightError listing ALL findings (nothing reaches javac if any exist)."""
    planned = planned_symbols({k: v for k, v in files.items() if k.endswith(".java")})
    findings: List[Finding] = []
    for rel, text in files.items():
        findings.extend(lint_source(rel, text, atlas, planned))
    if findings:
        raise PreflightError(findings)
