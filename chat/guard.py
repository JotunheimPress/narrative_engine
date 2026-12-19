"""Guard my character in a chat (WHIMSY_CHAT_PLAN.md S-7): which candidate sentences write the player's
character. Fortuna first, the model as the fallback, as companion's services/guard.py at 77cb735.

The candidates, the model's prompt, its parsing and the removal are campaign/guard.py's, which are
companion's word for word; campaigns keep judging with the model only (parity D-7). Fortuna gets one
yes/no question per candidate, all in one request (up to BATCH), and a sentence goes when P(yes) >= MIN_P.
When Fortuna can't answer (off, unreachable, an error, a timeout, a malformed answer), the model judges.

GUARD_ENGINE (environment): `fortuna` (default) or `kobold` (the model only). Companion's `compare` isn't
ported here (D-7) and reads as `fortuna`.
"""
from __future__ import annotations

from campaign import guard as G
from campaign.models import PlayerCharacter
from campaign.ports import Model
from chat import fortuna

# Companion's, measured on 34 hand-labelled sentences (2026-11-17): every innocent sentence scored
# 0.05-0.19 and every one deciding for the player 0.28-0.78. Removing her sentence is the costly mistake.
MIN_P = 0.3
# Fortuna takes at most 32 questions a request; each is one model pass over the passage.
BATCH = 32


def _rules(char: str, persona: PlayerCharacter, action: str = "") -> tuple:
    """(user, char, what counts as deciding for user, what doesn't), honouring the player's control
    settings and their action as the model's prompt does."""
    user = persona.name or "User"
    _, beyond, retold = G.guard_action_terms(action, user)
    c = getattr(persona, "control", None)
    acts, says, thinks = (c.actions, c.dialogue, c.thoughts) if c is not None else (False,) * 3
    verbs = [v for off, v in ((not acts, "does"), (not says, "says"),
                              (not thinks, "thinks or feels")) if off] + ["decides"]
    small = (", even something small like pausing, nodding, looking or stepping somewhere"
             if not acts else "")
    allowed = [w for on, w in ((acts, "small actions"), (says, "spoken lines"),
                               (thinks, "thoughts and feelings")) if on]
    done = (", ".join(verbs[:-1]) + " or " if len(verbs) > 1 else "") + verbs[-1]
    yes = f"{user} {done} something in it{small}{beyond}"
    no = (f"{user} is only watched, spoken to, touched, told or asked to do something, or "
          f"mentioned while {char} or someone else does the acting{retold}")
    if allowed:
        no += f"; the player allows {user}'s {' and '.join(allowed)}, so those alone don't count"
    return user, char, yes, no


def fortuna_request(text: str, char: str, persona: PlayerCharacter, candidates: list,
                    action: str = "") -> tuple:
    """(state, {qid: (instructions, criteria)}): the player's action if any, the passage with numbered
    sentences, and one yes/no question per candidate."""
    user, char, yes, no = _rules(char, persona, action)
    block, _, _ = G.guard_action_terms(action, user)
    pron = " ".join((getattr(persona, "pronouns", "") or "").split())
    who = user + (f" (pronouns: {pron})" if pron else "") + ', sometimes called "you"'
    sents = [x for p in G.split_sentences(text) for x in p]
    state = (f"In a roleplay, a human plays {who}, and the writer plays {char} and everyone "
             f"else. The writer must never decide for {user}. {block}The writer's latest passage, "
             "one sentence per line:\n\n" + "\n".join(f"[{n}] {s}" for n, s in enumerate(sents, 1)))
    questions = {
        f"s{n}": (f"In sentence [{n}], does the writer decide for {user}?",
                  {"true": f"In sentence [{n}], {yes}.",
                   "false": f"In sentence [{n}], {no}."})
        for n in candidates}
    return state, questions


async def judge_fortuna(client: fortuna.FortunaClient, text: str, char: str, persona: PlayerCharacter,
                        candidates: list, action: str = "") -> dict:
    """{sentence number: P(it decides for the player)}. Raises fortuna.FortunaError."""
    state, questions = fortuna_request(text, char, persona, candidates, action)
    items = list(questions.items())
    probs: dict = {}
    for i in range(0, len(items), BATCH):
        part = dict(items[i:i + BATCH])
        got = await client.noul(state, part, timeout=6 + 0.6 * len(part))
        probs.update({int(qid[1:]): p for qid, p in got.items()})
    return probs


async def judge_model(model: Model, text: str, char: str, persona: PlayerCharacter, candidates: list,
                      action: str = "") -> set:
    """The candidates the model marks YES; any failure: none (the reply is kept)."""
    try:
        answer = await model.generate_answer(
            G.build_guard_prompt(text, persona, candidates, char, action),
            {"max_length": 8 * len(candidates) + 8, "temperature": 0.0, "top_p": 1.0, "rep_pen": 1.0})
    except Exception:  # noqa: BLE001
        return set()
    return G.parse_guard(answer, candidates)


async def judge(model: Model, text: str, char: str, persona: PlayerCharacter, candidates: list,
                action: str = "") -> set:
    """The candidate sentences (1-based, split_sentences order) that decide for the player."""
    if not candidates:
        return set()
    client = fortuna.client()
    if fortuna.engine("GUARD_ENGINE") == "kobold" or not client.available():
        return await judge_model(model, text, char, persona, candidates, action)
    try:
        probs = await judge_fortuna(client, text, char, persona, candidates, action)
    except fortuna.FortunaError as e:
        print(f"[guard] Fortuna unavailable, using KoboldCPP: {e}", flush=True)
        return await judge_model(model, text, char, persona, candidates, action)
    return {n for n, p in probs.items() if p >= MIN_P}


async def guard_sentences(model: Model, text: str, persona: PlayerCharacter, writer: str,
                          writer_pronouns: str, action: str = "") -> set:
    """campaign.guard.guard_sentences, judged Fortuna first: the sentences writing the player."""
    # carry=False: MIN_P was measured on the candidates before #138's carry rule.
    candidates = G.guard_candidates(text, persona, writer_pronouns, action, carry=False)
    drop = await judge(model, text, writer, persona, candidates, action)
    if drop:
        n = sum(len(p) for p in G.split_sentences(text))
        print(f"[guard] removed sentence(s) {sorted(drop)} of {n}", flush=True)
    return drop
