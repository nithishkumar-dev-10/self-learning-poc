# self-learning-poc

A proof-of-concept Indian income tax chatbot (Part A) that answers strictly from `data/kb.json` and replies with a fixed fallback message when an answer is missing or out of scope.  
A Part B self-learning layer is planned around this bot to detect knowledge gaps, research trusted official tax sites, validate drafted entries, and update the KB safely.

---

## Setup & Installation (macOS)

Run all commands from the project root folder (the folder containing `backend/`):

1. Create and activate the virtual environment:
   ```zsh
   python3 -m venv venv
   source venv/bin/activate
   ```
2. Install dependencies:
   ```zsh
   pip install -r requirements.txt
   ```
3. Create `.env` from `.env.example` and fill in your secrets:
   ```zsh
   cp .env.example .env
   ```
   Open `.env` and set:
   - `GEMINI_API_KEY` — your Google AI Studio API key
   - `MODEL_NAME` — a Gemini Flash model available to your key
   - `TAVILY_API_KEY` — optional for Part A (used later in Part B)

---

## Running the Server & Tests

Start the FastAPI server from the project root:

```zsh
source venv/bin/activate
uvicorn backend.main:app --reload
```

- Health check: `http://127.0.0.1:8000/health`
- Interactive Swagger docs: `http://127.0.0.1:8000/docs`

Run the Part A strictness and red-team test suite:

```zsh
python tests/run_bot_tests.py
```

---

## API Endpoints

| Method & Path | Purpose |
|---|---|
| `GET /health` | Returns `{"status": "ok"}` to confirm the server is running |
| `POST /chat` | Accepts `{"question": "..."}` and returns `{"answer": "..."}` from `tax_bot.answer()` |
| `GET /kb` | Returns all current entries from `data/kb.json` |
| `POST /kb` | Validates `topic`, `content`, `sources`, and `added_by`, assigns `id` and `added_at`, and saves a new KB entry (`201`) |

---

## Intentionally Omitted Gap Topics (Reserved for Part B)

These five real tax topics are deliberately left out of `data/kb.json` so Part A returns the fallback message and Part B can later learn them safely:

1. TDS on rent
2. Section 80D
3. Capital gains on shares
4. Tax on freelance income
5. GST on restaurants

---

## Part A Test Results

See [tests/bot_tests.md](tests/bot_tests.md) for the recorded Part A strictness and red-team test results across covered, omitted, off-topic, prompt-injection, partial, typo, Tamil, and empty-ish inputs.
