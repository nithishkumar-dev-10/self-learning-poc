# Holds project settings and constants in one place (fallback message, model name, paths).

import os
from pathlib import Path
from dotenv import load_dotenv

# Project root folder (one level above backend/) so paths work regardless of where commands run.
BASE_DIR: Path = Path(__file__).resolve().parent.parent

# Load environment variables from the .env file in the project root.
load_dotenv(BASE_DIR / ".env")


def _get_required_env(name: str, example: str) -> str:
    """Return a required environment variable or raise a clear setup error."""
    value = os.getenv(name, "").strip()
    if not value:
        raise ValueError(
            f"Missing required setting '{name}'. Please open .env in the project root "
            f"and add: {name}={example}"
        )
    return value


# Secret API key for calling Google's Gemini models (required).
GEMINI_API_KEY: str = _get_required_env("GEMINI_API_KEY", "your_gemini_api_key_here")

# Name of the Gemini model to use (required; loaded from .env so it is never hard-coded).
MODEL_NAME: str = _get_required_env("MODEL_NAME", "your_gemini_flash_model")

# Secret API key for Tavily web search in Part B (may be empty during Part A).
TAVILY_API_KEY: str = os.getenv("TAVILY_API_KEY", "").strip()

# Exact reply the strict tax bot must return when the KB does not cover a question (defined once).
FALLBACK_MESSAGE: str = "Sorry, I don't have enough information to answer that. I can only answer tax-related questions covered in my knowledge base."

# Path to the main knowledge base JSON file used by the tax chatbot.
KB_PATH: Path = BASE_DIR / "data" / "kb.json"

# Path to the human review queue JSON file for medium-confidence learned entries (Part B).
PENDING_PATH: Path = BASE_DIR / "data" / "pending.json"

# Path to the pipeline run log JSON file for debugging and demo visibility (Part B).
LOG_PATH: Path = BASE_DIR / "data" / "learn_log.json"

# Path to the local web search cache JSON file to avoid duplicate search API calls (Part B).
CACHE_PATH: Path = BASE_DIR / "data" / "search_cache.json"

# Low temperature for the strict tax bot; classifier, synthesizer, and judge use 0 explicitly.
TEMPERATURE: float = 0.1

# How the gap detector compares a bot reply with FALLBACK_MESSAGE ("equals" or "contains").
MATCH_MODE: str = "equals"

# Minimum scope-classifier confidence (0 to 1) required before researching a tax question.
SCOPE_MIN_CONFIDENCE: float = 0.7

# Maximum number of recent chat messages to include as conversation history.
MAX_HISTORY: int = 6

# Official websites allowed for Part B web research; checked in code even if search filters them.
# www hostnames are listed explicitly because research.py requires an exact hostname match
# (a subdomain is allowed only when it is named here after you verify it is official).
TRUSTED_DOMAINS: list[str] = [
    "incometax.gov.in",
    "www.incometax.gov.in",
    "incometaxindia.gov.in",
    "www.incometaxindia.gov.in",
    "indiacode.nic.in",
    "www.indiacode.nic.in",
]

# Maximum number of web pages to keep per research query (recommended range: 3 to 5).
MAX_SOURCES: int = 4

# Maximum characters kept from each fetched source page so prompts stay small and cheap.
MAX_SOURCE_CHARS: int = 4000

# Minimum validator score (0 to 1) for automatically adding a learned entry to kb.json.
AUTO_ADD_THRESHOLD: float = 0.85

# Minimum validator score (0 to 1) for sending a learned entry to human review instead of rejecting.
PENDING_THRESHOLD: float = 0.6

# Safety cap on total LLM/search calls allowed in a single Part B learning run.
MAX_CALLS_PER_RUN: int = 8

# Minimum minutes to wait before retrying a failed question so quotas are not wasted.
COOLDOWN_MINUTES: int = 10

# Maximum seconds a single Part B learning run may take before it stops safely.
RUN_TIME_LIMIT_SECONDS: int = 120
