# Orchestrates one complete Part B learning attempt (Step 8).
#
# Public contract:
#   learn(question, bot_reply=None, history=None) -> {
#       "decision": str,
#       "reason": str,
#       "new_answer": str | None,
#       "resolved": bool,
#   }
#
# The steps run in order:
#   1. Detect whether the bot used its fallback message (a gap).
#   2. Block duplicate in-flight runs and recently failed questions (cooldown).
#   3. Classify scope with history; stop if not tax or not KB-useful.
#   4. Research trusted official sources using the clean_question.
#   5. Synthesize one short KB entry using clean_question.
#   6. Validate it; reject, queue for human review, or auto-add to the KB.
#   7. If auto-added, re-ask the bot and report whether the answer is resolved.
#
# Safety rules:
#   - Every run ends with pipeline_log.end_run(), including failures.
#   - Errors fail closed: decision "failed" and nothing is written to the KB.
#   - The in-flight lock is always released in a finally block.
#   - Model calls are budgeted conservatively; JSON steps may retry once.
#   - A whole-run time limit stops slow runs before they can spend more quota.

import math
import sys
import threading
import time
from pathlib import Path
from typing import Any

from backend import (
    config,
    gap_detector,
    kb_store,
    pipeline_log,
    research,
    scope_classifier,
    synthesizer,
    tax_bot,
    validator,
)

# Defaults used if a setting is removed from config.py during local testing.
MAX_CALLS_PER_RUN: int = 8
COOLDOWN_MINUTES: float = 10
RUN_TIME_LIMIT_SECONDS: float = 120

# Thread lock protects the two in-memory guard structures below.
# They are intentionally in memory for this PoC: they protect this server process.
_GUARD_LOCK = threading.Lock()

# Normalized questions currently being learned by a run.
_IN_FLIGHT: set[str] = set()

# Normalized question -> time.monotonic() when its last run failed.
_FAILED_AT: dict[str, float] = {}


class _SafeRunLimitTimeout(TimeoutError):
    """Timeout from the run budget whose message contains only safe guidance."""


class _SafeRunLimitBudget(RuntimeError):
    """Budget error from run controls whose message contains only safe guidance."""


def _normalize_question(question: Any) -> str:
    """Normalize a question so case, spacing and trailing punctuation do not matter."""
    if not isinstance(question, str):
        return ""
    cleaned = " ".join(question.strip().lower().split())
    cleaned = cleaned.strip("\"'`“”‘’")
    return cleaned.rstrip("?.!,;:…").strip()


def _preview(text: Any, limit: int = 140) -> str:
    """Make a short single-line preview for the pipeline log."""
    clean = " ".join(str(text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[: limit - 1].rstrip() + "…"


def _redact_debug_text(text: str) -> str:
    """Remove configured API keys before logging exception details to stderr."""
    redacted = text
    for setting_name in ("GEMINI_API_KEY", "TAVILY_API_KEY"):
        secret = str(getattr(config, setting_name, "") or "").strip()
        if secret:
            redacted = redacted.replace(secret, "[REDACTED]")
    return redacted


def _log_error_detail(context: str, exc: BaseException) -> None:
    """Write detailed diagnostics only to server stderr, never to API or log JSON."""
    message = _redact_debug_text(str(exc).strip())
    detail = f"{type(exc).__name__}: {message}" if message else type(exc).__name__
    print(f"{context}: {detail}", file=sys.stderr)


def _public_error_text(exc: BaseException) -> str:
    """Return public-safe error text without raw exception messages or filesystem paths."""
    if isinstance(exc, (_SafeRunLimitTimeout, _SafeRunLimitBudget)):
        return str(exc).strip() or type(exc).__name__
    return f"{type(exc).__name__} (details hidden; check server log)"


def _number_setting(name: str, default: float) -> float:
    """Read a numeric config setting safely, falling back to a safe default."""
    raw_value = getattr(config, name, default)
    if isinstance(raw_value, bool):
        return float(default)
    try:
        value = float(raw_value)
    except (TypeError, ValueError, OverflowError):
        return float(default)
    if not math.isfinite(value):
        return float(default)
    return value


def _max_calls_per_run() -> int:
    """Return the model-call budget for one run as a non-negative integer."""
    value = _number_setting("MAX_CALLS_PER_RUN", MAX_CALLS_PER_RUN)
    return max(0, int(value))


def _cooldown_seconds() -> float:
    """Return the cooldown duration in seconds, never negative."""
    return max(0.0, _number_setting("COOLDOWN_MINUTES", COOLDOWN_MINUTES) * 60.0)


def _run_time_limit_seconds() -> float:
    """Return the maximum seconds one run may take, never negative."""
    return max(
        0.0, _number_setting("RUN_TIME_LIMIT_SECONDS", RUN_TIME_LIMIT_SECONDS)
    )


def _scope_min_confidence() -> float:
    """Return a finite confidence threshold in [0, 1], falling back safely."""
    value = _number_setting("SCOPE_MIN_CONFIDENCE", 0.7)
    if not math.isfinite(value) or not (0.0 <= value <= 1.0):
        return 0.7
    return value


def _cooldown_reason(remaining: float) -> str:
    """Explain how long remains before a failed question can be retried."""
    cooldown_minutes = _cooldown_seconds() / 60.0
    return (
        f"This question failed recently; try again in about "
        f"{int(math.ceil(remaining))} seconds "
        f"(cooldown is {cooldown_minutes:.1f} minutes)."
    )


def _new_budget(started_at: float) -> dict[str, Any]:
    """Create a small per-run budget record for call count and elapsed time."""
    return {
        "started_at": started_at,
        "used_calls": 0,
        "max_calls": _max_calls_per_run(),
        "time_limit_seconds": _run_time_limit_seconds(),
    }


def _check_limits(
    budget: dict[str, Any], step_name: str, planned_calls: int = 0
) -> None:
    """Stop safely if time is up or the planned model calls exceed the budget.

    JSON-returning steps may retry once, so callers reserve the worst case
    (usually 2 calls) before starting that step. This guarantees a retry can
    never silently push the run past MAX_CALLS_PER_RUN.
    """
    elapsed = time.monotonic() - float(budget["started_at"])
    if elapsed >= float(budget["time_limit_seconds"]):
        raise _SafeRunLimitTimeout(
            f"Learning run exceeded its {budget['time_limit_seconds']:.0f}-second "
            f"time limit before {step_name}. Raise RUN_TIME_LIMIT_SECONDS in "
            "config.py or check for slow network/API responses."
        )

    used = int(budget["used_calls"])
    limit = int(budget["max_calls"])
    reserve = max(0, int(planned_calls))
    if reserve and used + reserve > limit:
        raise _SafeRunLimitBudget(
            f"Learning run needs {used + reserve} model calls before {step_name}, "
            f"but MAX_CALLS_PER_RUN is {limit}. Raise MAX_CALLS_PER_RUN in config.py."
        )
    budget["used_calls"] = used + reserve


def _claim_in_flight(key: str) -> bool:
    """Atomically mark a normalized question as currently learning.

    Returns False when another run already owns this question. That check is
    the line that prevents two parallel runs for the same question.
    """
    with _GUARD_LOCK:
        if key in _IN_FLIGHT:
            return False
        _IN_FLIGHT.add(key)
        return True


def _release_in_flight(key: str) -> None:
    """Remove a question from the in-flight set so future runs can proceed."""
    with _GUARD_LOCK:
        _IN_FLIGHT.discard(key)


def _prune_failed_locked(now: float, cooldown_seconds: float) -> None:
    """Drop expired cooldown entries. Caller must hold _GUARD_LOCK."""
    expired = [
        failed_key
        for failed_key, failed_at in _FAILED_AT.items()
        if now - failed_at >= cooldown_seconds
    ]
    for failed_key in expired:
        _FAILED_AT.pop(failed_key, None)


def _remaining_cooldown_seconds(key: str) -> float:
    """Return seconds left in this question's failure cooldown, or 0.0."""
    cooldown_seconds = _cooldown_seconds()
    if cooldown_seconds <= 0.0:
        return 0.0

    now = time.monotonic()
    with _GUARD_LOCK:
        _prune_failed_locked(now, cooldown_seconds)
        failed_at = _FAILED_AT.get(key)
    if failed_at is None:
        return 0.0
    return max(0.0, cooldown_seconds - (now - failed_at))


def _remember_failed(key: str) -> None:
    """Start or restart the cooldown clock for a question whose run failed."""
    if not key:
        return
    now = time.monotonic()
    with _GUARD_LOCK:
        _FAILED_AT[key] = now
        _prune_failed_locked(now, _cooldown_seconds())


def _forget_failed(key: str) -> None:
    """Clear an old failure cooldown after the question has been processed."""
    if not key:
        return
    with _GUARD_LOCK:
        _FAILED_AT.pop(key, None)


def _update_cooldown(key: str, decision: str) -> None:
    """Remember only failed runs for cooldown; clear old state otherwise."""
    if not key:
        return
    if decision == "failed":
        _remember_failed(key)
    elif decision not in ("ignored_in_flight", "ignored_cooldown"):
        _forget_failed(key)


def _safe_log_step(run_id: str, name: str, status: str, detail: str) -> None:
    """Best-effort log write for use after a KB/queue write has already succeeded."""
    try:
        pipeline_log.log_step(run_id, name, status, detail)
    except Exception:
        # The main outcome (for example "added") is already saved. Do not turn a
        # logging problem after a successful write into a misleading failed run.
        pass


def _make_summary(
    decision: str,
    reason: str,
    new_answer: str | None = None,
    resolved: bool = False,
) -> dict[str, Any]:
    """Build the fixed summary shape returned by learn()."""
    return {
        "decision": decision,
        "reason": reason,
        "new_answer": new_answer,
        "resolved": bool(resolved),
    }


def _run_pipeline(
    run_id: str,
    raw_question: str,
    key: str,
    bot_reply: str | None,
    history: list[dict] | None,
    budget: dict[str, Any],
    state: dict[str, Any],
) -> dict[str, Any]:
    """Run steps 1 to 6 in order and return the final summary."""
    # Step 1: get the bot reply if the caller did not supply one, then check gap.
    state["step"] = "gap_detector"
    preclaimed = False
    if bot_reply is None:
        _check_limits(budget, "tax_bot.answer", planned_calls=1)

        # For /learn, block duplicate/failed questions before spending a bot call.
        blocked_decision: str | None = None
        blocked_reason = ""
        blocked_step = ""
        with _GUARD_LOCK:
            if key in _IN_FLIGHT:
                blocked_decision = "ignored_in_flight"
                blocked_reason = (
                    "The same question is already being learned by another run."
                )
                blocked_step = "in_flight_guard"
            else:
                cooldown_seconds = _cooldown_seconds()
                now = time.monotonic()
                if cooldown_seconds > 0.0:
                    _prune_failed_locked(now, cooldown_seconds)
                failed_at = _FAILED_AT.get(key)
                remaining = (
                    max(0.0, cooldown_seconds - (now - failed_at))
                    if failed_at is not None and cooldown_seconds > 0.0
                    else 0.0
                )
                if remaining > 0.0:
                    blocked_decision = "ignored_cooldown"
                    blocked_reason = _cooldown_reason(remaining)
                    blocked_step = "cooldown_guard"
                else:
                    _IN_FLIGHT.add(key)
                    state["claimed"] = True
                    preclaimed = True

        if blocked_decision is not None:
            state["step"] = blocked_step
            pipeline_log.log_step(run_id, blocked_step, "ignored", blocked_reason)
            return _make_summary(blocked_decision, blocked_reason)

        reply_text = tax_bot.answer(raw_question)
    else:
        _check_limits(budget, "gap_detector", planned_calls=0)
        reply_text = bot_reply

    gap_found = gap_detector.is_gap(reply_text)
    pipeline_log.log_step(
        run_id,
        "gap_detector",
        "ok",
        f"gap={str(gap_found).lower()}; reply={_preview(reply_text)}",
    )
    if not gap_found:
        return _make_summary(
            "not_gap",
            "The bot reply was not the fallback message, so learning was skipped.",
        )

    # Step 2a: prevent the same normalized question from running twice at once.
    state["step"] = "in_flight_guard"
    _check_limits(budget, "in_flight_guard", planned_calls=0)
    if not preclaimed:
        claimed = _claim_in_flight(key)
        if not claimed:
            reason = "The same question is already being learned by another run."
            pipeline_log.log_step(run_id, "in_flight_guard", "ignored", reason)
            return _make_summary("ignored_in_flight", reason)
        state["claimed"] = True
    pipeline_log.log_step(
        run_id, "in_flight_guard", "ok", "No other run is learning this question."
    )

    # Step 2b: do not retry a recently failed question until its cooldown ends.
    guard_step = "cooldown_guard"
    state["step"] = guard_step
    remaining = _remaining_cooldown_seconds(key)
    if remaining > 0.0:
        reason = _cooldown_reason(remaining)
        pipeline_log.log_step(run_id, guard_step, "ignored", reason)
        return _make_summary("ignored_cooldown", reason)
    pipeline_log.log_step(
        run_id, guard_step, "ok", "No active cooldown for this question."
    )

    # Step 3: classify scope, usefulness and rewrite the question with history.
    state["step"] = "scope_classifier"
    _check_limits(budget, "scope_classifier", planned_calls=2)
    classification = scope_classifier.classify(raw_question, history=history)
    if not isinstance(classification, dict):
        raise ValueError(
            "Scope classifier returned an unexpected result (expected a dictionary)."
        )

    is_tax = classification.get("is_tax") is True
    kb_useful = classification.get("kb_useful") is True
    classifier_reason = str(classification.get("reason", "unknown") or "unknown")
    confidence_raw = classification.get("confidence", 0.0)
    if isinstance(confidence_raw, bool) or not isinstance(confidence_raw, (int, float)):
        confidence = 0.0
    else:
        confidence = float(confidence_raw)
        if not math.isfinite(confidence) or not (0.0 <= confidence <= 1.0):
            confidence = 0.0

    clean_question = classification.get("clean_question")
    if not isinstance(clean_question, str) or not clean_question.strip():
        # Fail safe: if the rewrite is missing, keep the user's original wording.
        clean_question = raw_question
    clean_question = clean_question.strip()

    min_confidence = _scope_min_confidence()
    scope_status = (
        "ok" if is_tax and kb_useful and confidence >= min_confidence else "ignored"
    )
    pipeline_log.log_step(
        run_id,
        "scope_classifier",
        scope_status,
        f"is_tax={str(is_tax).lower()}, kb_useful={str(kb_useful).lower()}, "
        f"confidence={confidence:.2f}, reason={classifier_reason}, "
        f"clean_question={_preview(clean_question, 100)}",
    )

    if not is_tax:
        return _make_summary(
            "ignored_not_tax",
            f"Question is not about tax (classifier reason: {classifier_reason}).",
        )
    if not kb_useful or confidence < min_confidence:
        if not kb_useful:
            reason = (
                "Question is not useful for a general tax knowledge base "
                f"(classifier reason: {classifier_reason})."
            )
        else:
            reason = (
                f"Scope confidence {confidence:.2f} is below the minimum "
                f"{min_confidence:.2f} (classifier reason: {classifier_reason})."
            )
        return _make_summary("ignored_not_useful", reason)

    # Step 4: research trusted official sources using the clean rewritten question.
    state["step"] = "research"
    _check_limits(budget, "research", planned_calls=0)
    sources = research.research(clean_question)
    if not isinstance(sources, list):
        sources = []
    pipeline_log.log_step(
        run_id,
        "research",
        "ok" if sources else "empty",
        f"{len(sources)} source(s) found for: {_preview(clean_question)}",
    )
    if not sources:
        return _make_summary(
            "no_sources",
            "Research found no usable trusted sources for this question.",
        )

    # Step 5: synthesize a short entry from the sources using clean_question.
    state["step"] = "synthesizer"
    _check_limits(budget, "synthesizer", planned_calls=2)
    entry = synthesizer.synthesize(clean_question, sources)
    if not isinstance(entry, dict):
        raise ValueError(
            "Synthesizer returned an unexpected result (expected a dictionary)."
        )
    answerable = entry.get("answerable") is True
    pipeline_log.log_step(
        run_id,
        "synthesizer",
        "ok" if answerable else "not_answerable",
        f"answerable={str(answerable).lower()}, topic={_preview(entry.get('topic'))}",
    )
    if not answerable:
        return _make_summary(
            "no_sources",
            "The retrieved sources did not clearly answer the question, so no entry was drafted.",
        )

    # Step 6: validate the drafted entry with rules plus the independent judge.
    state["step"] = "validator"
    _check_limits(budget, "validator", planned_calls=2)
    validation = validator.validate(entry, sources)
    if not isinstance(validation, dict):
        raise ValueError(
            "Validator returned an unexpected result (expected a dictionary)."
        )

    validation_decision = validation.get("decision")
    score_raw = validation.get("score", 0.0)
    if isinstance(score_raw, bool) or not isinstance(score_raw, (int, float)):
        score = 0.0
    else:
        score = float(score_raw)
        if not math.isfinite(score) or not (0.0 <= score <= 1.0):
            score = 0.0
    notes_raw = validation.get("notes", "")
    notes = notes_raw.strip() if isinstance(notes_raw, str) else ""

    pipeline_log.log_step(
        run_id,
        "validator",
        str(validation_decision or "unknown"),
        f"decision={validation_decision}, score={score:.2f}, notes={_preview(notes)}",
    )

    if validation_decision == "rejected":
        reason = notes or f"Validator rejected the entry (score {score:.2f})."
        return _make_summary("rejected", reason)

    if validation_decision == "pending":
        state["step"] = "pending_queue"
        _check_limits(budget, "pending_queue", planned_calls=0)
        pending_payload = dict(entry)
        pending_payload["question"] = clean_question
        pending_payload["score"] = score
        pending_payload["validator_notes"] = notes
        saved_pending = kb_store.add_pending(pending_payload)
        pending_id = (
            saved_pending.get("id", "pending item")
            if isinstance(saved_pending, dict)
            else "pending item"
        )
        _safe_log_step(
            run_id,
            "pending_queue",
            "queued",
            f"Queued as {pending_id} with score {score:.2f}.",
        )
        reason = f"Queued for human review (validator score {score:.2f})."
        if notes:
            reason = f"{reason} {notes}"
        return _make_summary("queued", reason)

    if validation_decision == "auto_add":
        # Reserve the re-ask call BEFORE writing, so a tight budget cannot fail
        # the run after the KB has already been changed.
        state["step"] = "kb_add"
        _check_limits(budget, "kb_add_and_reask", planned_calls=1)
        applies_to_raw = entry.get("applies_to", "not stated")
        applies_to = (
            applies_to_raw.strip()
            if isinstance(applies_to_raw, str) and applies_to_raw.strip()
            else "not stated"
        )
        saved_entry = kb_store.add_auto_entry(entry, score, applies_to)
        saved_id = (
            saved_entry.get("id", "entry")
            if isinstance(saved_entry, dict)
            else "entry"
        )
        _safe_log_step(
            run_id,
            "kb_add",
            "added",
            f"Added {saved_id} to the knowledge base with score {score:.2f}.",
        )

        # Step 7: re-ask the bot. The entry is already saved, so a failure here
        # is reported as unresolved rather than hiding a successful KB write.
        state["step"] = "re_ask"
        try:
            new_answer = tax_bot.answer(raw_question)
            if not isinstance(new_answer, str):
                new_answer = ""
            resolved = bool(new_answer.strip()) and not gap_detector.is_gap(new_answer)
            _safe_log_step(
                run_id,
                "re_ask",
                "ok" if resolved else "unresolved",
                f"resolved={str(resolved).lower()}; answer={_preview(new_answer)}",
            )
            reason = f"Added to the knowledge base (validator score {score:.2f})."
            if notes:
                reason = f"{reason} {notes}"
            if not resolved:
                reason = (
                    f"{reason} The re-asked bot still returned the fallback message."
                )
            return _make_summary("added", reason, new_answer, resolved)
        except Exception as exc:
            _log_error_detail("Learner re-ask failed", exc)
            new_answer = None
            resolved = False
            reason = (
                f"Added to the knowledge base (validator score {score:.2f}), "
                f"but re-asking the bot failed: {_public_error_text(exc)}"
            )
            _safe_log_step(run_id, "re_ask", "failed", reason)
            return _make_summary("added", reason, new_answer, resolved)

    raise ValueError(
        f"Validator returned unknown decision '{validation_decision}'. "
        "Expected 'auto_add', 'pending', or 'rejected'."
    )


def _ensure_log_file_restored(log_path: Path, original: str | None) -> None:
    """Restore data/learn_log.json after the offline smoke test (test helper)."""
    if original is None:
        log_path.unlink(missing_ok=True)
    else:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(original, encoding="utf-8")


def learn(
    question: str,
    bot_reply: str | None = None,
    history: list[dict] | None = None,
) -> dict[str, Any]:
    """Run one full learning attempt for a question and return its summary.

    `bot_reply` can be passed when the caller already asked the bot, avoiding
    a duplicate first call. `history` is forwarded to the scope classifier so
    follow-up questions can be rewritten into standalone questions.
    """
    raw_question = question.strip() if isinstance(question, str) else ""
    key = _normalize_question(raw_question)
    started_at = time.monotonic()

    # If the run cannot even be created in the log, do nothing else.
    try:
        run_id = pipeline_log.start_run(raw_question)
    except Exception as exc:
        _log_error_detail("Could not start pipeline run", exc)
        return _make_summary(
            "failed",
            f"Could not start a pipeline run: {_public_error_text(exc)}",
        )

    budget = _new_budget(started_at)
    state: dict[str, Any] = {"claimed": False, "step": "input"}
    result: dict[str, Any] | None = None

    try:
        if not key:
            state["step"] = "input"
            reason = "The question is empty, so there is nothing to learn."
            pipeline_log.log_step(run_id, "input", "rejected", reason)
            result = _make_summary("failed", reason)
        else:
            result = _run_pipeline(
                run_id=run_id,
                raw_question=raw_question,
                key=key,
                bot_reply=bot_reply,
                history=history,
                budget=budget,
                state=state,
            )
    except Exception as exc:
        _log_error_detail(f"Learning failed during {state['step']}", exc)
        decision = "failed"
        reason = (
            f"Learning failed during {state['step']}: {_public_error_text(exc)}"
        )
        _safe_log_step(run_id, "error", "failed", reason)
        result = _make_summary(decision, reason)
    finally:
        if result is None:
            result = _make_summary(
                "failed", "Learning stopped without a result; nothing was learned."
            )
        decision = str(result.get("decision", "failed"))
        try:
            # Record failure cooldown before releasing the in-flight key so a
            # waiting concurrent request cannot slip past the cooldown window.
            _update_cooldown(key, decision)
        finally:
            # This finally block is the only place the in-flight lock is released.
            if state["claimed"]:
                _release_in_flight(key)

    # Always close the log record, even for early exits and exceptions.
    try:
        pipeline_log.end_run(run_id, str(result["decision"]), str(result["reason"]))
    except Exception as exc:
        # A broken log file must not crash the API. Keep the real outcome and
        # explain that the final status could not be saved.
        _log_error_detail("Could not save final run status", exc)
        result = dict(result)
        result["reason"] = (
            f"{result['reason']} (Could not save final run status: "
            f"{_public_error_text(exc)})"
        )

    return result


if __name__ == "__main__":
    # Offline smoke test: fake every API-using module, snapshot the real log,
    # and restore everything at the end so no data files or logs are polluted.
    failures = [0]
    log_path = Path(pipeline_log.LOG_PATH)
    had_log = log_path.exists()
    original_log = log_path.read_text(encoding="utf-8") if had_log else None

    original_tax_answer = tax_bot.answer
    original_classify = scope_classifier.classify
    original_research = research.research
    original_synthesize = synthesizer.synthesize
    original_validate = validator.validate
    original_add_auto = kb_store.add_auto_entry
    original_add_pending = kb_store.add_pending

    def record(label: str, condition: bool, detail: str) -> None:
        """Print one PASS/FAIL line and update the shared failure counter."""
        if not condition:
            failures[0] += 1
        print(f"[{'PASS' if condition else 'FAIL'}] {label}: {detail}")

    try:
        # 1. Non-gap: bot already answered normally, so learning stops at step 1.
        def fail_if_classify_ran(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError("classifier must not run for a non-gap reply")

        tax_bot.answer = lambda q: "TDS on rent is generally 10% for land or building."
        scope_classifier.classify = fail_if_classify_ran
        result = learn("[smoke] non-gap covered question")
        record(
            "Non-gap reply stops before classification",
            result["decision"] == "not_gap"
            and result["new_answer"] is None
            and result["resolved"] is False,
            str(result),
        )

        # 2. Non-tax gap: fallback reply but classification says not tax.
        classify_calls = {"count": 0}

        def fake_not_tax(question: str, history: Any = None) -> dict[str, Any]:
            classify_calls["count"] += 1
            return {
                "is_tax": False,
                "kb_useful": False,
                "reason": "not_tax",
                "confidence": 0.0,
                "clean_question": question,
            }

        def fail_if_research_ran(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError("research must not run for a non-tax question")

        tax_bot.answer = lambda q: config.FALLBACK_MESSAGE
        scope_classifier.classify = fake_not_tax
        research.research = fail_if_research_ran
        result = learn("[smoke] who won the cricket match?")
        record(
            "Non-tax gap is ignored",
            result["decision"] == "ignored_not_tax" and classify_calls["count"] == 1,
            str(result),
        )

        # 3. Controlled learning path: all AI/web modules are faked, then the
        #    auto-add path must write metadata and resolve on the re-ask.
        question = "[smoke] What is the TDS rate on rent?"
        clean_question = "What is the TDS rate on rent?"
        source_url = "https://www.incometaxindia.gov.in/smoke-tds-rent"
        seen: dict[str, Any] = {"add_auto": None}

        def fake_classify_ok(question_arg: str, history: Any = None) -> dict[str, Any]:
            seen["classify_question"] = question_arg
            seen["classify_history"] = history
            return {
                "is_tax": True,
                "kb_useful": True,
                "reason": "general",
                "confidence": 0.95,
                "clean_question": clean_question,
            }

        def fake_research(query: str) -> list[dict[str, str]]:
            seen["research_query"] = query
            return [{"url": source_url, "title": "TDS on rent", "text": "TDS is 10% on rent."}]

        def fake_synthesize(query: str, sources: list[dict[str, str]]) -> dict[str, Any]:
            seen["synthesize_query"] = query
            return {
                "answerable": True,
                "topic": "TDS rate on rent",
                "content": "TDS on rent of land or building is 10%.",
                "applies_to": "not stated",
                "sources_used": [source_url],
            }

        def fake_validate(entry: dict[str, Any], sources: list[dict[str, str]]) -> dict[str, Any]:
            return {
                "decision": "auto_add",
                "score": 0.93,
                "notes": "All claims are supported by the official source.",
                "unsupported_claims": [],
            }

        def fake_add_auto(
            entry: dict[str, Any], score: float, applies_to: str = "not stated"
        ) -> dict[str, Any]:
            seen["add_auto"] = {
                "topic": entry.get("topic"),
                "score": score,
                "applies_to": applies_to,
            }
            return {"id": "kb_smoke", **entry}

        tax_bot.answer = lambda q: "TDS on rent of land or building is 10%."
        scope_classifier.classify = fake_classify_ok
        research.research = fake_research
        synthesizer.synthesize = fake_synthesize
        validator.validate = fake_validate
        kb_store.add_auto_entry = fake_add_auto

        history = [{"role": "user", "content": "Please explain rent TDS."}]
        result = learn(
            question,
            bot_reply=config.FALLBACK_MESSAGE,
            history=history,
        )
        latest_run = pipeline_log.get_log()[-1]
        step_names = [step.get("name") for step in latest_run.get("steps", [])]
        expected_steps = {
            "gap_detector",
            "in_flight_guard",
            "cooldown_guard",
            "scope_classifier",
            "research",
            "synthesizer",
            "validator",
            "kb_add",
            "re_ask",
        }
        controlled_ok = (
            result["decision"] == "added"
            and result["resolved"] is True
            and result["new_answer"] == "TDS on rent of land or building is 10%."
            and seen.get("classify_question") == question
            and seen.get("classify_history") == history
            and seen.get("research_query") == clean_question
            and seen.get("synthesize_query") == clean_question
            and seen.get("add_auto")
            == {"topic": "TDS rate on rent", "score": 0.93, "applies_to": "not stated"}
            and expected_steps.issubset(set(step_names))
        )
        record(
            "Controlled auto-add learning path",
            controlled_ok,
            f"result={result}, latest_run_steps={step_names}",
        )

        # 4. Controlled pending path: medium score queues instead of writing KB.
        pending_seen: dict[str, Any] = {}

        def fake_validate_pending(
            entry: dict[str, Any], sources: list[dict[str, str]]
        ) -> dict[str, Any]:
            return {
                "decision": "pending",
                "score": 0.72,
                "notes": "Needs a human to confirm the wording.",
                "unsupported_claims": [],
            }

        def fake_add_pending(payload: dict[str, Any]) -> dict[str, Any]:
            pending_seen["payload"] = payload
            return {"id": "pend_smoke", **payload}

        validators = fake_validate_pending
        validator.validate = validators
        kb_store.add_pending = fake_add_pending
        result = learn(
            "[smoke] pending question about rent TDS",
            bot_reply=config.FALLBACK_MESSAGE,
        )
        record(
            "Controlled pending path queues for review",
            result["decision"] == "queued"
            and pending_seen.get("payload", {}).get("question") == clean_question
            and pending_seen.get("payload", {}).get("score") == 0.72
            and pending_seen.get("payload", {}).get("validator_notes")
            == "Needs a human to confirm the wording.",
            str(result),
        )
    finally:
        # Always restore every patched function and the original log file.
        tax_bot.answer = original_tax_answer
        scope_classifier.classify = original_classify
        research.research = original_research
        synthesizer.synthesize = original_synthesize
        validator.validate = original_validate
        kb_store.add_auto_entry = original_add_auto
        kb_store.add_pending = original_add_pending
        _ensure_log_file_restored(log_path, original_log if had_log else None)

    if failures[0]:
        raise SystemExit(f"{failures[0]} learner smoke test(s) failed")
    print("All learner smoke tests passed.")
