---
title: JobScout
emoji: 🧭
colorFrom: gray
colorTo: indigo
sdk: docker
app_port: 7860
pinned: false
---

# Agentic Harness & JobScout

**Agentic by architecture. Deterministic by default. Intelligent when necessary.**

This repository contains two cleanly separated products:
1. **`framework/` — Reusable Agentic Harness Framework:** A stateful, checkpointed DAG runtime with explicit task state machines, typed tool registry/executor, deterministic-to-LLM execution policy engine, multi-provider Model Gateway (Groq, OpenRouter, Local HTTP, Mock) with circuit breakers, multi-scope resource budgets, human-in-the-loop approval gates, secret-redacted tracing, and a standalone benchmark suite.
2. **`applications/jobscout/` — JobScout:** An autonomous job discovery and opportunity intelligence application built on the harness, featuring pluggable public sources (Greenhouse, Lever, RemoteOK, RSS), JSON-LD/HTML extraction, multi-vacancy article splitting, rule-based + semantic eligibility matching, independent URL/deadline verification, and a per-user persistent job inbox & daily digest.

## Quickstart

### 1. Backend (SQLite local default, or PostgreSQL via `HARNESS_DATABASE_URL`)
```powershell
.\.venv\Scripts\uvicorn.exe api.app:app --reload --port 8000
```

### 2. Frontend Dashboard
```powershell
cd frontend
npm run dev
```

### 3. Tests & Linting
```powershell
.\.venv\Scripts\pytest.exe -v
.\.venv\Scripts\ruff.exe check api framework applications tests
```
