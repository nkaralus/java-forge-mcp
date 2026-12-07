# java-forge-mcp Roadmap

Status: **scaffold only** (this commit). No server code exists yet; `java-forge-mcp = java_forge_mcp.mcp.server:main` in `pyproject.toml` is a placeholder until Phase 1/2 land. Each phase ends with a human review.

## Phase 1: Model Vault & `subnetbus` Telemetry Core (`telemetry/`)
- Discover `~/.forge_models.json` (override `FORGE_MODELS_JSON`); validate against `docs/model_registry.template.json`; report each worker as `up`, `down` or `MISSING` honestly.
- VRAM lease manager: one heavy model at a time, `free_all_vram()` before `runClient`, reclaim the `:8082` tier afterwards.
- `10.2.1.0/24` virtual IP registry on `subnetbus` (hosts `.1-.9` reserved).
- `GI_1..GI_3` write guards wired in front of every filesystem write; negative tests first.
- Exit: gates reject traversal, out-of-subnet refs and protected paths in tests.

## Phase 2: Headless Blender Wireframe Studio & Image Gen (`vision/` & `handlers/`)
- `blender --background` with `BLENDER_WORKBENCH`: wireframe-over-clay multi-view renderer -> Gemma 4 Vision (`:8081`, `fold_system=True`, `MuleValidator`) audit gate.
- Local image generation (`:9090` InvokeAI, `:8083` reserved) -> `Image.NEAREST` downscaler (16/32/64 px) -> compiler for `models/block/*.json`, `models/item/*.json`, `blockstates/*.json`, `textures/**/*.png`.
- Exit: a sample block goes prompt -> texture -> model JSON -> Gemma-approved preview with no placeholder cubes.

## Phase 3: Atomic Cascade & Headless Gradle/GameTest Gate (`cascade/`)
- `.cascade_java/` journaled staging, SHA-256 backups and rollback.
- Stage 1: `compileJava` + Gemma wireframe check. Stage 2: `runGameTestServer` with 30-tick runtime fixtures.
- Rollback on compile, Blender, Gemma or GameTest failure.
- Note: the cascade-godot reference repo was not found on disk when this was scaffolded; locate it or specify the journal format before starting this phase.

## Phase 4: AI-Native `mod_template/` (`TelemetryBridge.java`)
- NeoForge / Fabric 1.21.1 base skeleton with a Java 21 virtual-thread `HttpClient` bridging live world state to `engine-telemetry-bus` and Qwen 3B (`:8082`).
- In-game NPC/entity cognition, `/forge ask`, self-healing exception telemetry; optional `cora-sentinel` cgroup isolation.

## Phase 5: `air-ship-java` First Real Port & Verification
- Register `java-forge-mcp` in `air-ship-java` and validate the full Fighter (485 blocks), Corvette (1,606 blocks) and Frigate (3,724 blocks) port end-to-end through both cascade stages.

## Open questions
- **Licensing:** this repo is MIT, but `engine-telemetry-bus` is AGPL-3.0-or-later (`mule-protocol` is Apache-2.0). Depending on AGPL code makes distributed combined works subject to AGPL terms. Decide: keep MIT and treat the bus as an optional/runtime dependency, relicense the bus, or license this repo AGPL.
- Missing local assets: Qwen 14B, Gemma 4 E4B and Qwen 3B GGUFs and `llama-server.exe` were not found on this machine.
