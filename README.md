# ⚡ Dell Boomi → Mule 4 Migration Accelerator

> **Composable · Deterministic-first · Multi-LLM routed**
>
> Part of the Dell Boomi → Mule 4 — a vendor-neutral composable integration migration framework.

---

## What this is

A production-grade accelerator that migrates **Boomi AtomSphere** integration projects
to **MuleSoft 4 (Anypoint Platform)**. It is built on the Dell Boomi → Mule 4 Accelerator plugin model,
meaning it can be extended to other source/target technologies without touching the core.

### Key design principles

| Principle | How it's applied |
|-----------|-----------------|
| **Deterministic first** | ~60 % of output uses zero LLM — Jinja2 templates, pattern registries, connector maps |
| **Per-task LLM routing** | Each task uses the *cheapest* model that can do it well |
| **Plugin composability** | `BoomiSourcePlugin` + `MuleSoftBoomiPlugin` are drop-in — swap or add without core changes |
| **IR canonical contract** | All plugins speak through `IntermediateRepresentation` — Boomi details never bleed into MuleSoft generation |
| **Fallback chains** | Every LLM call has a provider fallback chain; failures never crash the pipeline |

---

## Architecture

```
Boomi Export ZIP
       │
       ▼
┌─────────────────────────────────────────────────────────────────┐
│  Dell Boomi → Mule 4 Accelerator                                                   │
│                                                                 │
│  Phase 1 – ANALYSIS                                             │
│    BoomiSourcePlugin                                            │
│      ├─ detect()   → validates ZIP is a Boomi export            │
│      ├─ unpack()   → extracts .component files                  │
│      ├─ parse()    → BoomiProcessParser → BoomiProject          │
│      └─ emit_ir()  → BoomiProject → IntermediateRepresentation  │
│                                                                 │
│  Phase 2 – DESIGN  (deterministic — no LLM)                      │
│    Architecture mapping from IR + complexity rules              │
│                                                                 │
│  Phase 3 – MAPPING (Gemini Flash — Generator, per transform)    │
│    DataWeaveGenerator (5-path: deterministic / LLM / stub)      │
│                                                                 │
│  Phase 4 – CONTRACT (deterministic)                            │
│    RAMLGenerator → RAML 1.0 contracts                           │
│                                                                 │
│  Phase 5 – DEVELOP                                              │
│    MuleFlowGenerator                                            │
│      ├─ complexity < 7 → Jinja2 template (deterministic)        │
│      └─ complexity ≥ 7 → Gemini Flash                           │
│                                                                 │
│  Phase 6 – TEST                                                 │
│    MUnitGenerator → happy-path + error-path test suites         │
│                                                                 │
│  Phase 7 – DEPLOY                                               │
│    PomGenerator         (deterministic — connector registry)    │
│    GlobalConfigGenerator (protocol map)                         │
│    Properties templates  (dev / test / prod)                    │
│    Migration report      (JSON + Markdown)                      │
└─────────────────────────────────────────────────────────────────┘
       │
       ▼
MuleSoft 4 Maven Project
  ├─ pom.xml
  ├─ src/main/mule/*.xml          ← Mule flow XML
  ├─ src/main/resources/dwl/*.dwl ← DataWeave scripts
  ├─ src/main/resources/api/*.raml← RAML 1.0 contracts
  ├─ src/main/resources/*.properties
  ├─ src/test/munit/*-test.xml    ← MUnit test suites
  ├─ MIGRATION_REPORT.md
  └─ MIGRATION_REPORT.json
```

---

## LLM Model Routing Matrix (Stage 1 — Gemini only)

| Agent / task | Model | Strategy |
|--------------|-------|----------|
| Planner, design, validator, RAML, MUnit | **NONE** | Rules + templates |
| All Generator + Fixer tasks | `BOOMI_MULE_GEMINI_MODEL` (default `gemini-3.5-flash`) | One model for every LLM call |
| Fallback on API failure | `core/llm/config.py` → `GEMINI_FALLBACK_MODEL` | Fixed in code (`gemini-3-flash-preview`) |

**Models come from `.env` only** — no YAML. Connector deps: `config/connectors_mapping.json`. Boomi shapes: `config/boomi_palette_mapping.json`.

Factory: `LLMModelRouter.from_env()`. Calls are **SHA-256 cached** and **budget-capped**.

---

## Boomi Shape → MuleSoft Mapping

| Boomi Shape | IR Step Type | Mule Equivalent | AI Required | Manual |
|-------------|-------------|-----------------|-------------|--------|
| `connector.http.client` | call | HTTP Requester | ✗ | ✗ |
| `connector.http.server` | receive | HTTP Listener | ✗ | ✗ |
| `connector.db` | call | Database Connector | ✗ | ✗ |
| `connector.jms` | call | JMS Connector | ✗ | ✗ |
| `map.groovy` | transform | DataWeave (LLM) | ✓ | ✗ |
| `connector.soap.client` | call | Web Service Consumer | ✓ | ✗ |
| `connector.sap` | call | SAP Connector | ✓ | ✓ |
| `trading_partner` | call | Partner Manager | ✓ | ✓ |
| `branch` / `route` | decision | Choice Router | ✗ | ✗ |
| `try_catch` | error_handler | Error Handler | ✗ | ✗ |
| `connector.sftp` / `ftp` | call | FTP/SFTP Connector | ✗ | ✗ |
| `connector.salesforce` | call | Salesforce Connector | ✓ | ✗ |

---

## Installation

### Prerequisites

- Python 3.11+
- `GOOGLE_API_KEY` for Generator/Fixer LLM paths (optional — deterministic mode works without it)

```bash
git clone <repo>
cd boomi-mule-converter
pip install -e ".[ui,dev]"   # or: pip install -r requirements.txt
```

### Environment variables

```bash
# Required for Generator + Fixer LLM
export GOOGLE_API_KEY="AIza..."
export BOOMI_MULE_GEMINI_MODEL="gemini-3.5-flash"
# Fallback: edit src/boomi_mule_converter/llm/config.py (GEMINI_FALLBACK_MODEL)

# Optional
export VERTEX_AI=true                    # Use Google Vertex AI instead of Gemini API
export VERTEX_AI_PROJECT="my-gcp-proj"

# Server auth (optional — leave empty to disable)
export SERVER_API_KEY="my-secret-key"
export MAX_CONCURRENT_JOBS=3
```

---

## Usage

### CLI (direct)

```bash
# Full migration (preferred)
python boomi_mule_cli.py migrate --source export.zip --name order-api

# Or after pip install -e .
boomi-mule-converter migrate --source export.zip --name order-api

# With custom output directory
python boomi_mule_cli.py migrate --source ./boomi_export/ --name inventory-sync --output ./out

# Parse only — emit IR for inspection
python boomi_mule_cli.py validate --source export.zip

# List completed jobs in this session
python boomi_mule_cli.py jobs
```

### Python API

```python
from boomi_mule_converter import BoomiMuleConverter

converter = BoomiMuleConverter()

result = converter.migrate(
    source="export.zip",
    project_name="order-api",
    output_dir="./output",
    progress_callback=lambda phase, pct, msg: print(f"[{pct}%] {phase}: {msg}")
)

print(result["projectRoot"])   # path to generated MuleSoft project
print(result["totalFiles"])    # number of files written
print(result["statistics"])    # flows, DW count, deterministic ratio
print(result["llmStats"])      # total LLM calls and tokens
print(result["modelUsage"])    # per-model breakdown
```

### Web UI + Backend Server

**Terminal 1 — start backend:**
```bash
python run_api_server.py
# or: uvicorn api_server.main:app --host 0.0.0.0 --port 9000
```

**Terminal 2 — start UI:**
```bash
streamlit run client_app.py
```

Then open http://localhost:8501, upload a Boomi ZIP, click **Start Migration**.

The UI shows live phase progress, deterministic vs LLM ratio, token counts, and
a per-model breakdown. Download the MuleSoft project ZIP when done.

---

## Project structure

See **PROJECT_STRUCTURE.md** for the full tree (mirrors TIBCO `tibco_mule_converter` layout).

```
boomi-mule-converter/
├── pyproject.toml
├── run_api_server.py
├── boomi_mule_cli.py           ← CLI from repo root
├── client_app.py               ← Streamlit UI
├── api_server/main.py          ← FastAPI
├── src/boomi_mule_converter/   ← main package
│   ├── agents/
│   ├── workflow/
│   ├── llm/
│   ├── ir/
│   ├── sources/boomi/
│   ├── targets/mulesoft/
│   ├── services/
│   ├── config/*.json
│   └── migration_pipeline.py
├── config/                     ← optional overrides (root)
├── tests/
└── docs/architecture/
```

---

## Extending to other technologies

The Dell Boomi → Mule 4 accelerator is composable. To add **IIB→MuleSoft**:

1. Create `src/boomi_mule_converter/sources/iib/plugin.py` implementing `SourceAdapterPlugin`
2. Add `parser/` and `registry/` under that package
3. Register shapes in `boomi_palette_mapping.json`
4. **No changes to `workflow/`, `agents/`, or `targets/mulesoft/`**

The `emit_ir()` method is the only integration contract — as long as a source plugin
can produce an `IntermediateRepresentation`, the entire downstream pipeline works
unchanged.

---

## Running tests

```bash
python -m unittest discover tests/unit -v
```

All 27 tests cover: shape registry, XML parser, DataWeave generator (5 paths),
LLM router (all 10 task types), cache determinism, analytics.

---

## Boomi export instructions

1. Open Boomi AtomSphere → **Build** tab
2. Select your integration process
3. Click **⋮ Menu → Export** → choose **Packaged Component**
4. Download the `.zip` — this is your input to the accelerator

---

*Dell Boomi → Mule 4 Accelerator v1.0 · Boomi→MuleSoft Accelerator v1.0*
