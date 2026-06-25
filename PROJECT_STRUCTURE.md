# Dell Boomi → Mule 4 — Project Structure

Aligned with the **TIBCO BW5 → Mule 4** reference layout (`tibco_mule_converter` + `api_server`).

## Root directory

```
boomi-mule-converter/
├── README.md
├── PROJECT_STRUCTURE.md
├── ARCHITECTURE.md              # (also under docs/architecture/)
├── pyproject.toml
├── requirements.txt
├── .env.example
├── run_api_server.py            # Start FastAPI
├── boomi_mule_cli.py            # CLI from repo root
├── client_app.py                # Streamlit UI
├── config/                      # Optional overrides (package config is default)
├── src/
│   └── boomi_mule_converter/    # Main Python package
├── api_server/                  # REST API (thin layer)
├── tests/
├── docs/
└── scripts/
```

## Package: `src/boomi_mule_converter/`

| Folder | Role |
|--------|------|
| `agents/` | Planner, Generator, Fixer, Validator (Gemini only on gen/fix) |
| `workflow/` | Coordinator, LangGraph/DAG runners, job manager |
| `llm/` | Model router, env config |
| `ir/` | Canonical intermediate representation |
| `sources/boomi/` | Boomi parse + shape registry |
| `targets/mulesoft/` | Mule 4 generators (flows, DW, RAML, POM) |
| `services/` | `registry_loader`, `platform_config` |
| `config/` | Bundled JSON (connectors, palette, platform settings) |
| `governance/` | Phase reports |
| `template_engine/` | Jinja rendering |
| `cli/` | `boomi-mule-converter` entry point |
| `migration_pipeline.py` | 7-phase pipeline (`BoomiMuleConverter`) |

## API server

```
api_server/
└── main.py          # FastAPI app → BoomiMuleConverter
```

## Entry points

| What | Command |
|------|---------|
| CLI (installed) | `boomi-mule-converter migrate -s export.zip -n my-api` |
| CLI (repo root) | `python boomi_mule_cli.py migrate ...` |
| CLI (module) | `python -m boomi_mule_converter.cli.main migrate ...` |
| API | `python run_api_server.py` |
| UI | `streamlit run client_app.py` |

## Naming conventions

- **Package:** `boomi_mule_converter` (snake_case)
- **PyPI / script:** `boomi-mule-converter` (kebab-case)
- **No** `x2x_*` prefixes — package `boomi_mule_converter`, CLI `boomi-mule-converter`
