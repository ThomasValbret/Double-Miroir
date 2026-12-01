# Double-Miroir

Durable **agentic execution** platform. Phase 1: foundations and evaluation harness (Python modular monolith).

## Quick start

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# In-memory smoke path (no database required)
dm demo-run

# List eval cases
dm evals list

# Tests (minimal)
pytest
```

### Optional PostgreSQL

```bash
cp .env.example .env
# start Postgres, then:
export DATABASE_URL=postgresql://double_miroir:double_miroir@localhost:5432/double_miroir
dm migrate
```

## Layout

- `contracts/` — JSON Schema for events, tools, API
- `src/double_miroir/domain/` — entities, ReAct state machine (no network imports)
- `src/double_miroir/app/run/` — orchestrator, journal, checkpoints, budgets
- `src/double_miroir/app/tools/` — registry, policy gate, idempotent receipts
- `src/double_miroir/adapters/persistence/` — PostgreSQL + object/vector **stubs**
- `db/migrations/` — minimal SQL for runs / journal / receipts / audit
- `evals/` — reference tasks + light adversarial false-premise cases
- `docs/threat-model.md` — short security notes

## Status (phase 1)

| Area | State |
| --- | --- |
| Domain types + ReAct transitions | Implemented |
| Orchestrator (checkpoint / cancel / resume / budget) | In-memory implemented |
| Event journal (monotonic seq) | In-memory + Postgres writer |
| Tool policy + receipts | Implemented (handlers stubbed) |
| Telemetry / costs | Stub tracker |
| Object & vector stores | Stubs |
| Evals harness | Skeleton + 2 adversarial cases |
| HTTP API / providers / UI | Not started |
