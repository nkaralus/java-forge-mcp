# java-forge-mcp Roadmap

Target: **NeoForge 1.21.1** (Mojang mappings, Java 21). Hardware: RTX 5070 12 GB VRAM, 16 GB RAM, one heavy model at a time, `free_all_vram()` before `runClient`.

Status: **Phase 1 and Phase 2 built** (31 tests green). `telemetry/model_registry.py` (model vault, manifest discovery, VRAM lease, `free_all_vram()`/`before_run_client()`), `telemetry/subnetbus_core.py` (`10.2.1.0/24` registry, Mule validation, GI_1..GI_3 plus write fence), `grimoire/nodes.json` and `harness/blueprint_compiler.py` exist under `java_forge_mcp/`. The MCP server itself is not written: the `java-forge-mcp` entry point (`java_forge_mcp.mcp.server:main`) is a placeholder. Each phase ends with a human review.

Scanner: checks every drive's known model folders plus Ollama, the HuggingFace cache and InvokeAI/ComfyUI/A1111/Forge installs (`--deep` walks whole drives); inventory table via `--inventory`; per-role `acquire` hints for anything MISSING.

License: **AGPL-3.0-only** (decided; matches `engine-telemetry-bus`).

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

## Known limits and open questions
- `subnetbus` bounds are 2-D (x, y, w, h): fine for plan-view footprints, not for 3-D vehicle clearance (Phase 4 needs its own 3-D geometry).
- VRAM `est_gib` figures in `model_registry.py` are budgeting estimates, not measurements; `free_all_vram()` and the lease are tested against fakes, not a live GPU.
- The lease only does bookkeeping; loading/unloading models is the caller's job.
- Missing local assets: Qwen 14B, Gemma 4 E4B and Qwen 3B GGUFs and `llama-server.exe` were not found on this machine.
