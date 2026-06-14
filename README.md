# perf-autopilot

Automated performance testing pipeline for Java EE applications.

Discovers application topology, generates a performance specification (CDC), creates
test scripts, runs the load tool, and produces an analysis report — all driven from
a single `config.yaml`.

**Reference implementation:** SPECjEnterprise2018 Web Profile (Insurance benchmark).

---

## Pipeline overview

```
config.yaml
    │
    ▼
Phase 01 — DISCOVER      → results/discovery.json
    │  SSH infra collectors (OS/JVM/AS/DB)
    │  Java source scanner (@Path, @BenchmarkOperation, constants)
    │  OpenAPI/Swagger parser
    │  DB schema extractor
    │  Adapter enrichment (operations, sequences, SLAs)
    │
    ▼
Phase 02 — SPECIFY       → results/CDC.md          [TODO]
    │  Claude API fills LeadWire CDC template
    │
    ▼
Phase 03 — PREPARE       → run.xml + dataset       [TODO]
    │  Faban run.xml generator
    │  Data loader runner
    │
    ▼
Phase 04 — EXECUTE       → summary.xml + metrics   [TODO]
    │  Faban launcher
    │  Infrastructure metrics scraper
    │
    ▼
Phase 05 — ANALYZE       → Rapport-TMEC.md + insights.md  [TODO]
       Claude API: fills report template, detects bottlenecks,
       produces prioritized tuning recommendations
```

---

## Quick start

```bash
# 1. Install Python dependencies
pip install -r requirements.txt

# 2. Edit config.yaml to point at your target application
cp config.yaml my-app.yaml
# edit: servers, database, source_code.path, load.scale, sla ...

# 3. Run discovery
python3 discover.py --config my-app.yaml --verbose
# → results/discovery.json

# 4. (next phases coming soon)
```

---

## Directory structure

```
perf-autopilot/
├── config.yaml                    # Target app descriptor
├── discover.py                    # Phase 01 orchestrator
│
├── 01-discover/
│   ├── infra/
│   │   ├── collect-os.sh          # OS / hardware info (SSH or local)
│   │   ├── collect-jvm.sh         # JVM opts from running process
│   │   ├── collect-appserver.sh   # WildFly / Tomcat / Spring Boot config
│   │   └── collect-db.sh          # PostgreSQL / Oracle / DB2 config + stats
│   ├── app/
│   │   ├── source-scanner.py      # Java annotation scanner
│   │   └── openapi-parser.py      # OpenAPI v2/v3 endpoint extractor
│   └── datamodel/
│       └── schema-extractor.py    # DB schema + table sizes + FK graph
│
├── adapters/
│   ├── base.py                    # Abstract adapter interface
│   ├── specjenterprise.py         # SPECjEnterprise2018 Web Profile adapter
│   └── __init__.py                # Adapter registry
│
├── requirements.txt
└── .gitignore
```

---

## Adding a new adapter

1. Create `adapters/myapp.py` inheriting `BaseAdapter`
2. Implement `discover()` — return an `AppDiscovery` with operations, sequences, load profile, SLA
3. Optionally override `generate_run_config()` and `generate_loader_command()`
4. Register it in `adapters/__init__.py`
5. Set `app.adapter: myapp` in `config.yaml`

---

## Configuration reference

See [config.yaml](config.yaml) for a fully annotated example targeting
SPECjEnterprise2018 Web Profile.

Key sections:

| Section | Purpose |
|---------|---------|
| `app` | Application name, version, adapter name |
| `servers` | List of server nodes (app, database, driver) with SSH info |
| `source_code` | Path to Java source tree for annotation scanning |
| `api` | OpenAPI spec URL or web navigation flag |
| `load` | Faban scale, ramp-up/steady-state/ramp-down durations |
| `sla` | P90 max ms, error rate %, cycle deviation % |
| `output` | Output directory and file names |
| `llm` | Anthropic model and template paths for phases 02 and 05 |

---

## License

Apache 2.0 — see [LICENSE](LICENSE) for details.
