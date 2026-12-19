"""Fortuna: ai-stack's typed-decision backend (yes/no, choice, score as probabilities).

Fortuna answers a question about a piece of text by reading the model's probabilities
over a fixed option set, instead of generating a word and parsing it. Whimsy asks it
for the emotion of a reply (services/emotion.py) and falls back to KoboldCPP whenever
it can't.

The API is TypeSafe's /v1/systemone shape:
    POST {FORTUNA_URL}/v1/systemone
    {"state": "...", "questions": {"<id>": {"type": "choice", "instructions": "...",
                                            "criteria": [...] | {option: description}}}}
    -> {"answers": {"<id>": {"choice": "...", "probabilities": {...}, "confidence": 0.9}}}

Settings (environment):
    FORTUNA_URL       default http://fortuna:8009 (ai-net); empty turns Fortuna off
    FORTUNA_API_KEY   sent as "Authorization: Bearer <key>" when set
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path

import httpx

from campaign.files import append_lines

DEFAULT_URL = "http://fortuna:8009"
# One request can be several model passes (more than 16 options costs ceil(n/16)+1), and
# Fortuna serves one request at a time, so allow a queue of a few. A reply's feeling isn't
# worth holding the turn longer than this; the caller falls back to KoboldCPP.
TIMEOUT_S = 12.0
# After a failure, don't try again for this long: on an install without Fortuna every reply
# would otherwise wait on a lookup that can't succeed.
BACKOFF_S = 60.0


class FortunaError(RuntimeError):
    """Fortuna is off, unreachable, refused the request, or answered nonsense."""


class FortunaClient:
    def __init__(self, base_url: str | None, api_key: str | None = None,
                 timeout: float = TIMEOUT_S, transport: httpx.AsyncBaseTransport | None = None):
        self.base_url = (base_url or "").rstrip("/")
        self.api_key = api_key or None
        self.timeout = timeout
        self.transport = transport          # tests pass an httpx.MockTransport
        self._down_until = 0.0

    @property
    def enabled(self) -> bool:
        return bool(self.base_url)

    def available(self) -> bool:
        """Configured, and not inside the back-off after a recent failure."""
        return self.enabled and time.monotonic() >= self._down_until

    async def decide(self, state: str, questions: dict, timeout: float | None = None) -> dict:
        """The `answers` object for `questions` about `state`. Raises FortunaError on any
        failure, after which `available()` is False for BACKOFF_S. `timeout` overrides the
        client's for a request known to be long (each question is one model pass)."""
        if not self.enabled:
            raise FortunaError("Fortuna is not configured (FORTUNA_URL is empty)")
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        try:
            async with httpx.AsyncClient(timeout=timeout or self.timeout, transport=self.transport) as client:
                r = await client.post(f"{self.base_url}/v1/systemone", headers=headers,
                                      json={"state": state, "questions": questions})
            if r.status_code != 200:
                raise FortunaError(f"Fortuna answered {r.status_code}: {r.text[:200]}")
            answers = r.json().get("answers")
            if not isinstance(answers, dict) or set(answers) != set(questions):
                raise FortunaError("Fortuna's answer doesn't match the questions asked")
            return answers
        except FortunaError:
            self._down_until = time.monotonic() + BACKOFF_S
            raise
        except (httpx.HTTPError, ValueError) as e:
            self._down_until = time.monotonic() + BACKOFF_S
            raise FortunaError(f"Fortuna unreachable: {e}") from e

    async def choose(self, state: str, instructions: str, options) -> tuple[str, float]:
        """One choice question: (the chosen option, its probability). `options` is a list
        of option names or {option: description}."""
        answer = (await self.decide(state, {"q": {
            "type": "choice", "instructions": instructions, "criteria": options}}))["q"]
        choice = answer.get("choice")
        if choice not in options:
            self._down_until = time.monotonic() + BACKOFF_S
            raise FortunaError(f"Fortuna chose {choice!r}, which wasn't offered")
        return choice, float(answer.get("confidence") or 0.0)


    async def noul(self, state: str, questions: dict, timeout: float | None = None
                   ) -> dict[str, float]:
        """Yes/no questions {id: (instructions, criteria or None)} -> {id: P(true)}."""
        answers = await self.decide(state, {
            qid: {"type": "noul", "instructions": text, **({"criteria": crit} if crit else {})}
            for qid, (text, crit) in questions.items()}, timeout=timeout)
        try:
            return {qid: float(a["noul"]) for qid, a in answers.items()}
        except (KeyError, TypeError, ValueError) as e:
            self._down_until = time.monotonic() + BACKOFF_S
            raise FortunaError(f"Fortuna's yes/no answer is malformed: {e}") from e


ENGINES = ("fortuna", "kobold", "compare")


def engine(var: str) -> str:
    """The engine an environment variable picks for one decision (EMOTION_ENGINE,
    GUARD_ENGINE): fortuna (default; KoboldCPP when Fortuna can't answer), kobold, or
    compare (both; Fortuna's answer used, each pair logged by `log_compare`)."""
    mode = (os.environ.get(var) or "fortuna").strip().lower()
    return mode if mode in ENGINES else "fortuna"


def compare_log(name: str) -> Path:
    data = Path(os.environ.get("PANTHEON_DATA_DIR")
                or Path(__file__).resolve().parents[1] / "data")
    return data / "diagnostics" / f"{name}-compare.jsonl"


async def log_compare(name: str, row: dict) -> None:
    """Append one comparison row to data/diagnostics/<name>-compare.jsonl. Best effort."""
    try:
        path = compare_log(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(append_lines, path, [json.dumps(row)])
    except OSError as e:
        print(f"[fortuna] could not write the {name} compare log: {e}", flush=True)


async def timed(coro):
    """(result, error, milliseconds) for an awaitable; never raises. For compare mode,
    where one engine failing must not lose the other's answer."""
    start = time.perf_counter()
    try:
        return await coro, None, round((time.perf_counter() - start) * 1000)
    except Exception as e:  # noqa: BLE001 - returned to the caller, which records it
        return None, e, round((time.perf_counter() - start) * 1000)


_client: FortunaClient | None = None


def client() -> FortunaClient:
    """The process-wide client, configured from the environment on first use."""
    global _client
    if _client is None:
        _client = FortunaClient(os.environ.get("FORTUNA_URL", DEFAULT_URL),
                                os.environ.get("FORTUNA_API_KEY"))
    return _client
