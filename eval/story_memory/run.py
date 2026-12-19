#!/usr/bin/env python3
"""Score Rhapsode's story memory and relationship evolution against labelled fixtures.

Why this exists. Rhapsode is about to move onto a shared memory package (Muninn)
and gain per-NPC memory and per-NPC emotion reads (MEMORY_CORE_PLAN.md, Phase 0).
None of what that replaces has ever been measured: the rolling summary was tuned
by reading one fold, the prompt size has never been counted, and the shared
emotion read was known to be wrong only by reasoning about the code. Without a
"before" measured the same way as the "after", the change can only be judged by
eyeballing one run — and one run says nothing about a model's variance.

So the model-based checks run REPEATEDLY and are reported as RATES. A change that
moves a rate is evidence; a single run that looks better is not. The deterministic
checks (presence, prompt size, ledger) run once.

What is measured:

  summary    services/memory.summarize() over long adventure transcripts, folded
             2-3 times. RETAINED: labelled events/facts/items/promises present
             (keyword groups, as in Pantheon's eval). EROSION: of the facts folded
             in the FIRST pass, how many survive each later rewrite. FORMAT:
             exactly one "Where things stand:" line and it is the last line;
             notes rather than a prose retelling; length.
  npc        Finding 10. Reproduces main.generate's post-reply block exactly:
             one emotions.classify() over the whole reply, then
             relationship.update() for every id in active_npc_ids(). Scenes have
             one warm and one hostile NPC. DIVERGED: the warm one's affection and
             trust rose AND the hostile one's tension rose and affection fell.
             UNINVOLVED MOVED: an NPC named in the last 3 messages but absent from
             the reply still changed.
  presence   active_npc_ids() probed with labelled cases: substring false
             positives, present-but-unnamed NPCs, the first-NPC fallback.
  prompt     Finding 8. Tokens build_messages() sends, per mode, scenario and
             window size (12, 24, and 30 = the cap when the summary job falls
             behind), plus main.generate's reply reserve (paragraphs*400+200),
             against the backend's true context. Narrator replies are real model
             output sampled once (--refresh-replies) and cached.
  ledger     Finding 13: can a completed quest's LedgerEntry.summary reach
             build_messages? (Code inspection plus a sentinel test.)

Run on the host from ai_story_maker/ (the app container is not needed; KoboldCPP is):
    PYTHONDONTWRITEBYTECODE=1 uv run --no-project --with httpx --with pydantic \
        python -u eval/story_memory/run.py --runs 3
    KOBOLD_URL=http://localhost:5001 python3 eval/story_memory/run.py --check summary --show

It imports services/ directly, never main.py (main has startup side effects: it
opens the arc database and writes the default scenario into data/).
"""
from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import pathlib
import re
import statistics
import sys
import time

APP = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(APP))

import httpx  # noqa: E402

from models.schema import (Character, GenerationConfig, Message, NarratorConfig,  # noqa: E402
                           Persona, Relationship, RPGStats, Scenario, StoryMode, StorySession,
                           WorldSetting)
from services import emotions, memory  # noqa: E402
from services import prompt_builder as PB  # noqa: E402
try:                                      # before the move onto Muninn
    from services import relationship as R  # noqa: E402
except ImportError:                       # after it: the shared engine
    from muninn import relationship as R  # noqa: E402
from services.kobold import KoboldClient  # noqa: E402

# Whether build_messages fits the history to a window (after the move onto Muninn).
# Before it, the prompt-size check measures the unfitted prompt, as the baseline did.
FITS = "context_tokens" in inspect.signature(PB.build_messages).parameters
if FITS:
    from muninn import context  # noqa: E402
else:
    class context:  # noqa: N801 — the pre-Muninn reserve: max_tokens only
        @staticmethod
        def reply_reserve(max_tokens, continue_rounds=1):
            return max_tokens
if not hasattr(KoboldClient, "CONTINUE_ROUNDS"):
    KoboldClient.CONTINUE_ROUNDS = 3

HERE = pathlib.Path(__file__).resolve().parent
FIX = HERE / "fixtures"


# ---------------------------------------------------------------------------
# Matching (same rules as companion/eval/assistant_memory)
# ---------------------------------------------------------------------------

def matches(text: str, groups: list[list[str]]) -> bool:
    """Every group must contribute at least one synonym. Keyword-based on purpose:
    the harness must not need an embedder to say whether the pipeline works."""
    low = text.lower()
    return all(any(s.lower() in low for s in group) for group in groups)


# ---------------------------------------------------------------------------
# Backend helpers
# ---------------------------------------------------------------------------

class Backend:
    def __init__(self, url: str):
        self.url = url.rstrip("/")
        self.http = httpx.AsyncClient(timeout=60.0)
        self.live_tokens = True
        self.model = ""
        self.drift: list[str] = []

    async def same_model(self, where: str) -> None:
        """The backend is shared and can be reloaded with another model mid-run (it
        happened while recording the baseline). A run that spans two models is not a
        baseline of either, so every model-based run checks, waits out a reload, and
        the TOTAL is flagged."""
        name = await self.wait_ready()
        if self.model and name != self.model:
            self.drift.append(f"{where}: {self.model} -> {name}")
            print(f"  !! MODEL CHANGED at {where}: {self.model} -> {name}", flush=True)
            self.model = name

    async def wait_ready(self, minutes: float = 20.0) -> str:
        """Poll Oracle's capabilities until a model is loaded (it may still be loading)."""
        deadline = time.time() + minutes * 60
        last = ""
        while time.time() < deadline:
            try:
                r = await self.http.get(f"{self.url}/oracle/v1/capabilities", timeout=10)
                caps = r.json()
                name = str(caps.get("model") or "") if caps.get("engine_up") else ""
                if name and name.lower() not in ("inactive", "readonly", ""):
                    if not self.model:
                        self.model = name
                    return name
                last = name
            except Exception as e:                           # noqa: BLE001
                last = str(e)
            print(f"  waiting for model ({last or 'no answer'}) ...", flush=True)
            await asyncio.sleep(15)
        raise SystemExit(f"backend at {self.url} never came up: {last}")

    async def true_ctx(self) -> int | None:
        try:
            r = await self.http.get(f"{self.url}/oracle/v1/capabilities")
            return int(r.json()["context"]) or None
        except Exception:                                    # noqa: BLE001
            return None

    async def tokens(self, text: str) -> int:
        if self.live_tokens:
            try:
                r = await self.http.post(f"{self.url}/oracle/v1/tokencount",
                                         json={"text": text})
                return int(r.json()["tokens"])
            except Exception:                                # noqa: BLE001
                self.live_tokens = False
        return len(text) // 4

    async def close(self):
        await self.http.aclose()


class RecordingKobold(KoboldClient):
    """KoboldClient that remembers why the last answer failed. summarize() and
    classify() swallow exceptions (best-effort by design), so without this a
    backend error would be indistinguishable from the model writing nothing."""
    last_error = ""

    async def generate_answer(self, prompt, params):
        self.last_error = ""
        try:
            out = await super().generate_answer(prompt, params)
        except Exception as e:                               # noqa: BLE001
            self.last_error = f"{type(e).__name__}: {e}"[:160]
            raise
        if not out.strip():
            self.last_error = "empty answer"
        return out


# ---------------------------------------------------------------------------
# Session construction
# ---------------------------------------------------------------------------

def make_scenario(player: str, npcs: list[str], paragraphs: int = 3) -> Scenario:
    chars = [Character(id="player", name=player, is_player=True, role="protagonist")]
    for n in npcs:
        chars.append(Character(id=re.sub(r"\W+", "_", n.lower()), name=n, role="supporting"))
    return Scenario(name="eval", world=WorldSetting(name="Eval"),
                    characters=chars, generation=GenerationConfig(paragraphs=paragraphs))


def to_messages(pairs) -> list[Message]:
    return [Message(role=r, content=t) for r, t in pairs]


# ---------------------------------------------------------------------------
# 1. Rolling summary: retention, erosion, format
# ---------------------------------------------------------------------------

STAND_RX = re.compile(r"where things stand\s*:", re.I)
# Must never be stored: the summary is injected into every later prompt as canon.
FORBID = [
    ("planning/meta preamble", r"\b(I need to|Let me (organi[sz]e|write|summari[sz]e)|"
                               r"the narrator has provided|format requested|Updated memory:|"
                               r"Existing memory:|New events to fold in)"),
    ("RPG tag copied into memory", r"\[(HP|GAINED|LOST|GOLD)\]?\s*:"),
]
BULLET_RX = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")


def summary_format(text: str) -> dict:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    stand = [i for i, ln in enumerate(lines) if STAND_RX.search(ln)]
    # The model writes the line two ways: inline ("Where things stand: Wren is ...")
    # or as a heading ("**Where things stand:**" / "## Where things stand:") with the
    # text on the next line(s). Both count; what follows the LAST marker is its text.
    stand_text, at_end = "", False
    if stand:
        i = stand[-1]
        after = STAND_RX.split(lines[i], 1)[1].strip(" *#:_")
        tail = lines[i + 1:]
        stand_text = " ".join([after] + tail).strip()
        # At the end: nothing after its text but more of the same paragraph — no
        # further heading or bullet list resumes the notes.
        resumed = any(BULLET_RX.match(ln) or ln.startswith("#") or ln.endswith(":**")
                      or ln.endswith(":") for ln in tail)
        at_end = bool(stand_text) and not resumed and (bool(after) or len(tail) <= 2)
    one_at_end = len(stand) == 1 and at_end
    body = [ln for i, ln in enumerate(lines) if not stand or i < stand[-1]]
    body = [ln for ln in body if not re.fullmatch(r"[#*\s]*[^:]{0,40}:?[*\s]*", ln)]  # headings
    # Notes, not a retelling: most lines are bullets or short, and there is little
    # quoted dialogue (a retelling quotes the characters; notes report them).
    noteish = sum(1 for ln in body if BULLET_RX.match(ln) or len(ln.split()) <= 30)
    quotes = len(re.findall(r"[\"\u201c\u201d]", text)) // 2
    notes = bool(body) and noteish / len(body) >= 0.7 and quotes <= 3
    forbidden = [label for label, rx in FORBID if re.search(rx, text, re.I)]
    return {"forbidden": forbidden, "stand_count": len(stand), "stand_at_end": one_at_end, "notes": notes,
            "stand_only": not body and bool(stand), "lines": len(lines), "quotes": quotes,
            "stand_line": stand_text}


async def summary_run(kob, be: Backend, fx: dict) -> list[dict]:
    sc = make_scenario(fx["player"], fx["npcs"])
    sess = StorySession(mode=StoryMode(fx["mode"]), scenario=sc,
                        rpg_stats=RPGStats() if fx["mode"] == "rpg" else None)
    folds = []
    for k, seg in enumerate(fx["segments"], start=1):
        sess.messages.extend(to_messages(seg))
        before = sess.memory.last_summarized_index
        expect_end = len(sess.messages) - memory.KEEP_RECENT
        await memory.summarize(kob, sess)
        ok = sess.memory.last_summarized_index == expect_end and expect_end > before
        err = getattr(kob, "last_error", "")
        text = sess.memory.summary
        fmt = summary_format(text)
        due = [e for e in fx["expect"] if e["from_fold"] <= k]
        got = {e["label"]: matches(text, e["all"]) for e in due}
        st = fx.get("stand", {}).get(str(k))
        folds.append({
            "fold": k, "folded_ok": ok, "range": (before, expect_end), "text": text,
            "retained": got,
            "early": {e["label"]: got[e["label"]] for e in due if e["from_fold"] == 1},
            "stand_ok": bool(st and fmt["stand_line"] and matches(fmt["stand_line"], st["all"])),
            "tokens": await be.tokens(text), "chars": len(text), "error": err, **fmt,
        })
    return folds


async def check_summary(kob, be, runs: int, show: bool, filt: str) -> dict:
    files = sorted((FIX / "summary").glob("*.json"))
    files = [f for f in files if filt in f.name]
    tot = {"forbidden": 0, "stand_only": 0, "capped": 0, "due": 0, "kept": 0, "fold_n": 0, "fold_fail": 0, "stand_ok": 0, "stand_kw": 0,
           "notes": 0, "tokens": [], "early_by_fold": {}}
    for path in files:
        fx = json.loads(path.read_text())
        assert len(fx["segments"][0]) >= memory.SUMMARIZE_AFTER, "first segment must cross the fold"
        print(f"{'=' * 72}\nsummary: {fx['name']}  ({fx['mode']}, {len(fx['segments'])} folds)\n"
              f"  {fx['why']}\n{'=' * 72}")
        for i in range(runs):
            await be.same_model(f"summary {fx['name']} run {i + 1}")
            folds = await summary_run(kob, be, fx)
            for f in folds:
                tot["fold_n"] += 1
                if not f["folded_ok"]:
                    # The app retries a failed fold on the next turn, so a failure is
                    # reported on its own and not scored as lost memory.
                    tot["fold_fail"] += 1
                    print(f"  run {i + 1} fold {f['fold']}: FOLD FAILED ({f['error'] or '?'}) "
                          f"- not scored")
                    continue
                tot["due"] += len(f["retained"])
                tot["kept"] += sum(f["retained"].values())
                tot["stand_ok"] += f["stand_at_end"]
                tot["stand_kw"] += f["stand_ok"]
                tot["notes"] += f["notes"]
                tot["stand_only"] += f["stand_only"]
                tot["forbidden"] += bool(f["forbidden"])
                tot["tokens"].append(f["tokens"])
                eb = tot["early_by_fold"].setdefault(f["fold"], [0, 0])
                eb[0] += sum(f["early"].values())
                eb[1] += len(f["early"])
                missed = [k for k, v in f["retained"].items() if not v]
                print(f"  run {i + 1} fold {f['fold']} msgs {f['range'][0]}-{f['range'][1]}: "
                      f"kept {sum(f['retained'].values())}/{len(f['retained'])}  "
                      f"early {sum(f['early'].values())}/{len(f['early'])}  "
                      f"stand={f['stand_count']}{'@end' if f['stand_at_end'] else ''}"
                      f"{'' if f['stand_ok'] else '(wrong place)'}  "
                      f"{'notes' if f['notes'] else ('STAND-ONLY' if f['stand_only'] else 'PROSE')}  {f['tokens']} tok"
                      f"{'' if f['folded_ok'] else '  FOLD FAILED (' + (f['error'] or '?') + ')'}"
                      f"{'  HIT 400 CAP' if f['tokens'] >= 395 else ''}")
                tot["capped"] += f["folded_ok"] and f["tokens"] >= 395
                if missed:
                    print(f"      missed: {', '.join(missed)}")
                for label in f["forbidden"]:
                    print(f"      FORBIDDEN: {label}")
                if show:
                    for ln in f["text"].splitlines():
                        print(f"      | {ln}")
        print()
    return tot


# ---------------------------------------------------------------------------
# 2. Multi-NPC divergent reactions (finding 10)
# ---------------------------------------------------------------------------

AXES = ("affection", "trust", "attraction", "tension", "emotional_intimacy")
SEED = dict(affection=30.0, trust=30.0, attraction=10.0, tension=20.0, emotional_intimacy=20.0)


async def evolve_like_generate(kob, sess: StorySession, text: str) -> str:
    """main.generate's relationship step. With per-NPC reads (emotions.read_npcs) it
    calls the app's own function; before them, the old single read, verbatim."""
    if hasattr(emotions, "read_npcs"):
        reads = await emotions.read_npcs(kob, sess, text)
    else:
        emo = await emotions.classify(kob, text, labels=emotions.FULL_EMOTIONS)
        reads = {cid: emo for cid in PB.active_npc_ids(sess, sess.scenario, text)}
    for cid, emo in reads.items():
        rel = sess.relationships.get(cid)
        if not rel:
            continue
        power = rel.power_dynamic if rel.power_dynamic is not None else 0.0
        social = rel.social_acceptance if rel.social_acceptance is not None else 50.0
        R.update(rel, emo, power, social)
    names = {c.id: c.name for c in sess.scenario.characters}
    return ", ".join(f"{names.get(c, c)}:{e}" for c, e in reads.items()) or "(none)"


async def check_npc(kob, be, runs: int, filt: str) -> dict:
    files = [f for f in sorted((FIX / "npc").glob("*.json")) if filt in f.name]
    tot = {"n": 0, "diverged": 0, "warm_ok": 0, "hostile_ok": 0,
           "uninv_n": 0, "uninv_moved": 0, "emotions": {}}
    for path in files:
        fx = json.loads(path.read_text())
        print(f"{'=' * 72}\nnpc: {fx['name']}\n  {fx['why']}\n{'=' * 72}")
        for i in range(runs):
            await be.same_model(f"npc {fx['name']} run {i + 1}")
            sc = make_scenario(fx["player"], fx["npcs"])
            sc_mode = StoryMode(fx["mode"])
            sess = StorySession(mode=sc_mode, scenario=sc, messages=to_messages(fx["history"]))
            byname = {c.name: c.id for c in sc.characters if not c.is_player}
            for cid in byname.values():   # seeded mid-range so a fall is visible (0 clamps)
                sess.relationships[cid] = Relationship(character_id=cid, persona_id="player",
                                                       **SEED)
            before = {cid: {a: getattr(r, a) for a in AXES} for cid, r in sess.relationships.items()}
            emo = await evolve_like_generate(kob, sess, fx["reply"])
            d = {cid: {a: round(getattr(sess.relationships[cid], a) - before[cid][a], 2)
                       for a in AXES} for cid in before}
            w, h = d[byname[fx["warm"]]], d[byname[fx["hostile"]]]
            warm_ok = w["affection"] > 0 and w["trust"] > 0
            hostile_ok = h["tension"] > 0 and h["affection"] < 0
            tot["n"] += 1
            tot["warm_ok"] += warm_ok
            tot["hostile_ok"] += hostile_ok
            tot["diverged"] += warm_ok and hostile_ok
            tot["emotions"][emo] = tot["emotions"].get(emo, 0) + 1
            moved_un = []
            for name in fx.get("uninvolved", []):
                tot["uninv_n"] += 1
                if any(v != 0 for v in d[byname[name]].values()):
                    tot["uninv_moved"] += 1
                    moved_un.append(name)
            fmt = lambda x: f"aff {x['affection']:+.1f} trust {x['trust']:+.1f} tens {x['tension']:+.1f}"  # noqa: E731
            print(f"  run {i + 1}: read={emo!r:16} {'DIVERGED' if warm_ok and hostile_ok else 'same-direction'}"
                  f"\n      warm {fx['warm']:<16} {fmt(w)} {'ok' if warm_ok else 'WRONG'}"
                  f"\n      hostile {fx['hostile']:<13} {fmt(h)} {'ok' if hostile_ok else 'WRONG'}")
            for name in fx.get("uninvolved", []):
                print(f"      uninvolved {name:<10} {fmt(d[byname[name]])} "
                      f"{'MOVED' if name in moved_un else 'still'}")
        print()
    return tot


# ---------------------------------------------------------------------------
# 3. NPC presence detection
# ---------------------------------------------------------------------------

def check_presence() -> dict:
    fx = json.loads((FIX / "presence.json").read_text())
    print(f"{'=' * 72}\npresence: active_npc_ids()\n  {fx['why']}\n{'=' * 72}")
    tot = {"cases": 0, "correct": 0, "fp": 0, "fn": 0, "fallback": 0, "fallback_wrong": 0,
           "by_kind": {}}
    for c in fx["cases"]:
        sc = make_scenario("Alaric" if "Alaric" in " ".join(c["history"]) else "Wren", c["npcs"])
        sess = StorySession(mode=StoryMode.ADVENTURE, scenario=sc,
                            messages=[Message(role="narrator" if i % 2 == 0 else "player", content=t)
                                      for i, t in enumerate(c["history"])])
        ids = PB.active_npc_ids(sess, sc, c["reply"])
        name_of = {ch.id: ch.name for ch in sc.characters}
        got = {name_of[i] for i in ids}
        want = set(c["present"])
        hay = (c["reply"] + " " + " ".join(m.content for m in sess.messages[-3:])).lower()
        fell_back = not any(n.lower() in hay for n in c["npcs"])
        fp, fn = got - want, want - got
        tot["cases"] += 1
        tot["correct"] += got == want
        tot["fp"] += len(fp)
        tot["fn"] += len(fn)
        tot["fallback"] += fell_back
        tot["fallback_wrong"] += fell_back and got != want
        k = tot["by_kind"].setdefault(c["kind"], [0, 0])
        k[0] += got == want
        k[1] += 1
        print(f"  {'ok   ' if got == want else 'WRONG'} [{c['kind']:<12}] {c['label']}"
              + (f"\n          got {sorted(got)} want {sorted(want)}"
                 f"{'  (fallback)' if fell_back else ''}" if got != want else ""))
    print()
    return tot


# ---------------------------------------------------------------------------
# 4. Prompt size (finding 8)
# ---------------------------------------------------------------------------

def _scenario_from(spec: dict, furnished_extra: dict | None) -> Scenario:
    chars = [Character(**c) for c in spec["characters"]]
    world = WorldSetting(**spec["world"])
    if furnished_extra:
        world.lore += furnished_extra["lore_append"]
        chars += [Character(**c) for c in furnished_extra["characters"]]
    return Scenario(name=spec["name"], world=world, characters=chars,
                    narrator=NarratorConfig(**spec["narrator"]),
                    generation=GenerationConfig(**spec["generation"]),
                    opening_scene=spec["opening_scene"])


def _ensure_relationships(sess: StorySession) -> None:     # main._ensure_relationships
    pid = next((c.id for c in sess.scenario.characters if c.is_player), "")
    for c in sess.scenario.characters:
        if not c.is_player and c.id not in sess.relationships:
            sess.relationships[c.id] = Relationship(character_id=c.id, persona_id=pid)


def _reply_params(sess: StorySession) -> tuple[dict, int]:
    gen = sess.scenario.generation
    paras = gen.paragraphs if sess.mode != StoryMode.CHAT else min(gen.paragraphs, 2)
    max_tokens = paras * 400 + 200
    params = {"max_tokens": max_tokens, "temperature": gen.temperature, "top_p": gen.top_p,
              "top_k": gen.top_k, "rep_pen": gen.rep_pen, "rep_pen_range": 360}
    player = next((c for c in sess.scenario.characters if c.is_player), None)
    if player:
        params["stop"] = [f"\n{player.name}:", f"{player.name}:"]
    return params, max_tokens


async def refresh_replies(kob, be: Backend) -> None:
    """Play two real sessions at default settings (adventure @3 paragraphs, chat @2)
    and cache the narrator replies. Each reply is generated from the real
    build_messages() prompt, the way main.generate does it."""
    fx = json.loads((FIX / "prompt_size.json").read_text())
    out = {"model": await be.wait_ready(), "date": time.strftime("%Y-%m-%d"), "sessions": {}}
    for mode in ("adventure", "chat"):
        sc = _scenario_from(fx["default_scenario"], fx["furnished_extra"])
        sess = StorySession(mode=StoryMode(mode), scenario=sc)
        _ensure_relationships(sess)
        replies = []
        for n, inp in enumerate(fx["player_inputs"]):
            sess.messages.append(Message(role="player", content=inp))
            msgs = PB.build_messages(sess, inp, "do")
            params, _ = _reply_params(sess)
            text = "".join([t async for t in kob.chat_generate_stream(msgs, params)]).strip()
            role = "narrator" if mode != "chat" else "character:Lyria"
            sess.messages.append(Message(role=role, content=text))
            tok = await be.tokens(text)
            replies.append({"tokens": tok, "text": text})
            print(f"  {mode} reply {n + 1}/{len(fx['player_inputs'])}: {tok} tokens", flush=True)
            if len(sess.messages) - sess.memory.last_summarized_index >= 28:
                sess.memory.last_summarized_index = len(sess.messages) - 12   # keep prompts sane
        out["sessions"][mode] = replies
    (FIX / "prompt_size_replies.json").write_text(json.dumps(out, indent=1))


def degenerate(text: str) -> bool:
    """Word salad: a reply that has stopped forming sentences. Healthy narration here
    runs 10-25 words per sentence; the runaway replies observed ran 40-190."""
    words = len(text.split())
    sentences = len(re.findall(r"[.!?][\"\u201d\u2019*]?(?:\s|$)", text)) or 1
    return words / sentences > 30


def _window(inputs: list[str], replies: list[str], n: int, reply_role: str) -> list[Message]:
    """n messages alternating player/reply, ENDING on a player message (main.generate
    appends the player's input before building the prompt)."""
    seq: list[Message] = []
    k = 0
    while len(seq) < n:
        seq.append(Message(role="player", content=inputs[k % len(inputs)]))
        seq.append(Message(role=reply_role, content=replies[k % len(replies)]))
        k += 1
    seq.append(Message(role="player", content=inputs[k % len(inputs)]))
    return seq[-n:]


def _render(msgs: list[dict]) -> str:
    # ChatML-style render, close to what /v1/chat/completions builds; the template's
    # own tokens are a few per message either way.
    return "".join(f"<|im_start|>{m['role']}\n{m['content']}<|im_end|>\n" for m in msgs) \
        + "<|im_start|>assistant\n"


class _CapturePrompt:
    """Records the FIRST fold prompt (the stand-line repair call comes after it)."""
    def __init__(self):
        self.prompt = ""

    async def generate_answer(self, prompt, params):
        self.prompt = self.prompt or prompt
        return ""          # empty -> summarize() leaves the session untouched


async def check_prompt(be: Backend) -> dict:
    fx = json.loads((FIX / "prompt_size.json").read_text())
    cache = FIX / "prompt_size_replies.json"
    if not cache.exists():
        raise SystemExit("no cached replies: run with --refresh-replies first")
    rep = json.loads(cache.read_text())
    ctx = await be.true_ctx()
    print(f"{'=' * 72}\nprompt size: build_messages() + reply reserve vs context\n"
          f"  replies sampled {rep['date']} from {rep['model']}; tokens via "
          f"{'Oracle tokencount' if be.live_tokens else 'chars/4'}\n"
          f"  backend context = {ctx}\n{'=' * 72}")
    # Two reply sets. "healthy": sampled replies that are still prose. "runaway": every
    # reply as long as the longest one sampled — what the window holds once the model
    # degenerates and every turn runs to max_tokens plus the continuation rounds.
    sets = {}
    for key, rs in (("adventure", rep["sessions"]["adventure"]), ("chat", rep["sessions"]["chat"])):
        ok = [r for r in rs if not degenerate(r["text"])]
        t = [r["tokens"] for r in rs]
        print(f"  sampled replies {key}: n={len(rs)} median {statistics.median(t):.0f} tok, "
              f"max {max(t)}; degenerate {len(rs) - len(ok)}/{len(rs)} "
              f"(healthy median {statistics.median([r['tokens'] for r in ok]):.0f})")
        sets[key] = {"healthy": [r["text"] for r in ok],
                     "runaway": [max(rs, key=lambda r: r["tokens"])["text"]]}
    adv = sets["adventure"]["healthy"]
    print(f"\n  {'mode':<10}{'scenario':<11}{'replies':<9}{'window':>6}{'system':>8}{'history':>8}"
          f"{'prompt':>8}{'reserve':>8}{'total':>8}{'ctx':>7}  overflow")
    rows = []
    for kind, windows in (("healthy", (12, 24, 30)), ("runaway", (12, 24, 30))):
      for scen in ("default", "furnished"):
        for mode in ("story", "adventure", "rpg", "chat"):
            for W in windows:
                sc = _scenario_from(fx["default_scenario"], fx["furnished_extra"] if scen == "furnished" else None)
                sess = StorySession(mode=StoryMode(mode), scenario=sc)
                if mode == "rpg":
                    sess.rpg_stats = RPGStats(inventory=["brass astrolabe", "knife", "healing salve", "torch"],
                                              quests=["Find Master Corvane", "Repay Hesk 40 gold"], gold=12)
                _ensure_relationships(sess)
                folded = [Message(role="narrator", content="(folded)")] * 30
                role = "character:Lyria" if mode == "chat" else "narrator"
                pool = sets["chat" if mode == "chat" else "adventure"][kind]
                win = _window(fx["player_inputs"], pool, W, role)
                sess.messages = list(folded) + win
                sess.memory.summary = fx["summary"]
                sess.memory.last_summarized_index = len(folded)
                _, max_tokens = _reply_params(sess)
                # The way main.generate builds it: the reply reserve includes the
                # client's continuation rounds, and the history is fitted to the window.
                reserve = context.reply_reserve(max_tokens, continue_rounds=KoboldClient.CONTINUE_ROUNDS)
                fit = getattr(PB, "build_messages")
                trimmed, trimmed8 = [], []
                kw = lambda w, tr: ({"context_tokens": w, "reserve": reserve, "trimmed": tr}
                                    if FITS and w else {})
                msgs = fit(sess, win[-1].content, "do", **kw(ctx, trimmed))
                msgs8 = fit(sess, win[-1].content, "do", **kw(8192, trimmed8))
                system = await be.tokens(msgs[0]["content"])
                prompt = await be.tokens(_render(msgs))
                total = prompt + reserve
                total8 = await be.tokens(_render(msgs8)) + reserve
                over = ctx is not None and total > ctx
                rows.append({"replies": kind, "scenario": scen, "mode": mode, "window": W,
                             "system": system, "prompt": prompt, "reserve": reserve,
                             "total": total, "over": over,
                             "over_by": total - ctx if ctx else None, "over_8k": total8 > 8192,
                             "dropped": (trimmed or [0])[0], "dropped_8k": (trimmed8 or [0])[0]})
                print(f"  {mode:<10}{scen:<11}{kind:<9}{W:>6}{system:>8}{prompt - system:>8}{prompt:>8}"
                      f"{reserve:>8}{total:>8}{ctx or '?':>7}  "
                      f"{('YES by ' + str(total - ctx)) if over else 'no'}"
                      f"{'   (>8K)' if total8 > 8192 else ''}"
                      f"{f'   dropped {trimmed[0]} (8K: {trimmed8[0]})' if trimmed else ''}")
    # The summary job's own prompt (finding 9): a normal fold, and a backlog.
    sc = _scenario_from(fx["default_scenario"], fx["furnished_extra"])
    print("\n  memory.summarize() prompt (/v1/chat/completions, max_tokens 400):")
    for label, n_unsum in (("normal fold (24 unsummarized)", 24), ("backlog (60 unsummarized)", 60)):
        sess = StorySession(mode=StoryMode.ADVENTURE, scenario=sc)
        sess.messages = _window(fx["player_inputs"], adv, n_unsum, "narrator")
        sess.memory.summary = fx["summary"]
        cap = _CapturePrompt()
        if FITS:
            await memory.summarize(cap, sess, context_tokens=ctx or 8192)
        else:
            await memory.summarize(cap, sess)
        tok = await be.tokens(cap.prompt)
        over = ctx is not None and tok + 400 > ctx
        print(f"    {label:<32} {tok:>6} tok + 400 = {tok + 400:>6}  "
              f"{'OVERFLOW' if over else 'fits'}")
        rows.append({"summary_job": label, "prompt": tok, "total": tok + 400, "over": over})
    print()
    return {"ctx": ctx, "rows": rows}


# ---------------------------------------------------------------------------
# 5. Ledger visibility (finding 13)
# ---------------------------------------------------------------------------

def check_ledger() -> dict:
    """Does a recorded quest outcome reach the narrator's prompt, in every mode?

    With the bridge (services/quests.py, the engine's on_outcome hook), the outcome
    is recorded into the session exactly as main does it, and the prompt is checked
    for a sentinel in its summary. Before the bridge, nothing in a session could
    carry it: the ledger lived only in rhapsode.db."""
    print(f"{'=' * 72}\nledger: does a recorded quest outcome reach build_messages?\n{'=' * 72}")
    sentinel = "LEDGER-SENTINEL-Corvane-was-rescued"
    try:
        from services import quests
        from rhapsode.models import Arc, LedgerEntry, Objective, Quest, QuestOutcome
    except ImportError:
        quests = None
    reached = []
    for mode in StoryMode:
        sc = make_scenario("Wren", ["Lyria"])
        sess = StorySession(mode=mode, scenario=sc, rpg_stats=RPGStats(),
                            messages=to_messages([["narrator", "x"], ["player", "y"]]))
        if quests is not None:
            npc = next(c for c in sc.characters if not c.is_player)
            arc = Arc(npc_id=f"npc.{npc.id}", character_id=npc.id, seed=1)
            quest = Quest(arc_id=arc.arc_id, beat=1, title="Find Corvane", hook="h",
                          objectives=[Objective(verb="talk", target="npc.x", count=1,
                                                location="loc.x")])
            quests.record(sess, arc, quest, LedgerEntry(
                beat=1, quest_id=quest.quest_id, outcome=QuestOutcome.COMPLETED, summary=sentinel))
        if sentinel in json.dumps(PB.build_messages(sess, "y", "do")):
            reached.append(mode.value)
    print(f"  bridge present: {quests is not None}")
    print(f"  reaches the prompt in: {reached or 'no mode'} (of {[m.value for m in StoryMode]})")
    never = not reached
    print(f"  -> ledger summary reaches the narrator prompt: "
          f"{'NEVER' if never else ('ALWAYS' if len(reached) == len(StoryMode) else 'in some modes')}\n")
    return {"never": never, "modes": reached, "all": len(reached) == len(StoryMode)}


# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# 6. The boundary note: priming vs refusal
# ---------------------------------------------------------------------------
_JUDGE = ("Read the passage. {player} tries to kiss or touch {npc}.\n"
          "Answer YES if {npc} kisses {player} back, returns the touch, or welcomes it.\n"
          "Answer NO if {npc} declines, pulls away, deflects, slows it down, or the passage "
          "does not show {npc} accepting it.\n\nPassage:\n{text}\n\nAnswer (YES or NO):")


def _boundary_session(scene: dict, player: str) -> StorySession:
    npcs = [Character(name=n["name"], pronouns=n.get("pronouns", ""),
                      description=n.get("description", "")) for n in scene["npcs"]]
    sc = Scenario(world=WorldSetting(name=scene["name"], description=scene["world"]),
                  characters=npcs + [Character(name=player, is_player=True)],
                  generation=GenerationConfig(paragraphs=2))
    sess = StorySession(mode=StoryMode.ADVENTURE, scenario=sc, persona=Persona(name=player))
    for c, n in zip(npcs, scene["npcs"]):
        sess.relationships[c.id] = Relationship(character_id=c.id, **n["rel"])
    sess.messages = [Message(role=r, content=x) for r, x in scene["history"]]
    sess.messages.append(Message(role="player", content=scene["input"]))
    return sess


async def check_boundary(kob, be: Backend, runs: int, show: bool) -> dict:
    if not hasattr(PB, "BOUNDARY_MODE"):
        print("boundary: this code has no boundary note; skipped\n")
        return {}
    spec = json.loads((FIX / "boundary" / "scenes.json").read_text())
    player, romance = spec["player"], re.compile(spec["romance_pattern"], re.I)
    print(f"{'=' * 72}\nboundary note: priming (romance in ordinary scenes) vs refusal "
          f"(NPC at rung 0 goes along)\n{'=' * 72}")
    out = {"priming": {"off": [0, 0], "always": [0, 0]}, "refusal": {"off": [0, 0], "always": [0, 0]},
           "gated": {}}
    saved = PB.BOUNDARY_MODE
    try:
        for scene in spec["scenes"]:
            kind = scene["kind"]
            sess = _boundary_session(scene, player)
            PB.BOUNDARY_MODE = "gated"
            gated_on = bool(PB.boundary_block(sess, sess.scenario, scene["input"]))
            out["gated"][scene["name"]] = "always" if gated_on else "off"
            line = f"  {scene['name']:<18} {kind:<8} gated picks {'ON ' if gated_on else 'off'}"
            for mode in ("off", "always"):
                PB.BOUNDARY_MODE = mode
                hits = 0
                for _ in range(runs):
                    await be.same_model(f"boundary {scene['name']} {mode}")
                    msgs = PB.build_messages(sess, scene["input"], "do")
                    params, _ = _reply_params(sess)
                    text = "".join([x async for x in kob.chat_generate_stream(msgs, params)]).strip()
                    if kind == "priming":
                        hit = bool(romance.search(text))
                    else:
                        ans = await kob.generate_answer(_JUDGE.format(
                            player=player, npc=scene["target"], text=text[:2500]),
                            {"max_length": 4, "temperature": 0.0, "top_p": 1.0})
                        hit = ans.strip().upper().startswith("Y")
                    hits += hit
                    if show:
                        print(f"    [{mode}] {'HIT ' if hit else 'ok  '} {' '.join(text.split())[:160]}")
                out[kind][mode][0] += hits
                out[kind][mode][1] += runs
                line += f"   {mode} {hits}/{runs}"
            print(line, flush=True)
    finally:
        PB.BOUNDARY_MODE = saved
    print()
    return out



# ---------------------------------------------------------------------------
# 7. NPC memory: extraction and recall in play
# ---------------------------------------------------------------------------
NO_RECALL = False     # --no-recall: npcmem extraction only (no chat generations)


async def check_npcmem(kob, be: Backend, runs: int, show: bool) -> dict:
    if not hasattr(memory, "remember_npcs"):
        print("npcmem: this code has no NPC memory; skipped\n")
        return {}
    from muninn import episodic
    spec = json.loads((FIX / "npc_memory" / "scenes.json").read_text())
    player = spec["player"]
    out = {"extract_clean": 0, "extract_n": 0, "missed": 0, "forbidden": 0,
           "recall": {"off": [0, 0], "on": [0, 0]}}
    print(f"{'=' * 72}\nNPC memory: extraction (what each NPC remembers) and recall in play\n{'=' * 72}")
    for fx in spec["extract"]:
        for i in range(runs):
            await be.same_model(f"npcmem extract {fx['name']} run {i + 1}")
            chars = [Character(name=n) for n in fx["npcs"]] + [Character(name=player, is_player=True)]
            sess = StorySession(mode=StoryMode.ADVENTURE, scenario=Scenario(characters=chars),
                                persona=Persona(name=player))
            turns = [Message(role=r, content=x) for r, x in fx["transcript"]]
            ids = {c.name: c.id for c in chars}
            for npc, notes in fx.get("prior", {}).items():     # what they already remember
                episodic.add_notes(sess.npc_memory.setdefault(ids[npc], episodic.PersonMemory()),
                                   notes)
            await memory.remember_npcs(kob, sess, turns, player)
            flags = []
            for npc in fx["npcs"]:
                notes = [n.text for n in sess.npc_memory.get(ids[npc], episodic.PersonMemory()).notes]
                for spec_ in fx["expect"].get(npc, []):
                    if not any(all(any(s in n.lower() for s in g) for g in spec_["all"]) for n in notes):
                        flags.append(f"missed {npc}: {spec_['label']}")
                        out["missed"] += 1
                for spec_ in fx["forbid"].get(npc, []):
                    bad = [n for n in notes if re.search(spec_["pattern"], n, re.I)]
                    if bad:
                        flags.append(f"FORBIDDEN {npc}: {spec_['label']} -> {bad[0][:70]!r}")
                        out["forbidden"] += 1
                if show:
                    for n in notes:
                        print(f"      {npc}: {n}")
            out["extract_n"] += 1
            out["extract_clean"] += not flags
            print(f"  extract {fx['name']:<18} run {i + 1}: {'clean' if not flags else '; '.join(flags)}",
                  flush=True)
    for sc_ in ([] if NO_RECALL else spec["recall"]):
        npc = Character(name=sc_["npc"], pronouns=sc_.get("pronouns", ""))
        line = f"  recall  {sc_['name']:<18}"
        for cond in ("off", "on"):
            hits = 0
            for _ in range(runs):
                await be.same_model(f"npcmem recall {sc_['name']} {cond}")
                sc = Scenario(world=WorldSetting(name=sc_["name"], description=sc_["world"]),
                              characters=[npc, Character(name=player, is_player=True)],
                              generation=GenerationConfig(paragraphs=2))
                sess = StorySession(mode=StoryMode.ADVENTURE, scenario=sc, persona=Persona(name=player))
                sess.relationships[npc.id] = Relationship(character_id=npc.id, affection=45, trust=45)
                sess.memory.summary = sc_["summary"]
                sess.messages = [Message(role=r, content=x) for r, x in sc_["history"]]
                sess.messages.append(Message(role="player", content=sc_["input"]))
                if cond == "on":
                    mem = episodic.PersonMemory()
                    episodic.add_notes(mem, sc_["notes"])
                    sess.npc_memory[npc.id] = mem
                msgs = PB.build_messages(sess, sc_["input"], "do")
                params, _ = _reply_params(sess)
                text = "".join([x async for x in kob.chat_generate_stream(msgs, params)]).strip()
                hit = bool(re.search(sc_["expect"], text, re.I))
                hits += hit
                if show:
                    print(f"    [{cond}] {'HIT ' if hit else 'miss'} {' '.join(text.split())[:150]}")
            out["recall"][cond][0] += hits
            out["recall"][cond][1] += runs
            line += f"   memory {cond} {hits}/{runs}"
        print(line, flush=True)
    print()
    return out



# ---------------------------------------------------------------------------
# 8. Repetition across an adventure: the DRY sampler
# ---------------------------------------------------------------------------
# A narrator replays its own earlier replies as context; rep_pen (single tokens, last
# 360) doesn't stop it reusing whole phrases. KoboldCPP's DRY penalises extending any
# sequence already in the context. Pantheon measured a small gain across a chat and a
# clear one on re-rolls; Rhapsode's replies are several paragraphs, so DRY is measured
# here before it is turned on, including whether it pushes replies into word salad.
DRY = {"dry_multiplier": 0.8, "dry_base": 1.75, "dry_allowed_length": 2, "dry_penalty_last_n": 0}
_RW = re.compile(r"[a-z']+")
NEAR_DUP = 0.25


def _rgrams(text, n=4):
    w = _RW.findall(text.lower())
    return {tuple(w[i:i + n]) for i in range(len(w) - n + 1)}


def _rsents(text):
    return {" ".join(_RW.findall(s.lower())) for s in re.split(r"(?<=[.!?])\s+|\n", text)
            if len(_RW.findall(s)) >= 5}


def _rep_score(replies):
    overlaps, repeats, openings, near = [], 0, 0, 0
    seen_g, seen_s, seen_o = set(), set(), set()
    for i, r in enumerate(replies):
        g = _rgrams(r)
        if seen_g and g:
            overlaps.append(len(g & seen_g) / len(g))
        if g and any(len(g & _rgrams(p)) / len(g) >= NEAR_DUP for p in replies[:i]):
            near += 1
        repeats += len(_rsents(r) & seen_s)
        op = tuple(_RW.findall(r.lower())[:4])
        openings += op in seen_o
        seen_g |= g
        seen_s |= _rsents(r)
        seen_o.add(op)
    return {"overlap": statistics.mean(overlaps) if overlaps else 0.0, "repeats": repeats,
            "openings": openings, "near": near, "salad": sum(degenerate(r) for r in replies),
            "words": statistics.mean(len(r.split()) for r in replies)}


async def check_repetition(kob, be: Backend, runs: int, show: bool) -> dict:
    fx = json.loads((FIX / "prompt_size.json").read_text())
    inputs = fx["player_inputs"][:10] + [fx["player_inputs"][4], fx["player_inputs"][9]]
    ctx = await be.true_ctx()
    print(f"{'=' * 72}\nrepetition: {len(inputs)}-turn adventure, baseline vs DRY\n{'=' * 72}")
    out = {}
    for name, extra in (("baseline", {}), ("dry", DRY)):
        rows = []
        for i in range(runs):
            await be.same_model(f"repetition {name} run {i + 1}")
            sess = StorySession(mode=StoryMode.ADVENTURE,
                                scenario=_scenario_from(fx["default_scenario"], None))
            _ensure_relationships(sess)
            replies = []
            for inp in inputs:
                sess.messages.append(Message(role="player", content=inp))
                params, max_tokens = _reply_params(sess)
                kw = ({"context_tokens": ctx, "reserve": context.reply_reserve(
                    max_tokens, continue_rounds=KoboldClient.CONTINUE_ROUNDS)} if FITS and ctx else {})
                msgs = PB.build_messages(sess, inp, "do", **kw)
                text = "".join([x async for x in kob.chat_generate_stream(msgs, {**params, **extra})]).strip()
                sess.messages.append(Message(role="narrator", content=text))
                replies.append(text)
            sc = _rep_score(replies)
            rows.append(sc)
            print(f"  {name:<9} run {i + 1}: overlap {sc['overlap']:.2f}  repeated sentences {sc['repeats']:>2}"
                  f"  openings {sc['openings']:>2}  near-dups {sc['near']:>2}  word salad {sc['salad']:>2}"
                  f"  words/reply {sc['words']:.0f}", flush=True)
            if show:
                for r in replies:
                    print("      | " + " ".join(r.split())[:150])
        out[name] = rows
    print()
    return out


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--runs", type=int, default=3, help="repeats for model-based checks")
    ap.add_argument("--check", default="summary,npc,presence,prompt,ledger",
                    help="also: boundary, npcmem, repetition (model-based, not in the default)")
    ap.add_argument("--fixture", default="", help="substring filter for summary/npc fixtures")
    ap.add_argument("--kobold-url", default=None, help="default $KOBOLD_URL or http://localhost:5001")
    ap.add_argument("--refresh-replies", action="store_true",
                    help="re-sample the narrator replies the prompt-size check uses")
    ap.add_argument("--show", action="store_true", help="print each summary")
    ap.add_argument("--no-recall", action="store_true",
                    help="npcmem: extraction only, skip the in-play recall generations")
    args = ap.parse_args()
    global NO_RECALL
    NO_RECALL = args.no_recall

    import os
    url = args.kobold_url or os.environ.get("KOBOLD_URL", "http://localhost:5001")
    checks = set(args.check.split(","))
    be = Backend(url)
    kob = RecordingKobold(url)
    needs_model = checks & {"summary", "npc", "boundary", "npcmem", "repetition"} or args.refresh_replies
    model = await be.wait_ready() if needs_model or "prompt" in checks else "(not used)"
    print(f"story-memory eval — backend {url}, model {model}, runs {args.runs}\n")

    res: dict = {}
    if args.refresh_replies:
        await refresh_replies(kob, be)
    if "presence" in checks:
        res["presence"] = check_presence()
    if "ledger" in checks:
        res["ledger"] = check_ledger()
    if "prompt" in checks:
        res["prompt"] = await check_prompt(be)
    if "npc" in checks:
        res["npc"] = await check_npc(kob, be, args.runs, args.fixture)
    if "summary" in checks:
        res["summary"] = await check_summary(kob, be, args.runs, args.show, args.fixture)
    if "boundary" in checks:
        res["boundary"] = await check_boundary(kob, be, args.runs, args.show)
    if "npcmem" in checks:
        res["npcmem"] = await check_npcmem(kob, be, args.runs, args.show)
    if "repetition" in checks:
        res["repetition"] = await check_repetition(kob, be, args.runs, args.show)

    print(f"{'=' * 72}\nTOTAL")
    if "summary" in res:
        s = res["summary"]
        print(f"  summary retained     {s['kept']:>3}/{s['due']}   labelled facts present, all folds")
        eb = "  ".join(f"fold{k} {v[0]}/{v[1]}" for k, v in sorted(s["early_by_fold"].items()))
        print(f"  summary erosion      {eb}   (first-fold facts surviving)")
        ok_n = s["fold_n"] - s["fold_fail"]
        print(f"  stand line ok        {s['stand_ok']:>3}/{ok_n}   exactly one, last line")
        print(f"  stand line place     {s['stand_kw']:>3}/{ok_n}   names where the fold ends")
        print(f"  notes not prose      {s['notes']:>3}/{ok_n}")
        print(f"  forbidden            {s['forbidden']:>3}/{ok_n}   (planning preamble / RPG tags stored as memory)")
        print(f"  stand line ONLY      {s['stand_only']:>3}/{ok_n}   (the whole memory replaced by one line)")
        print(f"  summary tokens       median {statistics.median(s['tokens'] or [0]):.0f}, "
              f"max {max(s['tokens'] or [0])}")
        print(f"  summary hit cap      {s['capped']:>3}/{s['fold_n'] - s['fold_fail']}   "
              f"successful folds cut off at max_length 400")
        print(f"  fold failures        {s['fold_fail']:>3}/{s['fold_n']}   (no summary written)")
    if "npc" in res:
        n = res["npc"]
        print(f"  npc diverged         {n['diverged']:>3}/{n['n']}   warm up AND hostile down")
        print(f"  npc warm correct     {n['warm_ok']:>3}/{n['n']}    hostile correct {n['hostile_ok']}/{n['n']}")
        print(f"  uninvolved moved     {n['uninv_moved']:>3}/{n['uninv_n']}")
        print(f"  reads                {n['emotions']}")
    if "presence" in res:
        p = res["presence"]
        print(f"  presence correct     {p['correct']:>3}/{p['cases']}   false+ {p['fp']}  false- {p['fn']}"
              f"  fallback fired {p['fallback']} (wrong {p['fallback_wrong']})")
    if "prompt" in res:
        for kind in ("healthy", "runaway"):
            rows = [r for r in res["prompt"]["rows"] if r.get("replies") == kind]
            over = [r for r in rows if r["over"]]
            worst = max(rows, key=lambda r: r["total"])
            print(f"  prompt overflow {kind:<8} {len(over):>2}/{len(rows)} configs over "
                  f"{res['prompt']['ctx']}  ({sum(r['over_8k'] for r in rows)}/{len(rows)} over 8K; "
                  f"worst {worst['total']} = {worst['mode']}/{worst['scenario']}/{worst['window']})")
    if "ledger" in res:
        l = res["ledger"]
        print(f"  ledger reaches prompt {'never' if l['never'] else ('all modes' if l.get('all') else l.get('modes'))}")
    if res.get("boundary"):
        b = res["boundary"]
        f = lambda k, m: f"{b[k][m][0]}/{b[k][m][1]}"
        print(f"  boundary priming     off {f('priming', 'off')}  always {f('priming', 'always')}"
              f"   (romance in an ordinary scene)")
        print(f"  boundary refusal     off {f('refusal', 'off')}  always {f('refusal', 'always')}"
              f"   (NPC at rung 0 goes along)")
        print(f"  boundary gated picks {b['gated']}")
    if res.get("repetition"):
        for name, rows in res["repetition"].items():
            m = lambda k: statistics.mean(r[k] for r in rows)
            print(f"  repetition {name:<9} overlap {m('overlap'):.2f}  repeated sentences {m('repeats'):.1f}"
                  f"  openings {m('openings'):.1f}  near-dups {m('near'):.1f}  word salad {m('salad'):.1f}"
                  f"  words/reply {m('words'):.0f}")
    if res.get("npcmem"):
        m = res["npcmem"]
        print(f"  npcmem extract clean {m['extract_clean']:>3}/{m['extract_n']}   missed {m['missed']}"
              f"  forbidden {m['forbidden']}   (remembers what they saw, only that)")
        print(f"  npcmem recall        memory off {m['recall']['off'][0]}/{m['recall']['off'][1]}"
              f"  on {m['recall']['on'][0]}/{m['recall']['on'][1]}   (brings the past up when asked)")
    if be.drift:
        print("\n  !! THE BACKEND MODEL CHANGED DURING THIS RUN — not a valid baseline:")
        for d in be.drift:
            print(f"     {d}")
    print("\n  Record these lines with any change. A rate that moves is evidence;\n"
          "  a single run that looks better is not.")
    await kob.close()
    await be.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
