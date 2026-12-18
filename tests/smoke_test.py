# Interactive smoke test for Step 8: lets you ask questions in the terminal via tax_bot.answer().

from pathlib import Path
import sys

# Ensure the project root is on sys.path when running `python tests/smoke_test.py`.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.config import FALLBACK_MESSAGE
from backend.tax_bot import answer


def main() -> None:
    """Prompt for questions in a loop and print the tax bot reply and fallback check."""
    try:
        while True:
            question = input("Ask a question (or type 'exit' to quit): ").strip()

            # Skip blank lines without spending an API call.
            if not question:
                continue

            # Exit cleanly when the user types exit or quit in any casing.
            if question.lower() in {"exit", "quit"}:
                print("Goodbye!")
                break

            try:
                reply = answer(question)
            except Exception as exc:
                print(f"Error: {exc}")
                print("-" * 50)
                continue

            print(f"Reply: {reply}")
            print(f"reply == FALLBACK_MESSAGE: {reply == FALLBACK_MESSAGE}")
            print("-" * 50)
    except (KeyboardInterrupt, EOFError):
        # Print a short message instead of a traceback when the user presses Ctrl+C.
        print("\nExiting smoke test. Goodbye!")


if __name__ == "__main__":
    main()
