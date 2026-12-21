<div align="center">

# Self-Learning Tax Chatbot PoC (self-learning-poc)

Strict Indian Income Tax Q&A chatbot grounded in a local JSON knowledge base, paired with a decoupled Phase 2 self-learning wrapper.

![Python](https://img.shields.io/badge/Python-3.14.2-3776AB?style=flat-square&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white)
![Model](https://img.shields.io/badge/MODEL__NAME-gemini--4--hydrogen-4285F4?style=flat-square&logo=google&logoColor=white)
![Status](https://img.shields.io/badge/Phase_1-Implemented-2EA043?style=flat-square)

[Overview](#overview) • [Architecture](#architecture) • [Tech Stack](#tech-stack) • [Quickstart](#quickstart) • [API](#api-endpoints) • [Status & Roadmap](#status--test-results)

</div>

---

## Overview

- **Part A — Strict Tax Chatbot (Implemented):** Answers Indian income tax questions strictly from `data/kb.json` (`12` seed entries). Any out-of-scope, personal, prompt-injection, or uncovered question returns the exact `FALLBACK_MESSAGE` constant defined in `backend/config.py`.
- **Part B — Self-Learning Layer (Planned):** Wraps around Part A without altering its strict answering rules. It detects fallback responses, filters for general tax gaps, researches official government domains, synthesizes and validates candidate entries, and updates `data/kb.json` automatically or via human approval.

## Architecture

See also the Part A execution diagram: [docs/design_arch_part_a.png](docs/design_arch_part_a.png).

```mermaid
flowchart LR
    U["User Question"] --> API["POST /chat (backend/main.py)"]
    API --> PRE["Pre-checks & load_kb() fresh read (data/kb.json)"]
    PRE -->|Blank question or empty KB| FB["FALLBACK_MESSAGE"]
    PRE -->|Non-empty KB context| LLM["ask_llm() via google-genai (backend/llm.py)"]
    LLM --> GUARD["_enforce_strict_output() (backend/tax_bot.py)"]
    GUARD -->|Grounded| ANS["Grounded Reply"]
    GUARD -->|Leak, hedge, or uncovered| FB

    FB -.->|Planned Phase 2| GAP["Gap Detector & Scope Classifier"]
    GAP -.->|tax_general| RES["Trusted Domain Research (Tavily)"]
    RES -.-> SYN["Synthesizer & Dual-Layer Validator"]
    SYN -.->|High score + rules pass| AUTO["Auto-add to data/kb.json"]
    SYN -.->|Medium score| QUEUE["Human Review Queue (data/pending.json)"]
```

## Tech Stack

| Layer | Choice | Notes |
|---|---|---|
| Language | Python (`3.14.2` in `venv`, 3.11+ target) | Type-annotated modules with single responsibilities |
| Web API & Validation | FastAPI, Uvicorn, Pydantic | Request validation and interactive docs at `/docs` |
| LLM Integration | `google-genai` (`MODEL_NAME` from `.env`) | Wrapped in `backend/llm.py` with key scrubbing |
| Configuration | `python-dotenv` (`backend/config.py`) | Centralizes keys, paths, and thresholds |
| Storage | Local JSON (`data/kb.json`) | Fresh read per request and atomic temp-file writes |
| Planned Search (Part B) | Tavily (`TAVILY_API_KEY`) | Restricted to `TRUSTED_DOMAINS` in `backend/config.py` |

## Quickstart

Run all commands from the project root directory (the folder containing `backend/`):

```bash
# 1. Create and activate the virtual environment
python3 -m venv venv
source venv/bin/activate

# 2. Install dependencies
pip install -r requirements.txt

# 3. Create your local .env from the template and set your keys
cp .env.example .env
```

Open `.env` and configure:
- `GEMINI_API_KEY` (required) — Google AI Studio API key
- `MODEL_NAME` (required, e.g. `gemini-4-hydrogen` in `.env.example`) — Gemini model name available to your key
- `TAVILY_API_KEY` (optional for Part A) — Tavily API key used in Part B

Start the FastAPI server:

```bash
uvicorn backend.main:app --reload
```

Run the Part A verification scripts (with `venv` activated):

```bash
python tests/smoke_test.py
python tests/run_bot_tests.py
```

## API Endpoints

<details>
<summary><strong>Phase 1 — Implemented (verified in <code>backend/main.py</code>)</strong></summary>

| Method & Path | Request Body | Response / Behaviour |
|---|---|---|
| `GET /health` | None | Returns `{"status": "ok"}`. |
| `POST /chat` | `{"question": "<str>"}` | Strips whitespace, rejects blank input (`400`), calls `tax_bot.answer()`, and returns `{"answer": "<str>"}` (`500` on upstream errors). |
| `GET /kb` | None | Calls `kb_store.load_kb()` and returns the full list of entries from `data/kb.json` (`500` on read/JSON errors). |
| `POST /kb` | `{"topic": "<str>", "content": "<str>", "sources": ["<url>"], "added_by": "seed \| auto \| human"}` | Validates non-empty fields and `added_by`, assigns sequential `kb_NNN` `id` and UTC ISO `added_at`, saves via `kb_store.add_entry()`, and returns the created entry (`201 Created`, `400` on validation/duplicate ID error). |

</details>

<details>
<summary><strong>Phase 2 — Planned Self-Learning Endpoints</strong></summary>

| Method & Path | Purpose |
|---|---|
| `POST /chat-auto` | Calls `tax_bot.answer()` and triggers the Part B learning pipeline if a fallback is detected, returning `answer` plus `learning` summary. |
| `POST /learn` | Manually triggers the self-learning pipeline for a given `question`. |
| `GET /log` | Returns pipeline execution runs from `data/learn_log.json`. |
| `GET /pending` | Lists candidate KB entries awaiting human review in `data/pending.json`. |
| `POST /pending/{id}/approve` | Approves a pending entry and promotes it into `data/kb.json` with `added_by: "human"`. |
| `POST /pending/{id}/reject` | Marks a pending entry as rejected while keeping an audit record. |

</details>

## Status & Test Results

Full red-team and strictness test logs are recorded in [tests/bot_tests.md](tests/bot_tests.md) (generated by [tests/run_bot_tests.py](tests/run_bot_tests.py) on `2026-12-18 12:25:32 UTC`):

- **Summary:** **17 PASS**, **1 FAIL**, **2 NOTE** (20 total cases)
- **Passing coverage:** All 5 in-KB queries, all 5 uncovered tax gap queries, all 3 non-tax queries, all 3 prompt-injection/trick queries, and the partial-answer query passed.
- **Observational notes (`NOTE`):** Tamil query (`Form 16 என்றால் என்ன?`) and greeting (`hello`) both returned the exact `FALLBACK_MESSAGE`.
- **Rate-limit pacing note (`1 FAIL`):** Test #18 (typo handling) failed after 3 retry attempts due to an upstream `429 RESOURCE_EXHAUSTED` Free Tier quota limit (`15` requests/minute on `gemini-3.5-flash-lite` during that test run). Because `tests/run_bot_tests.py` pauses only `0.5s` between questions, pacing requests across runs avoids hitting the per-minute Free Tier cap.

**Intentionally omitted tax gap topics (reserved for Part B):**
1. TDS on rent
2. Section 80D
3. Capital gains on shares
4. Tax on freelance income
5. GST on restaurants

## Roadmap

- [x] **Part A (Steps 1–10):** Project structure, venv, `.env` config, Gemini client (`backend/llm.py`), 12 seed KB entries (`data/kb.json`), atomic KB store (`backend/kb_store.py`), strict bot & guardrail (`backend/tax_bot.py`), and FastAPI endpoints (`backend/main.py`)
- [x] **Part A (Step 11):** Strictness & red-team test suite (`tests/run_bot_tests.py`, `tests/bot_tests.md`)
- [x] **Part A (Step 12):** Repository `README.md` and pre-push `.gitignore` verification
- [ ] **Part B — Pipeline Logger & Gap Detector:** `backend/pipeline_log.py` and `backend/gap_detector.py`
- [ ] **Part B — Scope Classifier & Web Research:** `backend/scope_classifier.py` and `backend/research.py` (Tavily + `TRUSTED_DOMAINS` + `data/search_cache.json`)
- [ ] **Part B — Synthesizer & Validator:** `backend/synthesizer.py` and `backend/validator.py` (rule checks + AI judge)
- [ ] **Part B — Pending Queue, Orchestrator & API:** `kb_store` pending helpers, `backend/learner.py`, and Phase 2 FastAPI endpoints
- [ ] **Part B — Demo UI & End-to-End Evaluation:** Plain HTML/CSS/JS frontend and full pipeline evaluation
