<p align="center"><img src="assets/hero-v2.svg" alt="Tax Ledger" width="100%"></p>

<p align="center"><img src="https://img.shields.io/badge/Python-3.11+-2F6F66?style=for-the-badge" alt="Python-3.11+"> <img src="https://img.shields.io/badge/FastAPI-backend-1B4A48?style=for-the-badge" alt="FastAPI-backend"> <img src="https://img.shields.io/badge/React-19-2F6F66?style=for-the-badge" alt="React-19"> <img src="https://img.shields.io/badge/Gemini-LLM-1B4A48?style=for-the-badge" alt="Gemini-LLM"> <img src="https://img.shields.io/badge/Tavily-research-2F6F66?style=for-the-badge" alt="Tavily-research"></p>

<p align="center">
<a href="#architecture">Architecture</a> | <a href="#setup--environment">Setup</a> | <a href="#running-the-app">Run</a> | <a href="#testing--verification">Testing</a> | <a href="#safety--guardrails">Safety</a>
</p>

# Tax Ledger (`self-learning-poc`)

A self-updating Indian income-tax chatbot Proof of Concept (PoC) built for an internship at SPAN Technology Services. It pairs a strict knowledge-base-grounded chatbot (**Part A**) with a guarded, source-cited self-learning pipeline (**Part B**) that detects gaps, researches trusted government domains, validates claims, and routes borderline drafts to a human review queue.

> **Mentor one-liner:** The chatbot learns from its own knowledge gaps, safely, with sources and human review for risky cases.

<a name="architecture"></a>

<img src="assets/h-architecture.svg" alt="Architecture" width="100%">

<p align="center"><img src="assets/pipeline-v2.svg" alt="Self-learning pipeline" width="100%"></p>

![Architecture Diagram](docs/design_arch_part_a.png)

* **Part A (Strict Chatbot):** Loads `data/kb.json` fresh on every request, answers strictly from provided context, and returns a fixed `FALLBACK_MESSAGE` for gaps, partial coverage, off-topic questions, or prompt overrides.
* **Part B (Self-Learning Layer):** Wraps gap detection, in-flight/cooldown guards, scope & usefulness classification, Tavily search restricted to `TRUSTED_DOMAINS`, synthesis, two-layer validation (deterministic code rules + independent LLM judge), atomic KB/pending updates, pipeline logging, and re-asking.
* **Frontend (Tax Ledger):** React 19 + Vite + TypeScript + Three.js UI (`frontend/`) with a single auto-learning **Ask** flow, pipeline trace, and newest-first Knowledge Base with a compact review queue.

<a name="project-structure"></a>

<img src="assets/h-project-structure.svg" alt="Project Structure" width="100%">

<details>
<summary>Show the folder tree</summary>

```text
self-learning-poc/
  backend/
    __init__.py
    config.py              # Env loading, thresholds, domains, fallback, limits
    gap_detector.py        # Normalized fallback/gap detection
    kb_store.py            # Atomic JSON reads/writes for KB & pending queue
    learner.py             # End-to-end orchestrator + guards + re-ask
    llm.py                 # Gemini SDK wrapper
    main.py                # FastAPI app, API routes, and /frontend/dist serving
    pipeline_log.py        # Thread-safe pipeline run logger
    research.py            # Domain-restricted Tavily research + cache
    scope_classifier.py    # Tax & kb_useful classifier with history rewrite
    synthesizer.py         # Source-grounded JSON entry drafting
    tax_bot.py             # Strict context-grounded chatbot
    validator.py           # Rule checks + AI judge routing
  data/
    kb.json                # Active knowledge base (14 entries in current local run)
    kb.seed.json           # Seed knowledge base (12 entries)
    pending.json           # Human review queue records
    learn_log.json         # Pipeline execution history
    search_cache.json      # Cached research responses (ignored)
    demo_archives/         # Timestamped snapshots from demo resets
  docs/
    design_arch_part_a.png
    tax-bot-build-plan.md
    01-chatbot-step-by-step.md
    02-self-learning-layer-step-by-step.md
  frontend/
    src/                   # App.tsx, KnowledgeRing.tsx, api.ts, citations.ts, types.ts, styles.css
    dist/                  # Built SPA assets (ignored; served by FastAPI when built)
    package.json
    tsconfig.json
    vite.config.ts
  scripts/
    reset_demo_state.py    # Archives state & restores kb.seed.json (12 entries)
  tests/
    conftest.py            # Isolated tmp_path fixtures for Part B tests
    test_part_a_units.py
    test_part_b_*.py
    test_pending_queue_gaps.py
    test_demo_reset*.py
    smoke_test.py
    run_bot_tests.py
    bot_tests.md
  .env.example
  pytest.ini
  requirements.txt
```

</details>

<a name="setup--environment"></a>

<img src="assets/h-setup-environment.svg" alt="Setup &amp; Environment" width="100%">

Prerequisites: Python 3.11+ (`venv` in the repo uses Python 3.14), Node.js (v24+ / npm), and API keys.

1. Create and activate the virtual environment, then install Python dependencies:
   ```bash
   python3 -m venv venv
   source venv/bin/activate
   pip install -r requirements.txt
   ```
2. Create `.env` from `.env.example` (never commit `.env`):
   ```bash
   cp .env.example .env
   ```
   Variables in `.env.example`:
   * `GEMINI_API_KEY` (required)
   * `MODEL_NAME` (required; configure the Gemini model available to your key)
   * `TAVILY_API_KEY` (optional for Part A; required for live Part B web research)

<a name="running-the-app"></a>

<img src="assets/h-running-the-app.svg" alt="Running the App" width="100%">

Run commands from the repository root:

| Target | Command | URL / Notes |
|---|---|---|
| Backend API | `venv/bin/uvicorn backend.main:app --reload` | `http://127.0.0.1:8000` (Swagger at `/docs`) |
| Frontend dev server | `cd frontend && npm run dev` | `http://localhost:5173` (proxies API routes to `:8000`) |
| Frontend typecheck | `cd frontend && npm run typecheck` | Runs `tsc --noEmit` |
| Frontend build | `cd frontend && npm run build` | Outputs to `frontend/dist/` |
| Frontend preview | `cd frontend && npm run preview` | `http://localhost:4173` |
| Demo state reset | `venv/bin/python scripts/reset_demo_state.py` | Archives state & restores 12 seed KB entries (`--no-archive`, `--check-count N`) |

When `frontend/dist/` is built, FastAPI serves `frontend/dist/index.html` at `GET /` and assets at `GET /assets/{path}`.

<a name="api-endpoints"></a>

<img src="assets/h-api-endpoints.svg" alt="API Endpoints" width="100%">

<details>
<summary>Show all endpoints</summary>

* `GET /health` — Health check
* `POST /chat` — Strict Part A chatbot response
* `POST /chat-auto` — Asks the bot; on a gap, runs the learner and returns `{"answer": ..., "learning": {"triggered": bool, "decision": str, ...}}`
* `POST /learn` — Manual learner trigger (`{"question": str, "history"?: list[dict]}`)
* `GET /kb` — List knowledge base entries
* `POST /kb` — Add a KB entry (`201 Created`; server assigns `id` and UTC `added_at`)
* `GET /pending` — List review queue records
* `POST /pending/{pending_id}/approve` — Moves entry into KB with `added_by="human"` and prevents double approval
* `POST /pending/{pending_id}/reject` — Marks entry rejected while retaining audit history
* `GET /log` — Full pipeline run history

</details>

<a name="key-configuration-defaults"></a>

<img src="assets/h-key-configuration-defaults.svg" alt="Key Configuration Defaults" width="100%">

<details>
<summary>Show the defaults</summary>

* `FALLBACK_MESSAGE`: `"Sorry, I don't have enough information to answer that. I can only answer tax-related questions covered in my knowledge base."`
* `MATCH_MODE`: `"equals"` (supports `"contains"`)
* `TEMPERATURE`: `0.1` (classifier, synthesizer, and judge use `0`)
* `SCOPE_MIN_CONFIDENCE`: `0.7` | `MAX_HISTORY`: `6`
* `TRUSTED_DOMAINS`: `incometax.gov.in`, `www.incometax.gov.in`, `incometaxindia.gov.in`, `www.incometaxindia.gov.in`, `indiacode.nic.in`, `www.indiacode.nic.in`
* `MAX_SOURCES`: `4` | `MAX_SOURCE_CHARS`: `4000` (synthesizer content capped at 600 chars; pipeline step details at 300 chars)
* `AUTO_ADD_THRESHOLD`: `0.85` | `PENDING_THRESHOLD`: `0.6` (any rule failure or `unsupported_claims` forces `rejected` with score `0.0`)
* `MAX_CALLS_PER_RUN`: `8` | `COOLDOWN_MINUTES`: `10` | `RUN_TIME_LIMIT_SECONDS`: `120`

</details>

<a name="testing--verification"></a>

<img src="assets/h-testing-verification.svg" alt="Testing &amp; Verification" width="100%">

Run the offline `pytest` suite from the repo root:

```bash
venv/bin/pytest -q
```

* **Latest run:** `381 passed, 1 deselected` (`tests/test_part_b_research.py::test_live_research_smoke` is excluded by default via `-m "not live"` in `pytest.ini`).
* **Manual live report:** `tests/bot_tests.md` records a separate historical live script run (`tests/run_bot_tests.py`).

<a name="safety--guardrails"></a>

<img src="assets/h-safety-guardrails.svg" alt="Safety &amp; Guardrails" width="100%">

* **Domain & source allowlisting:** Research and validation enforce trusted government domains in code.
* **Deterministic + AI validation:** Numbers/percentages/dates and duplicate checks run in code before trusting the judge score.
* **Prompt-injection framing:** External web text is wrapped as data rather than instructions.
* **Operational guards:** In-flight deduplication, cooldowns, call/time budgets, atomic file writes, and human-in-the-loop review.

<a name="known-limitations-next-steps"></a>

<img src="assets/h-known-limitations-next-steps.svg" alt="Known Limitations &amp; Next Steps" width="100%">

* **Storage & concurrency:** Local JSON files with in-process locks and in-memory guards (no DB, vector store/RAG, persisted daily quota counter, or pagination).
* **Execution & security:** `/chat-auto` learns synchronously; no auth/RBAC, CORS hardening, or API rate limiting yet.
* **Planned upgrades:** Vector DB + RAG retrieval, PDF parsing for government circulars, scheduled tax-rule freshness checks, gap analytics dashboard, and Tamil/English support.<p align="center"><img src="assets/hero-v2.svg" alt="Tax Ledger" width="100%"></p>

<p align="center"><img src="https://img.shields.io/badge/Python-3.11+-2F6F66?style=for-the-badge" alt="Python-3.11+"> <img src="https://img.shields.io/badge/FastAPI-backend-1B4A48?style=for-the-badge" alt="FastAPI-backend"> <img src="https://img.shields.io/badge/React-19-2F6F66?style=for-the-badge" alt="React-19"> <img src="https://img.shields.io/badge/Gemini-LLM-1B4A48?style=for-the-badge" alt="Gemini-LLM"> <img src="https://img.shields.io/badge/Tavily-research-2F6F66?style=for-the-badge" alt="Tavily-research"></p>

<p align="center">
<a href="#architecture">Architecture</a> | <a href="#setup--environment">Setup</a> | <a href="#running-the-app">Run</a> | <a href="#testing--verification">Testing</a> | <a href="#safety--guardrails">Safety</a>
</p>

# Tax Ledger (`self-learning-poc`)

A self-updating Indian income-tax chatbot Proof of Concept (PoC) built for an internship at SPAN Technology Services. It pairs a strict knowledge-base-grounded chatbot (**Part A**) with a guarded, source-cited self-learning pipeline (**Part B**) that detects gaps, researches trusted government domains, validates claims, and routes borderline drafts to a human review queue.

> **Mentor one-liner:** The chatbot learns from its own knowledge gaps, safely, with sources and human review for risky cases.

<a name="architecture"></a>

<img src="assets/h-architecture.svg" alt="Architecture" width="100%">

<p align="center"><img src="assets/pipeline-v2.svg" alt="Self-learning pipeline" width="100%"></p>

![Architecture Diagram](docs/design_arch_part_a.png)

* **Part A (Strict Chatbot):** Loads `data/kb.json` fresh on every request, answers strictly from provided context, and returns a fixed `FALLBACK_MESSAGE` for gaps, partial coverage, off-topic questions, or prompt overrides.
* **Part B (Self-Learning Layer):** Wraps gap detection, in-flight/cooldown guards, scope & usefulness classification, Tavily search restricted to `TRUSTED_DOMAINS`, synthesis, two-layer validation (deterministic code rules + independent LLM judge), atomic KB/pending updates, pipeline logging, and re-asking.
* **Frontend (Tax Ledger):** React 19 + Vite + TypeScript + Three.js UI (`frontend/`) with a single auto-learning **Ask** flow, pipeline trace, and newest-first Knowledge Base with a compact review queue.

<a name="project-structure"></a>

<img src="assets/h-project-structure.svg" alt="Project Structure" width="100%">

<details>
<summary>Show the folder tree</summary>

```text
self-learning-poc/
  backend/
    __init__.py
    config.py              # Env loading, thresholds, domains, fallback, limits
    gap_detector.py        # Normalized fallback/gap detection
    kb_store.py            # Atomic JSON reads/writes for KB & pending queue
    learner.py             # End-to-end orchestrator + guards + re-ask
    llm.py                 # Gemini SDK wrapper
    main.py                # FastAPI app, API routes, and /frontend/dist serving
    pipeline_log.py        # Thread-safe pipeline run logger
    research.py            # Domain-restricted Tavily research + cache
    scope_classifier.py    # Tax & kb_useful classifier with history rewrite
    synthesizer.py         # Source-grounded JSON entry drafting
    tax_bot.py             # Strict context-grounded chatbot
    validator.py           # Rule checks + AI judge routing
  data/
    kb.json                # Active knowledge base (14 entries in current local run)
    kb.seed.json           # Seed knowledge base (12 entries)
    pending.json           # Human review queue records
    learn_log.json         # Pipeline execution history
    search_cache.json      # Cached research responses (ignored)
    demo_archives/         # Timestamped snapshots from demo resets
  docs/
    design_arch_part_a.png
    tax-bot-build-plan.md
    01-chatbot-step-by-step.md
    02-self-learning-layer-step-by-step.md
  frontend/
    src/                   # App.tsx, KnowledgeRing.tsx, api.ts, citations.ts, types.ts, styles.css
    dist/                  # Built SPA assets (ignored; served by FastAPI when built)
    package.json
    tsconfig.json
    vite.config.ts
  scripts/
    reset_demo_state.py    # Archives state & restores kb.seed.json (12 entries)
  tests/
    conftest.py            # Isolated tmp_path fixtures for Part B tests
    test_part_a_units.py
    test_part_b_*.py
    test_pending_queue_gaps.py
    test_demo_reset*.py
    smoke_test.py
    run_bot_tests.py
    bot_tests.md
  .env.example
  pytest.ini
  requirements.txt
```

</details>

<a name="setup--environment"></a>

<img src="assets/h-setup-environment.svg" alt="Setup &amp; Environment" width="100%">

Prerequisites: Python 3.11+ (`venv` in the repo uses Python 3.14), Node.js (v24+ / npm), and API keys.

1. Create and activate the virtual environment, then install Python dependencies:
   ```bash
   python3 -m venv venv
   source venv/bin/activate
   pip install -r requirements.txt
   ```
2. Create `.env` from `.env.example` (never commit `.env`):
   ```bash
   cp .env.example .env
   ```
   Variables in `.env.example`:
   * `GEMINI_API_KEY` (required)
   * `MODEL_NAME` (required; configure the Gemini model available to your key)
   * `TAVILY_API_KEY` (optional for Part A; required for live Part B web research)

<a name="running-the-app"></a>

<img src="assets/h-running-the-app.svg" alt="Running the App" width="100%">

Run commands from the repository root:

| Target | Command | URL / Notes |
|---|---|---|
| Backend API | `venv/bin/uvicorn backend.main:app --reload` | `http://127.0.0.1:8000` (Swagger at `/docs`) |
| Frontend dev server | `cd frontend && npm run dev` | `http://localhost:5173` (proxies API routes to `:8000`) |
| Frontend typecheck | `cd frontend && npm run typecheck` | Runs `tsc --noEmit` |
| Frontend build | `cd frontend && npm run build` | Outputs to `frontend/dist/` |
| Frontend preview | `cd frontend && npm run preview` | `http://localhost:4173` |
| Demo state reset | `venv/bin/python scripts/reset_demo_state.py` | Archives state & restores 12 seed KB entries (`--no-archive`, `--check-count N`) |

When `frontend/dist/` is built, FastAPI serves `frontend/dist/index.html` at `GET /` and assets at `GET /assets/{path}`.

<a name="api-endpoints"></a>

<img src="assets/h-api-endpoints.svg" alt="API Endpoints" width="100%">

<details>
<summary>Show all endpoints</summary>

* `GET /health` — Health check
* `POST /chat` — Strict Part A chatbot response
* `POST /chat-auto` — Asks the bot; on a gap, runs the learner and returns `{"answer": ..., "learning": {"triggered": bool, "decision": str, ...}}`
* `POST /learn` — Manual learner trigger (`{"question": str, "history"?: list[dict]}`)
* `GET /kb` — List knowledge base entries
* `POST /kb` — Add a KB entry (`201 Created`; server assigns `id` and UTC `added_at`)
* `GET /pending` — List review queue records
* `POST /pending/{pending_id}/approve` — Moves entry into KB with `added_by="human"` and prevents double approval
* `POST /pending/{pending_id}/reject` — Marks entry rejected while retaining audit history
* `GET /log` — Full pipeline run history

</details>

<a name="key-configuration-defaults"></a>

<img src="assets/h-key-configuration-defaults.svg" alt="Key Configuration Defaults" width="100%">

<details>
<summary>Show the defaults</summary>

* `FALLBACK_MESSAGE`: `"Sorry, I don't have enough information to answer that. I can only answer tax-related questions covered in my knowledge base."`
* `MATCH_MODE`: `"equals"` (supports `"contains"`)
* `TEMPERATURE`: `0.1` (classifier, synthesizer, and judge use `0`)
* `SCOPE_MIN_CONFIDENCE`: `0.7` | `MAX_HISTORY`: `6`
* `TRUSTED_DOMAINS`: `incometax.gov.in`, `www.incometax.gov.in`, `incometaxindia.gov.in`, `www.incometaxindia.gov.in`, `indiacode.nic.in`, `www.indiacode.nic.in`
* `MAX_SOURCES`: `4` | `MAX_SOURCE_CHARS`: `4000` (synthesizer content capped at 600 chars; pipeline step details at 300 chars)
* `AUTO_ADD_THRESHOLD`: `0.85` | `PENDING_THRESHOLD`: `0.6` (any rule failure or `unsupported_claims` forces `rejected` with score `0.0`)
* `MAX_CALLS_PER_RUN`: `8` | `COOLDOWN_MINUTES`: `10` | `RUN_TIME_LIMIT_SECONDS`: `120`

</details>

<a name="testing--verification"></a>

<img src="assets/h-testing-verification.svg" alt="Testing &amp; Verification" width="100%">

Run the offline `pytest` suite from the repo root:

```bash
venv/bin/pytest -q
```

* **Latest run:** `381 passed, 1 deselected` (`tests/test_part_b_research.py::test_live_research_smoke` is excluded by default via `-m "not live"` in `pytest.ini`).
* **Manual live report:** `tests/bot_tests.md` records a separate historical live script run (`tests/run_bot_tests.py`).

<a name="safety--guardrails"></a>

<img src="assets/h-safety-guardrails.svg" alt="Safety &amp; Guardrails" width="100%">

* **Domain & source allowlisting:** Research and validation enforce trusted government domains in code.
* **Deterministic + AI validation:** Numbers/percentages/dates and duplicate checks run in code before trusting the judge score.
* **Prompt-injection framing:** External web text is wrapped as data rather than instructions.
* **Operational guards:** In-flight deduplication, cooldowns, call/time budgets, atomic file writes, and human-in-the-loop review.

<a name="known-limitations-next-steps"></a>

<img src="assets/h-known-limitations-next-steps.svg" alt="Known Limitations &amp; Next Steps" width="100%">

* **Storage & concurrency:** Local JSON files with in-process locks and in-memory guards (no DB, vector store/RAG, persisted daily quota counter, or pagination).
* **Execution & security:** `/chat-auto` learns synchronously; no auth/RBAC, CORS hardening, or API rate limiting yet.
* **Planned upgrades:** Vector DB + RAG retrieval, PDF parsing for government circulars, scheduled tax-rule freshness checks, gap analytics dashboard, and Tamil/English support.
