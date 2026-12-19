"""The text client for the narrative engine, on Oracle's API (ORACLE_API_PLAN.md S-3).

Deliberately separate from `services/kobold.py`, which serves the story SPA and
streams prose over `/v1/chat/completions`. The engine has different needs:

  * **Raw completions, grammar and seed.** The engine builds its own prompt and
    sends it to Oracle's `/v1/completions` with `grammar` (GBNF) and `seed`.
    Grammar is the whole basis of §8 and the seed the whole basis of §9.2, so the
    engine reads Oracle's capabilities first: it refuses, with `LLMError`, a
    grammar or a raw prompt the engine can't take, rather than getting something
    else back, and records no seed when the engine can't honour one.
  * **No thinking.** Qwen3 emits `<think>` before answering, which collides with
    grammar-constrained JSON — under a grammar the model cannot emit the opening
    tag at all. Every engine call uses the ChatML prefilled-empty-think wrapper
    that `services/kobold.py` arrived at for its classifier calls.
  * **Recorded.** Every call returns a `Generation` carrying the seed, grammar
    hash, latency and prompt version. §12 makes storing these non-optional —
    arc-quality tuning is impossible without them. `store.py` (step 6) persists
    them; until then callers can read them off the return value.
"""

import hashlib
import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Optional

import httpx

DEFAULT_URL = os.environ.get("KOBOLD_URL", "http://oracle:5001")


class LLMError(RuntimeError):
    """The model was unreachable, or returned something unusable."""


@dataclass
class Generation:
    """One request/response pair, with everything needed to explain it later."""

    text: str
    prompt: str
    params: dict[str, Any]
    latency_ms: int
    seed: Optional[int] = None
    grammar_hash: str = ""
    prompt_version: str = ""
    stage: str = ""                      # "plan" | "expand" | "repair"
    attempt: int = 0                     # 0 = first try, 1.. = repairs
    truncated: bool = False              # hit max_tokens — output is not complete
    raw: dict[str, Any] = field(default_factory=dict)


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:12] if text else ""


# ---------------------------------------------------------------------------
# JSON extraction
#
# Ungrammared calls (Stage A) come back as prose-wrapped JSON often enough that
# a tolerant extractor is worth more than a retry. Grammared calls (Stage B)
# will not need this.
# ---------------------------------------------------------------------------
_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def extract_json(text: str, expect: type | None = dict) -> Any:
    """Parse the first JSON value in `text`. Raises LLMError if there isn't one.

    `expect` guards against a genuinely nasty silent failure: when a
    grammar-constrained object is truncated mid-field, the outermost `[...]`
    span still parses — as the inner `objectives` array. The caller then holds a
    list where it wanted a quest and fails somewhere far away. Pass
    `expect=None` to accept any shape.
    """
    candidates = [text.strip()]
    fenced = _FENCE.search(text)
    if fenced:
        candidates.insert(0, fenced.group(1).strip())

    # Fall back to the outermost brace/bracket span.
    for opener, closer in (("{", "}"), ("[", "]")):
        start, end = text.find(opener), text.rfind(closer)
        if start != -1 and end > start:
            candidates.append(text[start:end + 1])

    for candidate in candidates:
        try:
            value = json.loads(candidate)
        except (json.JSONDecodeError, ValueError):
            continue
        if expect is None or isinstance(value, expect):
            return value
    raise LLMError(
        f"no parseable JSON {expect.__name__ if expect else 'value'} in model "
        f"output: {text[:400]!r}"
    )


class KoboldLLM:
    """Async client over Oracle's raw completions (`/v1/completions`)."""

    CAPS_TTL_S = 30.0
    CAPS_RETRY_S = 10.0

    def __init__(self, base_url: str = DEFAULT_URL, timeout: float = 300.0):
        self.base_url = base_url.rstrip("/")
        self._client: Optional[httpx.AsyncClient] = None
        self._caps: tuple[Optional[dict], float, bool] = (None, -1e9, False)

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=10.0))
        return self._client

    async def aclose(self) -> None:
        if self._client and not self._client.is_closed:
            await self._client.aclose()

    async def capabilities(self) -> Optional[dict]:
        """Oracle's `GET /oracle/v1/capabilities`: the last good answer, or None if never read."""
        value, at, ok = self._caps
        if time.monotonic() - at < (self.CAPS_TTL_S if ok else self.CAPS_RETRY_S):
            return value
        found = await self._probe()
        return found if found is not None else self._caps[0]

    async def _probe(self) -> Optional[dict]:
        """Ask Oracle now: this probe's own answer, or None if it failed (the cache keeps the
        last good one). Callers branch on this, never on the shared cache."""
        now = time.monotonic()
        try:
            resp = await self.client.get(f"{self.base_url}/oracle/v1/capabilities", timeout=5.0)
            resp.raise_for_status()
            found = resp.json()
            if not isinstance(found, dict):
                raise ValueError("capabilities is not an object")
        except Exception:
            self._caps = (self._caps[0], now, False)
            return None
        self._caps = (found, now, True)
        return found

    async def status(self) -> dict:
        """{online, version, model, engine, where, leaves_machine}, as services/kobold.py's."""
        caps = await self._probe()
        if caps is None:
            return {"online": False, "error": f"Oracle can't be reached at {self.base_url}"}
        try:
            version = str((await self.client.get(f"{self.base_url}/health", timeout=5.0)).json().get("version") or "")
        except Exception:
            version = ""
        return {"online": bool(caps.get("engine_up")), "version": version,
                "model": str(caps.get("model") or "unknown"), "engine": str(caps.get("engine") or ""),
                "where": str(caps.get("where") or ""), "leaves_machine": bool(caps.get("leaves_machine"))}

    async def complete(
        self,
        prompt: str,
        *,
        max_length: int = 512,
        temperature: float = 0.8,
        top_p: float = 0.92,
        top_k: int = 40,
        rep_pen: float = 1.05,
        max_context_length: int = 8192,
        seed: Optional[int] = None,
        grammar: Optional[str] = None,
        stop: Optional[list[str]] = None,
        stage: str = "",
        prompt_version: str = "",
        attempt: int = 0,
    ) -> Generation:
        """One completion, wrapped so the model answers instead of thinking.

        `grammar` is passed straight through as GBNF; `grammar.py` (step 4)
        builds it. `seed` makes the call reproducible — pass `arc.seed + beat`.
        `max_context_length` is accepted and not sent: Oracle trims to the engine's
        own window, and the engine's prompts are well under it.
        """
        features = ((await self.capabilities()) or {}).get("features")
        features = features if isinstance(features, dict) else None
        if features is not None and not features.get("raw_completions", True):
            raise LLMError("the text engine has no raw completions")
        if grammar and features is not None and not features.get("grammar"):
            raise LLMError("the text engine has no grammar support")
        wrapped = (
            f"<|im_start|>user\n{prompt}<|im_end|>\n"
            f"<|im_start|>assistant\n<think>\n\n</think>\n\n"
        )
        params: dict[str, Any] = {
            "max_tokens": max_length,
            "temperature": temperature,
            "top_p": top_p,
            "top_k": top_k,
            "rep_pen": rep_pen,
            "stop": ["<|im_end|>", *(stop or [])],
        }
        if seed is not None:
            params["seed"] = seed
        if grammar:
            params["grammar"] = grammar
        seeded = seed if (features is None or features.get("seed")) else None

        started = time.monotonic()
        try:
            resp = await self.client.post(
                f"{self.base_url}/v1/completions", json={"prompt": wrapped, **params}
            )
            resp.raise_for_status()
            body = resp.json()
        except httpx.HTTPError as e:
            raise LLMError(f"text request failed ({self.base_url}): {e}") from e
        latency = int((time.monotonic() - started) * 1000)

        try:
            choice = body["choices"][0]
            text = choice["text"]
        except (KeyError, IndexError, TypeError) as e:
            raise LLMError(f"unexpected completions response shape: {body!r}") from e

        # A grammar keeps output well-formed only if it is allowed to finish. Cut
        # it off at max_tokens and you get a valid prefix of a valid object,
        # which is not the same thing at all.
        truncated = choice.get("finish_reason") == "length"

        # Belt and braces: the prefill usually suppresses thinking, but a model
        # that opens a fresh block anyway must not leak it into stored output.
        text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()

        return Generation(
            text=text,
            prompt=prompt,
            params=params,
            latency_ms=latency,
            seed=seeded,
            grammar_hash=_hash(grammar or ""),
            prompt_version=prompt_version,
            stage=stage,
            attempt=attempt,
            truncated=truncated,
            raw=body,
        )

    async def complete_json(
        self, prompt: str, expect: type | None = dict, **kwargs
    ) -> tuple[Any, Generation]:
        """`complete`, then parse the output as JSON. Returns (value, generation)."""
        gen = await self.complete(prompt, **kwargs)
        if gen.truncated:
            raise LLMError(
                f"output truncated at max_tokens={gen.params['max_tokens']}; "
                f"raise the budget rather than parsing a partial object"
            )
        return extract_json(gen.text, expect=expect), gen
