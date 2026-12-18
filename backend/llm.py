# Provides a single helper to send prompts to the Gemini API.

from google import genai
from google.genai import types

from backend.config import GEMINI_API_KEY, MODEL_NAME, TEMPERATURE

# Appended to the system prompt when json_mode=True so the model returns raw JSON only.
JSON_MODE_INSTRUCTION: str = (
    "Respond with valid JSON only. Do not include markdown code fences or extra text."
)


def ask_llm(
    system: str,
    prompt: str,
    temperature: float | None = None,
    json_mode: bool = False,
) -> str:
    """Send a system and user prompt to Gemini and return the reply text."""
    # Fall back to the default chatbot temperature when callers do not pass one.
    chosen_temperature = TEMPERATURE if temperature is None else temperature

    # Build the system instruction, adding an explicit JSON rule if JSON output is required.
    system_instruction = system
    if json_mode:
        system_instruction = (
            f"{system}\n\n{JSON_MODE_INSTRUCTION}" if system else JSON_MODE_INSTRUCTION
        )

    # Configure generation settings using the installed google-genai types.
    config_kwargs: dict[str, object] = {
        "system_instruction": system_instruction,
        "temperature": chosen_temperature,
    }
    if json_mode:
        # Ask the SDK itself to enforce JSON mime type in addition to the prompt instruction.
        config_kwargs["response_mime_type"] = "application/json"

    generation_config = types.GenerateContentConfig(**config_kwargs)

    try:
        # Create a client with the secret key from config.py and call the configured model.
        client = genai.Client(api_key=GEMINI_API_KEY)
        response = client.models.generate_content(
            model=MODEL_NAME,
            contents=prompt,
            config=generation_config,
        )
    except Exception as exc:
        # Scrub the API key just in case an upstream error string ever echoes it back.
        detail = str(exc)
        if GEMINI_API_KEY:
            detail = detail.replace(GEMINI_API_KEY, "[REDACTED]")
        raise RuntimeError(
            f"Gemini API call failed for model '{MODEL_NAME}'. "
            "Check GEMINI_API_KEY and MODEL_NAME in .env, your internet connection, "
            f"or your API quota. Details: {detail}"
        ) from exc

    # Fail clearly if Gemini returned an empty response (for example due to safety filters).
    reply_text = (response.text or "").strip()
    if not reply_text:
        raise RuntimeError(
            f"Gemini returned an empty response for model '{MODEL_NAME}'. "
            "Try rephrasing the prompt or checking API status."
        )

    return reply_text
