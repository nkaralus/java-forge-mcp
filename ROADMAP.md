# java-forge-mcp Roadmap

Target: **NeoForge 1.21.1** (Mojang mappings, Java 21). Hardware: RTX 5070 12 GB VRAM, 16 GB RAM, one heavy model at a time, `free_all_vram()` before `runClient`.

Status: **scaffold + Phase 2 starter schemas.** `grimoire/nodes.json` and `harness/blueprint_compiler.py` (validation + ASCII/Mermaid topology, 6 tests) exist under `java_forge_mcp/`. The MCP server itself is not written: the `java-forge-mcp` entry point (`java_forge_mcp.mcp.server:main`) is a placeholder. Each phase ends with a human review.

## Phase 1: Model Vault & `subnetbus` Telemetry Core (`telemetry/`)
- Discover the shared `.forge_models.json` (override `FORGE_MODELS_JSON`; template `docs/model_registry.template.json`); report each worker `up`, `down` or `MISSING`.
- VRAM lease manager: `free_all_vram()` before `runClient`, reclaim the `:8082` brain afterwards.
- `engine-telemetry-bus` virtual IP registry on `10.2.1.0/24` (hosts `.1-.9` reserved).
- `GI_1..GI_3` path/bounds write guards in front of every write; negative tests first.

## Phase 2: Blueprint Grimoire & Harness (`grimoire/` & `harness/`)
- Unreal-style node catalog `grimoire/nodes.json` (typed exec/data pins, locked params). Starter coverage:
  1. Moving multi-block vehicles/airships: 4,500-block capture, non-full `BlockState` rendering, 3D spoked Helm and Telegraph, chase camera, Level Hold, Cruise Mode, 90-degree docking.
  2. Broadside cannons, ballistics, hull integrity.
  3. AI-driven NPCs/crew and self-healing mod runtime (`TelemetryBridge.java`, virtual-thread `HttpClient` -> `:8082`).
- `harness/blueprint_compiler.py`: validates a graph against the catalog (unknown types/pins, pin type mismatch, locked params, capture limit, exec cycles) and renders ASCII/Mermaid topology. Next: Java emission through `:8080` slot filling.
- Open: catalog is a starter; pin types, per-node Java templates and the blueprint file format need review before codegen.

## Phase 3: Wireframe Vision (`vision/`)
- Pure-CPU `blender --background` with `BLENDER_WORKBENCH`: 2x2 multi-view wireframe-over-clay renderer with Set-of-Mark (SoM) axis/grid anchors -> Gemma 4 (`:8081`, `fold_system=True`) defect cards.
- Local image generation (`:9090`, `:8083` reserved) -> `Image.NEAREST` 16/32/64 px texture pipeline -> `models/block|item`, `blockstates`, `textures`.

## Phase 4: Atomic Cascade & Geometric Audits (`cascade/`)
- `.cascade_java/` SHA-256 atomic backups and rollback.
- Audits ahead of `compileJava` + `runGameTestServer` (`step(n_frames)`): hierarchical Swing-Twist quaternion joint envelopes; X/Y/Z planar slicing and swept negative-space clearance envelopes; residual change invariance (`residual == 0` outside the target domain); SSVDAG/bitboard collision; Generalized Winding Number watertightness; HKS symmetry drift; U*-index load-path checks.
- Each audit gets a specified algorithm, thresholds and negative tests before implementation: only the names are fixed so far.
- The cascade-godot reference repo was not found on disk; locate it or specify the journal format first.

## Phase 5: `mod_template/` & `air-ship-java` Port
- NeoForge 1.21.1 starter mod with `TelemetryBridge.java` plus optional `cora-sentinel` socket isolation.
- Register `java-forge-mcp` in `air-ship-java`; validate Fighter (485), Corvette (1,606) and Frigate (3,724) end-to-end.

## Open questions
- **Licensing:** this repo is MIT; `engine-telemetry-bus` is AGPL-3.0 (`mule-protocol` is Apache-2.0). Decide: keep MIT with the bus as a runtime dependency, relicense the bus, or license this repo AGPL.
- Missing local assets: Qwen 14B, Gemma 4 E4B and Qwen 3B GGUFs and `llama-server.exe` were not found on this machine.
