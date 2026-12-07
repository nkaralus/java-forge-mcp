# java-forge-mcp

MCP server that forges **NeoForge 1.21.1** mods (Mojang mappings, Java 21) with local models, deterministic `engine-telemetry-bus` (`10.2.1.0/24`, `GI_1..GI_3`) gates, `.cascade_java/` SHA-256 atomic rollback, pure-CPU Blender Workbench SoM + Gemma 4 (`:8081`) visual audits, and closed-loop self-healing.

## Quickstart

```powershell
# 1. Install editable
pip install -e . --no-build-isolation --no-deps

# 2. Run tests
pytest -v

# 3. Start stdio MCP server
java-forge-mcp
```

## MCP Tools
- `forge_get_grimoire` — Inspect NeoForge 1.21.1 Blueprint nodes.
- `forge_compile_blueprint` — Validate node graphs and render ASCII/Mermaid topology.
- `forge_inspect_mesh` — Pure-CPU `BLENDER_WORKBENCH` 1024x1024 2x2 SoM render + optional Gemma 4 (`:8081`) defect card.
- `forge_generate_texture` — InvokeAI (`:9090`) + `Image.NEAREST` 16/32/64 px RGBA PNG pipeline.
- `forge_vram_lease` — 12 GB RTX 5070 VRAM lease (`status`, `free_all`, `reclaim_brain`).
- `forge_run_gametest` — `free_all_vram()` + headless `./gradlew runGameTestServer`.
- `forge_forge_and_heal` — Closed-loop Java 21 generation (`:8080`), `CascadeTransaction`, Gradle verification, and Mule RAG (`:8765` / SQLite) promotion.
