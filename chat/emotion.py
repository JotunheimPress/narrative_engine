"""The emotion of a reply: Fortuna first, KoboldCPP as the fallback.

It drives the running mood and the relationship axes. Whimsy no longer shows
expression sprites (2026-11-16), so nothing here draws anything.

Fortuna (ai-stack's decision backend, services/fortuna.py) reads the model's
probabilities over the labels instead of generating a word and parsing it, and keeps the
call off KoboldCPP, which writes the story and does one generation at a time. Whenever
Fortuna can't answer (not running, an error, a timeout) the reply is classified by
KoboldCPP exactly as before, so a missing Fortuna costs nothing but the wait for a lookup,
and only once a minute (fortuna.BACKOFF_S).

EMOTION_ENGINE (environment) picks the path:
    fortuna   (default) Fortuna, else KoboldCPP
    kobold    KoboldCPP only, as before 2026-11-17
    compare   both at once; Fortuna's label is used (KoboldCPP's if Fortuna failed), and
              each pair is appended to data/diagnostics/emotion-compare.jsonl with
              confidences, timings and the start of the reply, to measure agreement
"""
from __future__ import annotations

import asyncio
import re
import time

from chat import fortuna
from campaign.ports import Model as KoboldClient

# The label sets and their valence live in Muninn (shared with Rhapsode).
from muninn.emotion import CORE_EMOTIONS, EMOTION_VALENCE, FULL_EMOTIONS, valence_of  # noqa: E402,F401

ENGINES = fortuna.ENGINES
# Fortuna reads up to its 16k-token context; a story passage is at most ~600 tokens. The
# KoboldCPP prompt keeps its old 1,500 characters.
FORTUNA_MAX_CHARS = 4000
KOBOLD_MAX_CHARS = 1500
INSTRUCTIONS = "Which emotion does the character express in this reply?"


def engine() -> str:
    return fortuna.engine("EMOTION_ENGINE")


async def classify(kobold: KoboldClient, reply: str, labels: list[str] | None = None) -> str:
    """Return one label describing the emotion of `reply`, from `labels` (default: the
    full 28, which is what mood and the relationship read)."""
    labels = labels or FULL_EMOTIONS
    default = "neutral" if "neutral" in labels else labels[0]
    if not reply.strip():
        return default
    mode = engine()
    client = fortuna.client()
    if mode == "kobold" or not client.available():
        return await classify_kobold(kobold, reply, labels, default)
    if mode == "compare":
        return await _compare(client, kobold, reply, labels, default)
    try:
        label, _ = await classify_fortuna(client, reply, labels)
        return label
    except fortuna.FortunaError as e:
        print(f"[emotion] Fortuna unavailable, using KoboldCPP: {e}", flush=True)
        return await classify_kobold(kobold, reply, labels, default)


async def classify_fortuna(client: fortuna.FortunaClient, reply: str,
                           labels: list[str]) -> tuple[str, float]:
    """(label, its probability) from Fortuna. Raises fortuna.FortunaError."""
    return await client.choose(reply[:FORTUNA_MAX_CHARS], INSTRUCTIONS, list(labels))


async def classify_kobold(kobold: KoboldClient, reply: str, labels: list[str],
                          default: str) -> str:
    """The label KoboldCPP names when asked for one word, or `default`."""
    options = ", ".join(labels)
    prompt = (
        "You are an emotion classifier. Read the character's reply and choose the single "
        f"emotion that best fits it from this list: {options}.\n"
        "Respond with ONLY that one word, nothing else.\n\n"
        f"Reply:\n{reply[:KOBOLD_MAX_CHARS]}\n\nEmotion:"
    )
    try:
        out = await kobold.generate_answer(prompt, {
            "max_length": 16, "temperature": 0.0, "top_p": 1.0, "rep_pen": 1.0})
    except Exception:
        return default

    word = re.sub(r"[^a-z]", "", out.strip().lower().split()[0]) if out.strip() else ""
    if word in labels:
        return word
    for e in labels:                        # substring fallback ("very happy" -> happy)
        if e in out.lower():
            return e
    return default


async def _compare(client, kobold, reply, labels, default) -> str:
    (f, f_err, f_ms), (k, _, k_ms) = await asyncio.gather(
        fortuna.timed(classify_fortuna(client, reply, labels)),
        fortuna.timed(classify_kobold(kobold, reply, labels, default)))
    k = k or default
    row = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "fortuna": f[0] if f else None,
        "fortuna_confidence": round(f[1], 4) if f else None,
        "fortuna_error": str(f_err)[:200] if f_err else None,
        "fortuna_ms": f_ms,
        "kobold": k,
        "kobold_ms": k_ms,
        "agree": bool(f) and f[0] == k,
        "labels": len(labels),
        "reply": reply[:300],
    }
    await fortuna.log_compare("emotion", row)
    return f[0] if f else k
