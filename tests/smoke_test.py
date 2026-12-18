# Smoke test for Step 5: verifies a single live call to Gemini via ask_llm.

from pathlib import Path
import sys

# Ensure the project root is on sys.path when running `python tests/smoke_test.py`.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.llm import ask_llm


def main() -> None:
    """Send a simple greeting prompt to Gemini and print the response."""
    reply = ask_llm(
        system="You are a helpful assistant.",
        prompt="say hello and ask me in two sentence",
    )
    print(reply)


if __name__ == "__main__":
    main()
