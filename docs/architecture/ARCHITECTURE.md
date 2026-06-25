# Dell Boomi → Mule 4 Migration Accelerator
## Architecture & Developer Reference

**Version:** 2.5.0 | **Built on:** Dell Boomi → Mule 4 Accelerator 1.0 | **Source:** Boomi → **Target:** MuleSoft 4.x

---

## 1. Design Philosophy

### 1.1 The Dell Boomi → Mule 4 Composability Contract

```
Boomi Package (.zip / .component)
        ↓  [BoomiSourcePlugin — deterministic parse]
Canonical IR  (IntermediateRepresentation)
        ↓  [Planner + Design + Validator — NO LLM]
        ↓  [LLM Model Router — Gemini only, Generator + Fixer tasks]
        ├── DataWeave / Groovy / Flow XML → BOOMI_MULE_GEMINI_MODEL (Generator)
        └── Validation fix               → BOOMI_MULE_GEMINI_MODEL (Fixer; fallback: config.GEMINI_FALLBACK_MODEL)
        ↓  [MuleSoft Target Plugin — generate artifacts]
MuleSoft 4.x Project (ZIP)
        ↓  [Governance — JSON+HTML per phase]
Traceability Matrix + Scorecard
```

### 1.2 Agent vs LLM Policy (Stage 1)

| Component | LLM? | Role |
|---|---|---|
| **PlannerAgent** | No | Builds `MigrationTask[]` from IR + complexity rules |
| **Design** (complexity, connectors, risk rules) | No | Flags `requires_ai`, manual intervention |
| **Validator** (IR + artifact checks) | No | Schema/XML/DW checks |
| **Generator** (DW, flows, Groovy inference) | **Yes — Gemini** | `dataweave_generation`, `flow_xml_generation`, `groovy_analysis` |
| **Fixer** | **Yes — Gemini** | `validation_fix` after failed validation (≤3 retries) |
| RAML / MUnit / POM / global config | No | Templates + IR-driven generators |

**Golden rule:** Deterministic first. LLM only inside Generator/Fixer paths when pattern match fails or complexity threshold is met. Calls are cached (SHA-256), budget-capped (`max_llm_calls_per_project`), and logged.

---

## 2. Deterministic vs LLM Decision Matrix

| Agent / Task | Mode | LLM model |
|---|---|---|
| Process/Shape Discovery | Deterministic | — |
| Connector Mapping (registry) | Deterministic | — |
| Complexity Scoring | Deterministic | — |
| Architecture notes | Deterministic | — |
| Risk / gap / test strategy | **Removed** (rules only if needed) | — |
| RAML Contract | Deterministic | — |
| MUnit scaffolding | Deterministic | — |
| DataWeave (simple) | Deterministic | — |
| DataWeave (complex) / Groovy | **LLM — Generator** | `BOOMI_MULE_GEMINI_MODEL` (env) |
| Flow XML (complexity ≥ 7) | **LLM — Generator** | same |
| Post-validation repair | **LLM — Fixer** | same (+ env fallback) |

---

## 3. LLM Model Router (environment-driven)

**Models are not configured in YAML.** Set these in `.env`:

| Variable | Required | Default | Purpose |
|----------|----------|---------|---------|
| `GOOGLE_API_KEY` | Yes | — | Gemini API authentication |
| `BOOMI_MULE_GEMINI_MODEL` | No | `gemini-3.5-flash` | **Primary** for all Generator + Fixer tasks |
| `core/llm/config.py` → `GEMINI_FALLBACK_MODEL` | — | `gemini-3-flash-preview` | **Fixed fallback** (not env) |
| `BOOMI_MULE_GEMINI_MAX_OUTPUT_TOKENS` | No | `8192` | Max output tokens per call |
| `BOOMI_MULE_MAX_LLM_CALLS_PER_PROJECT` | No | `300` | Budget cap |

**No YAML for LLM or connectors.** JSON + env only:

| File | Purpose |
|------|---------|
| `config/connectors_mapping.json` | Mule 4 connector Maven deps + runtime version |
| `config/boomi_palette_mapping.json` | Boomi shape → Mule component (from BW5-style palette registry) |
| `config/platform_settings.json` | Workflow engine, governance phases, complexity thresholds |

**Factory:** `LLMModelRouter.from_env()` — models from env; ops from code defaults + `BOOMI_MULE_LLM_*` env.

**Deprecated tasks** (ignored if present in old YAML): `architecture_design`, `risk_analysis`, `gap_analysis`, `test_strategy`, `raml_generation`, `documentation`.

---

## 4. Seven-Phase Pipeline

| Phase | Name | Mode |
|---|---|---|
| 1 | **Analysis** | Deterministic |
| 2 | **Design** | Deterministic |
| 3 | **Mapping** | Deterministic + Generator LLM (DW) |
| 4 | **Contract** | Deterministic (RAML / process doc) |
| 5 | **Develop** | Deterministic + Generator LLM (flows) |
| 6 | **Test** | Deterministic (MUnit templates) |
| 7 | **Deploy** | Deterministic |

---

## 5. Boomi-Specific Concepts → IR Mapping

| Boomi Concept | IR Equivalent | Notes |
|---|---|---|
| `Process` (`.component` XML) | `ProcessModel` | One process per file |
| `Shape` (connector, map, decision) | `StepModel` | type mapped via BoomiShapeRegistry |
| `Map shape` (Groovy/XML/JSON maps) | `TransformationModel` | `requires_ai` from map complexity |
| `Trading partner / EDI` | Manual intervention | complexity=high |

---

## 6. Stage 2 — Orchestration wiring

```
Coordinator
  ├── PlannerAgent          (no LLM)
  ├── RiskAnalystAgent      (no LLM)
  ├── ArtifactValidator     (no LLM)
  ├── FixerAgent            → LLMTask.VALIDATION_FIX
  └── MuleSoftBoomiPlugin   → DataWeaveGenerator / MuleFlowGenerator (Generator tasks)

Develop phase:
  generate → ArtifactValidator.validate → Fixer.fix (≤3) → re-validate → write files
```

`BoomiMuleCoordinator` loads `LLMModelRouter.from_config()` and calls `set_model_router()` on target plugins.

---

## 7. Stage 3 — Single Generator LLM entry + shared pipeline

```
                    ┌─────────────────────┐
                    │   GeneratorAgent    │  ← only component that calls LLMModelRouter
                    │ complete_generator_ │
                    │ task(DW|FLOW|GROOVY)│
                    └──────────┬──────────┘
                               │ llm_gateway
              ┌────────────────┴────────────────┐
              ▼                                 ▼
    DataWeaveGenerator              MuleFlowGenerator
    (deterministic + gateway)       (deterministic + gateway)

    core/orchestration/artifact_pipeline.py
      validate_and_fix_artifacts()  ← used by Coordinator + CLI (`boomi_mule_cli.py`)
```

- Boomi low-level generators **must not** hold a router; they call `llm_gateway.complete_generator_task()`.
- `FixerAgent` alone uses `LLMTask.VALIDATION_FIX`.
- CLI `migrate()` validates flow XML after develop via the same pipeline as the coordinator.

---

## 8. Stage 4 — Task-based workflow (Planner → DAG → per-artifact QA)

```
PlannerAgent.plan()  →  task_specs[]  (no LLM)
        ↓
MigrationWorkflowRunner
        ↓
WorkflowEngine (DAG, parallel workers)
        ↓  per task
   generate artifact  →  ArtifactValidator  →  FixerAgent (≤3)
        ↓
GenerationResult (+ _workflow_summary)
```

| Task ID pattern | Handler | LLM? |
|---|---|---|
| `gen_global_config` | `GlobalConfigGenerator` | No |
| `gen_api_spec` | `RAMLGenerator` | No |
| `gen_flow_{process_id}` | `GeneratorAgent.generate_boomi_flow()` | Maybe (complexity) |
| `gen_dw_{transform_id}` | `GeneratorAgent.generate_boomi_dataweave()` | Maybe |
| `gen_tests` | `MUnitGenerator` | No |
| `gen_pom` | `PomGenerator` + artifact.json + props + error handler | No |

**Entry points (same path):**

- `MuleSoftBoomiPlugin.generate()` → `MigrationWorkflowRunner.run()`
- `BoomiMuleCoordinator` develop phase passes `plan`, `fixer`, `validator` in `GenerationContext.options`

Without `plan` in options, the runner auto-plans via `PlannerAgent` (still DAG, not monolithic batch fix).

`core/orchestration/artifact_pipeline.validate_and_fix_one()` — per-task validate/fix loop.

Set `workflow.engine: dag` in `config/platform_settings.json` (or `BOOMI_MULE_WORKFLOW_ENGINE=dag`) for Stage 4 DAG only.

---

## 9. Stage 5 — LangGraph orchestration (industry practices)

```
START → plan (Planner, no LLM)
     → design (RiskAnalyst, no LLM)
     → init_queue (topological task order)
     → generate → validate ─┬→ record → (next task | finalize) → END
                            └→ fix (Fixer LLM, bounded) → validate
```

| Practice | Implementation |
|---|---|
| **Typed state + reducers** | `MigrationGraphState` — append-only `artifacts`, `errors`, `trace` |
| **Explicit agent boundaries** | One node per agent role; only `generate` / `fix` invoke LLM |
| **Conditional routing** | `route_after_validate` — pass, fix (≤ `max_fix_attempts`), or record with errors |
| **Checkpointing** | `MemorySaver` default; optional `SqliteSaver` + `checkpoint_path` |
| **Human-in-the-loop** | `interrupt_before_fix: true` pauses before Fixer; `resume_after_interrupt()` |
| **Dependency injection** | Plugin/validator/fixer via `RunnableConfig.configurable` (not in serialized state) |
| **Engine selection** | `workflow_factory.create_migration_runner()` — `langgraph` (default) or `dag` |
| **Observability** | `trace` events per node; `_graph_trace` on `GenerationResult` |
| **DRY task logic** | `MigrationTaskExecutor` shared by LangGraph and DAG runners |
| **Safe fallback** | Missing LangGraph package → auto-fallback to Stage 4 DAG |

**Config:** `config/platform_settings.json` → `workflow:` section.

**Resume API:** `LangGraphMigrationRunner.resume_after_interrupt(thread_id)`.

---

## 10. File Layout

```
boomi-mule-converter/
├── core/
│   ├── llm/
│   │   ├── __init__.py
│   │   └── model_router.py       # Gemini-only Generator/Fixer routing
│   ├── agents/
│   │   ├── planner_agent.py      # No LLM
│   │   ├── generator_agent.py    # Uses router (Generator tasks)
│   │   ├── fixer_agent.py        # Uses router (Fixer tasks)
│   │   └── artifact_validator.py # No LLM
│   └── orchestration/
│       ├── coordinator.py
│       ├── artifact_pipeline.py   # validate/fix (batch + per-artifact)
│       ├── migration_workflow.py  # Stage 4 DAG runner
│       ├── migration_graph.py     # Stage 5 LangGraph definition
│       ├── langgraph_runner.py    # Stage 5 invoke + resume
│       ├── workflow_factory.py    # engine selection
│       ├── graph_state.py         # typed state + reducers
│       ├── task_executor.py       # shared per-task generate
│       └── workflow_engine.py
├── config/
│   ├── connectors_mapping.json   # Mule connector Maven deps
│   ├── boomi_palette_mapping.json
│   └── platform_settings.json
├── plugins/
│   ├── sources/boomi/
│   └── targets/mulesoft/generators/
└── tests/unit/test_model_router.py
```

---

## 11. Environment

| Variable | Required | Purpose |
|---|---|---|
| `GOOGLE_API_KEY` | Yes (for LLM paths) | All Generator/Fixer calls |

Without `GOOGLE_API_KEY`, the pipeline continues in deterministic/stub mode.
