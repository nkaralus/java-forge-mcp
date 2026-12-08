# Claude Code Lead Orchestrator Handoff (`java-forge-mcp`)

## Role & entrypoint
`java-forge-mcp` is the deterministic, fail-closed lead orchestrator for `C:\Users\Nkara\air-ship-java` (NeoForge 1.21.1, Mojang mappings, Java 21).
Claude Code calls the MCP tool **`forge_run_pipeline`** (deferred: load it with ToolSearch `select:mcp__java-forge__forge_run_pipeline`) for every code change.

```
forge_run_pipeline(
  staged_writes={"src/main/java/.../Foo.java": "<full file contents>"},   # repo-relative, src/** or docs/** only
  repo_path="C:\\Users\\Nkara\\air-ship-java",                           # default: $JAVA_FORGE_REPO
  untouched_files=["src/main/java/.../Bar.java"],                         # must stay byte-identical (must exist)
  skip_gates=[],                                                          # explicit, recorded bypasses (gate states only)
  run_datagen=False,                                                      # True adds `gradlew runData` to COMPILE_AND_DATAGEN
)
```

## Guarantees (each has a test in `tests/test_lead_orchestrator.py`)
- **Shadow staging:** nothing is written to the repo before `ATOMIC_COMMIT`. Edits live in `.cascade_java/<run_id>/files/` with SHA-256 records in `pipeline_state.json`. Compile and GameTest run on a scratch overlay copy, never in the real tree.
- **Fail closed:** a gate with no handler FAILS. The only bypass is `skip_gates`, and it is written to the history as `skipped`. Without `skip_gates` the default run needs a working Gradle wrapper and a free GPU.
- **Write fence:** same allow/deny lists as ForgeBus (`WRITE_ALLOW`/`WRITE_DENY`): no traversal, absolute paths, `build/`, `.git/`, wrapper files.
- **Residual invariance:** the whole tree is hashed at the start; before and after promotion nothing outside the staged targets may differ. Baseline drift of a target since staging also aborts.
- **Rollback + DLQ:** any failure restores backups (hash-verified), then `DLQ_HALT` appends the failure to `.cascade_java/dlq.jsonl`.

## Pipeline states
1. `PLAN_DECOMPOSE`: non-empty plan, every path passes the write fence.
2. `PREFLIGHT_SYMBOL_CHECK`: atlas of the repo's own classes (`cascade/symbol_atlas.py`) + lint: hallucinated classes (`PlatformBridgeState`, `CoraHologramHands`), `new ResourceLocation(`, plural datapack folders (`recipes/`, `loot_tables/`, `tags/blocks/`, `tags/items/`, `advancements/`), dead endpoint `/api/notes`.
3. `EXECUTE_CODEGEN`: stage into the shadow dir.
4. `STATIC_AST_GATE`: checksum re-verify + lint again on the shadow files + structure laws for ship/hull/dock/landing Java files (`cascade/structure_guards.py`: `UPDATE_CLIENTS | UPDATE_KNOWN_SHAPE | UPDATE_SUPPRESS_DROPS`, AABB dry run, `StructureTemplate` undo snapshot). These are text heuristics, not a Java parser.
5. `COMPILE_AND_DATAGEN`: `gradlew compileJava` (+ `runData` if requested) on the overlay.
6. `VISUAL_RENDER_GATE`: `not_applicable` unless textures/models/blockstates are staged; then it needs a configured visual gate or an explicit skip.
7. `GAMETEST_EXECUTION_GATE`: `GPULockManager` frees VRAM (`free_all_vram`), requires `nvidia-smi < 800 MB`, runs `runGameTestServer` on the overlay, and ALWAYS restarts the `:8082` brain afterwards.
8. `ATOMIC_COMMIT`: residual check, promote, residual check again.
9. `RAG_MEMORY_COMMIT`: `POST /api/write {tag: "java-forge-verified", body}`. An offline RAG is reported (`mule_rag_ok: false`, SQLite keeps the note) and does not undo verified code.

## Mule RAG routes (verified in `mule-protocol/bridge/rag_server.py`)
- Engineering notes: `POST /api/write {tag, body}`. Cora's memories: `POST /api/cora/mind {channel, body, source, importance}` with channel one of `thought | insight | lore | house_rule | runtime_log`. Read: `GET /api/rag/query?q=`. `/api/notes` does not exist.

## Router mode & GPU
- `forge_router_plan` builds the `models.ini` preset from `~/.forge_models.json` and the `--models-preset ... --models-max 1` argv. Flags come from `llama-server --help`, cached by the binary's SHA-256; a build without router mode is refused. It spawns nothing.
- Verified against the local build: preset keys are CLI flags without dashes. `fold-system` makes the router refuse to start, so `fold_system` stays prompt-side (fold the system prompt into the first user turn for Gemma). `--models-max` is a CLI flag, not a preset key.
- Probes: no answer = `WORKER_OFFLINE`, 503 = `WORKER_WARMING`, 200 = `WORKER_READY`; any other status raises.
- Never start `runClient`/GameTest manually without `GPULockManager` (or `forge_vram_lease free_all`) first.

## Known limits
- `runData` is opt-in (`run_datagen=True`); the pipeline does not infer when datagen is needed.
- Structure laws are regex checks on source text. A real swept-AABB check needs the ship's block set at runtime (GameTest).
