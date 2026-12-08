# Claude Code Lead Orchestrator Handoff (`java-forge-mcp`)

## Role & Primary Entrypoint
`java-forge-mcp` is the deterministic, fail-closed Lead Orchestrator for `C:\Users\Nkara\air-ship-java` (NeoForge 1.21.1, Mojang mappings, Java 21).

**Always invoke `forge_run_pipeline`** as the primary entrypoint for code changes:
- Never write directly to `air-ship-java/src/`.
- All edits are staged in `.cascade_java/<run_id>/` with SHA-256 checksums in `pipeline_state.json`.
- Any gate failure triggers `ROLLBACK` -> `DLQ_HALT`.

## 9-State Pipeline
1. `PLAN_DECOMPOSE`
2. `PREFLIGHT_SYMBOL_CHECK` (blocks hallucinated classes, legacy 1.20 APIs, plural datapack folders, `/api/notes`)
3. `EXECUTE_CODEGEN`
4. `STATIC_AST_GATE` (includes `validate_structure_code` for `UPDATE_CLIENTS | UPDATE_KNOWN_SHAPE | UPDATE_SUPPRESS_DROPS`, swept AABB dry-run, `StructureTemplate` undo snapshot)
5. `COMPILE_AND_DATAGEN`
6. `VISUAL_RENDER_GATE`
7. `GAMETEST_EXECUTION_GATE`
8. `ATOMIC_COMMIT`
9. `RAG_MEMORY_COMMIT` (POSTs engineering notes to `/api/write` `{tag, body}` and Cora memories to `/api/cora/mind` `{channel, body, source, importance}`)

## GPU_LOCK & Worker Lifecycle
- Exclusive `GPU_LOCK` states: `CODER_8B` -> `VISION_VLM` -> `MC_CLIENT` (`nvidia-smi < 800 MB`) -> `RESIDENT_BRAIN_4B` (`:8082`).
- Always auto-reclaim Cora's resident brain (`:8082`) after tests complete.
