import asyncio
import httpx
from muninn.text import strip_reasoning
import json
import re
import logging
import time
from typing import AsyncGenerator, Optional

log = logging.getLogger(__name__)

# A reply the token cap ended on a chat-format marker or part of one ("\n###"): the model was starting
# the next turn. Resumed, it wrote " Instruction:" and the player's reply, and no stop string
# fired, since the engine matches those only against what one round writes.
_NEXT_TURN = re.compile(r"\n[ \t]*#{1,3}[ \t]*(?:(?:Instruction|Input|Response)[ \t]*:?[ \t]*)?\s*$")


# ---------------------------------------------------------------------------
# Think-block stripper
# Qwen3 / reasoning models emit <think>...</think> before the real response.
# We strip these in a streaming-safe way so the UI never sees them.
# ---------------------------------------------------------------------------
_OPEN  = "<think>"
_CLOSE = "</think>"

def _strip_think(buf: str, in_think: bool) -> tuple[str, str, bool]:
    """
    Process one chunk of accumulated text.
    Returns (text_to_emit, remaining_buffer, updated_in_think).
    """
    output = ""
    while buf:
        if in_think:
            end = buf.find(_CLOSE)
            if end != -1:
                # Found closing tag — discard up to and including it, strip leading newlines
                buf = buf[end + len(_CLOSE):].lstrip("\n")
                in_think = False
            else:
                # Closing tag may be split across future tokens — keep a tail that
                # could still be a partial match; discard everything before it.
                for i in range(len(_CLOSE) - 1, 0, -1):
                    if buf.endswith(_CLOSE[:i]):
                        buf = buf[-i:]          # keep the partial candidate
                        return output, buf, in_think
                buf = ""                        # nothing to keep, still inside block
                return output, buf, in_think
        else:
            start = buf.find(_OPEN)
            if start != -1:
                output += buf[:start]           # emit text before the tag
                buf = buf[start + len(_OPEN):]
                in_think = True
            else:
                # Opening tag may be split across future tokens
                for i in range(len(_OPEN) - 1, 0, -1):
                    if buf.endswith(_OPEN[:i]):
                        output += buf[:-i]      # emit text before partial candidate
                        buf = buf[-i:]
                        return output, buf, in_think
                output += buf
                buf = ""
                return output, buf, in_think
    return output, buf, in_think


# The end of a sentence, with whatever closes it: a quote, the asterisk of an action, a bracket.
_SENTENCE_END = re.compile(r'[.!?\u2026]["\u201d\u2019*_)]*$')


class KoboldClient:
    def __init__(self, base_url: str = "http://localhost:5001"):
        self.base_url = base_url.rstrip("/")
        self._client: Optional[httpx.AsyncClient] = None

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=10.0))
        return self._client

    # Rounds chat_generate_stream may add to finish a cut-off sentence. Each re-sends
    # the reply so far and allows 80 more tokens, so the prompt must leave room for
    # max_tokens + 3 x 80 (muninn.context.reply_reserve(…, continue_rounds=…)).
    CONTINUE_ROUNDS = 3

    # What the text engine behind Oracle is and can do (GET /oracle/v1/capabilities,
    # ORACLE_API_PLAN.md D-1): the model, its context window, where it runs and its
    # optional features. Asked, not assumed: swapping the model or the engine changes it,
    # and a prompt budgeted against a stale window gets cut from the front. Cached briefly
    # because every turn asks; the last good answer is kept through a failed probe.
    CONTEXT_TTL_S = 30.0
    CONTEXT_RETRY_S = 10.0     # a failed probe is not retried sooner than this
    PROBE_S = 3.0

    async def capabilities(self) -> Optional[dict]:
        """Oracle's capabilities: the last good answer, or None if it was never read."""
        value, at, ok = getattr(self, "_caps_cache", (None, -1e9, False))
        if time.monotonic() - at < (self.CONTEXT_TTL_S if ok else self.CONTEXT_RETRY_S):
            return value
        found = await self._probe()
        return found if found is not None else getattr(self, "_caps_cache", (value,))[0]

    async def _probe(self) -> Optional[dict]:
        """Ask Oracle now: this probe's own answer, or None if it failed. The cache keeps
        the last good answer either way. Callers branch on what this returns, never on the
        shared cache, which an overlapping probe may have changed meanwhile."""
        now = time.monotonic()
        try:
            resp = await self.client.get(f"{self.base_url}/oracle/v1/capabilities",
                                         timeout=self.PROBE_S)
            resp.raise_for_status()
            found = resp.json()
            if not isinstance(found, dict):
                raise ValueError("capabilities is not an object")
        except Exception:
            self._caps_cache = (getattr(self, "_caps_cache", (None,))[0], now, False)
            return None
        self._caps_cache = (found, now, True)
        return found

    async def check_status(self) -> dict:
        """{online, version, model, engine, where, leaves_machine}; `online` is false when
        Oracle can't be reached (with `error`) or its engine isn't answering."""
        async def version() -> str:
            try:
                resp = await self.client.get(f"{self.base_url}/health", timeout=self.PROBE_S)
                return str(resp.json().get("version") or "")
            except Exception:
                return ""

        caps, ver = await asyncio.gather(self._probe(), version())
        if caps is None:
            return {"online": False, "error": f"Oracle can't be reached at {self.base_url}"}
        return {"online": bool(caps.get("engine_up")), "version": ver,
                "model": str(caps.get("model") or "Unknown"),
                "engine": str(caps.get("engine") or ""), "where": str(caps.get("where") or ""),
                "leaves_machine": bool(caps.get("leaves_machine"))}

    async def context_limit(self) -> Optional[int]:
        """Tokens the loaded model accepts, or the last known value, or None if never seen."""
        caps = await self.capabilities()
        try:
            fresh = int((caps or {}).get("context") or 0)
        except (TypeError, ValueError):
            fresh = 0
        if fresh > 0:
            self._last_context = fresh
        return getattr(self, "_last_context", None)

    # Optional samplers, sent only when the engine has them (ORACLE_API_PLAN.md D-3). Fields
    # every engine Oracle plans for (temperature, top_p, top_k, min_p, rep_pen, …) always go:
    # Oracle drops what an engine lacks and names it in X-Oracle-Dropped.
    OPTIONAL = {"dry": "dry_", "xtc": "xtc_"}

    async def _fit(self, params: dict) -> dict:
        """`params` without the optional samplers the engine lacks; as they are when
        Oracle's capabilities can't be read (the call then fails on its own)."""
        features = ((await self.capabilities()) or {}).get("features")
        if not isinstance(features, dict):
            return params
        cut = tuple(prefix for name, prefix in self.OPTIONAL.items() if not features.get(name))
        if not cut:
            return params
        return {k: v for k, v in params.items() if not k.startswith(cut)}

    def _note_dropped(self, resp) -> None:
        """Log, once per field name, a sampler Oracle dropped (its X-Oracle-Dropped header)."""
        seen = self.__dict__.setdefault("_dropped_seen", set())
        for name in ((getattr(resp, "headers", None) or {}).get("x-oracle-dropped") or "").split(","):
            name = name.strip()
            if name and name not in seen:
                seen.add(name)
                log.warning("the text engine dropped %s (X-Oracle-Dropped); later calls are not logged", name)

    async def generate_answer(self, prompt: str, params: dict) -> str:
        """Answer `prompt` as one user turn in the loaded model's own chat template
        (/v1/chat/completions, not a hand-written one). Params use the raw-generate names:
        `max_length` (sent as max_tokens) and `stop_sequence` (sent as stop); the rest pass
        through as KoboldCPP sampler fields, `genkey` included, so `abort` still works.

        This used to be a hand-written ChatML turn with a prefilled empty <think>, made for a
        Qwen model. Cydonia (Mistral template) read that as more story and carried on the
        transcript: Whimsy's campaign folds stored copied narration as the summary (Whimsy
        #94, fixed by its #95; WHIMSY_PARITY_PLAN.md S-2).

        Returns the answer only. A model that thinks anyway writes its reasoning and ends it
        with a `</think>`/`</thought>`, or ends the answer with another template's tag
        (`</assistant>`); `muninn.text.strip_reasoning` keeps only the answer."""
        return (await self.generate_answer_full(prompt, params))[0]

    async def generate_answer_full(self, prompt: str, params: dict) -> tuple[str, bool]:
        """generate_answer, plus whether the answer used its whole `max_length`. Read from
        `usage.completion_tokens`, not `finish_reason`: KoboldCPP reports "length" even for a
        reply a stop sequence ended after 3 of 40 tokens."""
        sampler = await self._fit(dict(params))
        cap = sampler.pop("max_length", None)
        stop = sampler.pop("stop_sequence", None)
        payload = {"messages": [{"role": "user", "content": prompt}], "stream": False, **sampler}
        if cap:
            payload["max_tokens"] = cap
        if stop:
            payload["stop"] = stop
        resp = await self.client.post(f"{self.base_url}/v1/chat/completions", json=payload)
        resp.raise_for_status()
        self._note_dropped(resp)
        data = resp.json()
        text = (data["choices"][0].get("message") or {}).get("content") or ""
        used = (data.get("usage") or {}).get("completion_tokens")
        truncated = bool(cap and isinstance(used, int) and used >= cap)
        return strip_reasoning(text), truncated

    async def chat_generate_stream(
        self, messages: list[dict], params: dict
    ) -> AsyncGenerator[str, None]:
        """Stream via Oracle's /v1/chat/completions.

        If the model hits the token limit mid-sentence (finish_reason == "length"),
        transparently continues generating until a natural sentence boundary is
        reached, up to 3 extra rounds that resume the same reply (assistant prefill).
        The caller sees one seamless stream.
        """
        buf = ""
        in_think = False
        full_text = ""
        current_messages = list(messages)
        params = await self._fit(params)

        for _round in range(1 + self.CONTINUE_ROUNDS):  # initial + continuations
            finish_reason = None
            round_text = ""
            payload = {"messages": current_messages, "stream": True, **params}

            try:
                async with self.client.stream(
                    "POST",
                    f"{self.base_url}/v1/chat/completions",
                    json=payload,
                ) as resp:
                    resp.raise_for_status()
                    self._note_dropped(resp)
                    async for line in resp.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        raw = line[5:].strip()
                        if raw == "[DONE]":
                            break
                        if not raw:
                            continue
                        try:
                            parsed = json.loads(raw)
                            choices = parsed.get("choices", [])
                            if not choices:
                                continue
                            delta = choices[0].get("delta", {})
                            token = delta.get("content", "")
                            if token:
                                round_text += token
                                buf += token
                                out, buf, in_think = _strip_think(buf, in_think)
                                if out:
                                    yield out
                            fr = choices[0].get("finish_reason")
                            if fr and fr not in (None, "null", ""):
                                finish_reason = fr
                                break
                        except json.JSONDecodeError:
                            pass
            except Exception:
                # Fallback: non-streaming
                try:
                    ns_payload = {**payload, "stream": False}
                    resp = await self.client.post(
                        f"{self.base_url}/v1/chat/completions",
                        json=ns_payload,
                    )
                    resp.raise_for_status()
                    text = resp.json()["choices"][0]["message"]["content"]
                    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
                    round_text = text
                    buf += text
                    out, buf, in_think = _strip_think(buf, in_think)
                    if out:
                        yield out
                    finish_reason = "stop"
                except Exception as e:
                    raise RuntimeError(f"Chat generation failed: {e}") from e

            full_text += round_text

            # Natural stop — flush buffer and we're done
            if finish_reason != "length":
                if buf and not in_think:
                    yield buf
                    buf = ""
                break

            # Hit token limit — check if we ended on a sentence boundary
            stripped = full_text.strip()
            # or that this round added nothing. KoboldCPP says "length" for a stop sequence too, so a
            # finished reply gets here; one ending '*…the way out.*' was sent back three times.
            if (_SENTENCE_END.search(stripped) or _NEXT_TURN.search(full_text)
                    or (_round and not round_text.strip())):
                if buf and not in_think:
                    yield buf
                    buf = ""
                break

            # Mid-sentence: resume the SAME reply. KoboldCPP treats a trailing
            # assistant message as a prefill and picks up mid-sentence. This replaced
            # a fake user turn saying "Continue.", which the model answered as a new
            # turn — recapping the scene — and the recap was glued onto the reply.
            # Extra rounds only need to finish a sentence, so they get a small cap.
            visible = re.sub(r"<think>.*?(</think>|$)", "", full_text, flags=re.DOTALL).lstrip()
            if not visible:
                # The round went entirely on <think>: start over with an empty think
                # block prefilled, which skips the reasoning, at the full budget.
                buf, in_think = "", False
                current_messages = list(messages) + [
                    {"role": "assistant", "content": "<think>\n\n</think>\n\n"}]
                continue
            current_messages = list(messages) + [{"role": "assistant", "content": visible}]
            params = {**params, "max_tokens": min(int(params.get("max_tokens") or 80), 80)}

        else:
            # Exhausted all continuation rounds — flush whatever we have
            if buf and not in_think:
                yield buf

    async def abort(self, genkey: str) -> None:
        """Stop the generation started with this `genkey` (Oracle's /oracle/v1/abort).
        The cancelled call returns at once with partial text, so the caller must
        discard it. Never raises."""
        try:
            await self.client.post(f"{self.base_url}/oracle/v1/abort", json={"genkey": genkey},
                                   timeout=5.0)
        except Exception:
            pass

    async def close(self):
        if self._client and not self._client.is_closed:
            await self._client.aclose()
