# CrowdLens — Context (paste first, every session)

CrowdLens: real cited opinion data in → grounded multi-agent simulation → verdict out. Pipeline order is fixed:

```
seed doc → GROUNDING (real cited data) → persona panel → SIMULATION (variants, ensemble) → VERDICT
```

Full spec: `../readme.md` (PBR) · features: `../features.md` · stories: `../user-stories.md` — read only when a task says so.

## Principles (bind all code)
1. Grounded or nothing — no sim without verified grounding.
2. Evidence-first — every claim traces to a real citation or labeled sim run.
3. Ensemble — verdicts need ≥80% run agreement (adaptive, 3–7 runs); no agreement → `no_consensus`.
4. No invented numbers — `null` + reason, never estimates dressed as data. UI shows uncertainty.
5. Domain-agnostic — one pipeline, all verticals.

## Stack (fixed, no substitutes)
Core API: Python 3.12 + FastAPI · Frontend: React 18 + TS + Vite + Tailwind + shadcn/ui · Real-data: BettaFish fork (Flask, AGPL, adapter-only) · Simulation: MiroShark fork (Flask, AGPL, adapter-only) · LLM: LiteLLM only, aliases `swarm-model` (DeepSeek-V4-Flash) / `report-model` (V4-Pro) / `embed-model` (phase 5+) · DB: PostgreSQL 16 · Graph: Neo4j 5 (MiroShark's) · Cache: Redis 7 · Auth: Logto (phase 3) · Tracing: Langfuse · Storage: MinIO

## Cost config (PBR §11.1, fixed)
120 agents × 18 rounds · early-stop after 3 flat rounds · ensemble 3→7 @ ≥80% · ≤3 variants · caching ON. Sim layer ≤$3/cycle, verdict ≤$25 all-in.

## Compliance floor
No platform-user PII persisted. Store: item id, platform, timestamp, text, public metrics. Never: usernames, avatars, profile links.

# Rules for the Coding Agent (paste after CONTEXT.md, every session)

- **R1 Contracts are law.** `ai-dev/contracts/*.md` define every endpoint, table, payload. Never invent or rename one. Contract looks wrong → stop, report.
- **R2 Adapter isolation (AGPL).** Never import fork code. HTTP only, via adapter modules. Only new file allowed inside a fork: `Dockerfile.adapter`.
- **R3 LiteLLM only.** No direct provider SDK calls. Aliases `swarm-model`/`report-model`/`embed-model`, project virtual key on every call.
- **R4 No invented numbers.** Missing value → `null` + reason.
- **R5 No PII.** Strip usernames/avatars/profile links at the adapter boundary.
- **R6 Small diffs.** Only the task. No drive-by refactors. Problem elsewhere → report, don't fix.
- **R7 Prove it.** Task done = done-criteria commands pass; paste real output.
- **R8 Dependencies.** Only ones listed in the task file. Pin versions.
- **R9 Stop conditions (ask, don't guess):** contract/task disagree · fork behaves differently than the adapter contract · missing secret/key · same test fails twice · about to delete/overwrite anything not created this session.
- **R10 Honest errors.** Surface errors verbatim in API + logs. No swallowed exceptions, no fake success.
- **R11 Layout (fixed):**
```
crowdlens/
├── services/core-api/     # FastAPI
├── services/adapters/     # bettafish + miroshark HTTP adapters
├── forks/bettafish/  forks/miroshark/   # AGPL, untouched
├── frontend/
├── infra/                 # docker-compose.yml, litellm/config.yaml
└── tests/                 # integration/, fixtures/
```
