"""
Builds chat-format message lists for KoboldCPP's /v1/chat/completions endpoint.

Each mode produces:
  - A system message containing world/character/narrator context and a clear
    prose-only directive (this is what instruction-tuned models actually obey)
  - User/assistant turns from session history
  - A trailing user turn to prompt the next response

Using the chat API instead of raw completion ensures the model's chat template
tokens are used, which dramatically improves instruction-following.
"""
import re

from muninn import context, episodic
from muninn import relationship as R

from models.schema import StorySession, StoryMode, Scenario
from services import quests, scene

MAX_HISTORY_MESSAGES = 30


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def build_messages(session: StorySession, user_input: str, action_type: str,
                   context_tokens: int = 0, reserve: int = 0,
                   trimmed: list | None = None) -> list[dict]:
    """Return a list of {role, content} dicts for /v1/chat/completions.

    With `context_tokens`, the oldest history turns are dropped until the prompt plus
    `reserve` (the reply, muninn.context.reply_reserve) fits that window. KoboldCPP cuts
    an over-long prompt from the FRONT with no error, and the front is the system turn:
    world, characters, STORY SO FAR, relationships. Dropping old turns instead loses
    only what the summary is about to absorb. The count dropped goes into `trimmed`."""
    sc = session.scenario
    mode = session.mode

    if mode == StoryMode.ADVENTURE:
        messages = _adventure_messages(session, sc, user_input, action_type)
    elif mode == StoryMode.RPG:
        messages = _rpg_messages(session, sc, user_input, action_type)
    elif mode == StoryMode.CHAT:
        messages = _chat_messages(session, sc, user_input, action_type)
    else:
        messages = _story_messages(session, sc, user_input, action_type)

    # Long-term memory: inject the rolling summary so long adventures stay coherent.
    if session.memory.summary and messages and messages[0].get("role") == "system":
        messages[0]["content"] += (
            "\n\nSTORY SO FAR (established canon — stay consistent with it, but it has "
            "already happened: never retell it; the story below continues from where it "
            "leaves off):\n" + session.memory.summary)

    # Quest outcomes from the narrative engine's ledger (services/quests.py): before,
    # a finished quest reached the narrator only if the summary happened to keep it.
    log = quests.log_block(session)
    if log and messages and messages[0].get("role") == "system":
        messages[0]["content"] += "\n\n" + log

    # Inject the current relationship dynamics for on-scene NPCs into the system turn,
    # so behaviour tracks where each persona↔character relationship actually is.
    rel_txt = relationship_block(session, sc)
    if rel_txt and messages and messages[0].get("role") == "system":
        messages[0]["content"] += "\n\n" + rel_txt

    # The physical limit restated last, after the closing user turn (see boundary_block).
    # It is never trimmed: it belongs with the system turn in the fixed part.
    note = boundary_block(session, sc, user_input)
    tail = [{"role": "system", "content": note}] if note else []

    if context_tokens and messages and messages[0].get("role") == "system":
        kept, dropped = context.fit_history(messages[:1] + tail, messages[1:], context_tokens,
                                            reserve)
        messages = messages[:1] + kept
        if trimmed is not None:
            trimmed.append(dropped)
    return messages + tail


def npc_pronouns(c) -> "R.Pronouns":
    """The NPC's pronouns for relationship text. Blank is they/them here: Muninn's own
    default is she/her (what every Pantheon card was written against), which would
    misgender most of a cast."""
    return R.Pronouns.parse(getattr(c, "pronouns", "") or "they/them")


# ---------------------------------------------------------------------------
# Relationship integration (session-scoped; see STORY_RELATIONSHIP_PLAN.md)
# ---------------------------------------------------------------------------

def persona_name(session: StorySession, sc: Scenario | None) -> str:
    if session.persona and session.persona.name:
        return session.persona.name
    if sc:
        player = next((c for c in sc.characters if c.is_player), None)
        if player:
            return player.name
    return "You"


def active_npc_ids(session: StorySession, sc: Scenario | None, extra_text: str = "") -> set[str]:
    """NPC ids in the scene now (services/scene.py): whole-word names over the last
    few messages, exits respected, nobody when the player is alone."""
    return scene.present(session, sc, extra_text)


def relationship_block(session: StorySession, sc: Scenario | None, extra_text: str = "") -> str:
    """Descriptor text for on-scene NPCs that have a session relationship."""
    if not sc or not session.relationships:
        return ""
    npcs = {c.id: c for c in sc.characters if not c.is_player}
    active = active_npc_ids(session, sc, extra_text)
    who = persona_name(session, sc)
    lines = []
    for cid, rel in session.relationships.items():
        c = npcs.get(cid)
        if not c or cid not in active:
            continue
        power = rel.power_dynamic if rel.power_dynamic is not None else 0.0
        social = rel.social_acceptance if rel.social_acceptance is not None else 50.0
        line = R.descriptor(rel, c.name, who, power, social, pronouns=npc_pronouns(c))
        beat = session.pending_milestones.get(cid)
        if beat:                                  # one time only: main.generate consumes it
            line += " MILESTONE MOMENT — " + beat
        remembered = episodic.render(session.npc_memory.get(cid), c.name, who)
        if remembered:                            # what they remember, and why they feel it
            line += " " + remembered
        lines.append(line)
    if not lines:
        return ""
    return ("CURRENT RELATIONSHIP DYNAMICS (portray each character exactly at this level — "
            "let tension and closeness build or ease naturally from the interaction, never skip ahead):\n"
            + "\n".join(lines))


# ---------------------------------------------------------------------------
# Boundary note: the physical limit restated AFTER the history
# ---------------------------------------------------------------------------
# The relationship descriptor sits in the system turn, which is far back by
# mid-story, and small models weight recent tokens far more. Pantheon found the
# limit was ignored until it was restated after the history, naming concrete acts
# (muninn.relationship.boundary_note). Rhapsode scenes hold several NPCs and most
# are not romantic, so the note is gated: it is added for an on-scene NPC only when
# intimacy has begun, attraction is notable, or the player's message reaches for
# physical intimacy. Otherwise a reminder about kissing would sit at the end of
# every battle and haggle. BOUNDARY_MODE "always" / "off" exist for the eval.
BOUNDARY_MODE = "gated"          # "gated" | "always" | "off"
BOUNDARY_ATTRACTION = 40.0       # attraction at or above this gets the note anyway
_INTIMATE = re.compile(
    r"\b(?:kiss\w*|lips|caress\w*|embrac\w*|cuddl\w*|snuggl\w*|nuzzl\w*|fondl\w*|grop\w*"
    r"|undress\w*|naked|nude|seduc\w*|flirt\w*|make love|making love|sex\w*|bed (?:her|him|them)"
    r"|(?:hold|holds|holding|take|takes|taking) (?:her|his|their) hand"
    r"|(?:touch|touches|touching|stroke|strokes|stroking) (?:her|his|their|him|them)\b)", re.I)
_BOUNDARY_LABEL = "[Boundary reminder] "
_SANCTION = " Turning something down"


def wants_boundary(rel, player_text: str = "") -> bool:
    if BOUNDARY_MODE == "off":
        return False
    if BOUNDARY_MODE == "always":
        return True
    return (R.physical_tier(rel)[0] >= 1 or rel.attraction >= BOUNDARY_ATTRACTION
            or bool(_INTIMATE.search(player_text or "")))


def boundary_block(session: StorySession, sc: Scenario | None, player_text: str = "") -> str:
    """One trailing note with each gated on-scene NPC's limit, and the sanction to
    refuse said once. "" when no NPC needs it."""
    if not sc or not session.relationships:
        return ""
    npcs = {c.id: c for c in sc.characters if not c.is_player}
    who = persona_name(session, sc)
    limits, sanction = [], ""
    for cid in sorted(active_npc_ids(session, sc), key=lambda i: npcs[i].name if i in npcs else ""):
        rel, c = session.relationships.get(cid), npcs.get(cid)
        if not rel or not c or not wants_boundary(rel, player_text):
            continue
        note = R.boundary_note(rel, c.name, who, pronouns=npc_pronouns(c))
        body = note[len(_BOUNDARY_LABEL):] if note.startswith(_BOUNDARY_LABEL) else note
        limit, sep, rest = body.partition(_SANCTION)
        limits.append(limit.strip())
        sanction = sanction or (sep + rest)
    if not limits:
        return ""
    return _BOUNDARY_LABEL + " ".join(limits) + sanction


def build_image_prompt(session: StorySession, user_prompt: str) -> str:
    """Build a detailed image-generation prompt from context."""
    sc = session.scenario
    parts = []
    if sc:
        parts.append(f"{sc.world.genre} setting, {sc.world.tone} tone")
        if sc.world.time_period:
            parts.append(sc.world.time_period)
    if user_prompt:
        parts.append(user_prompt)
    recent = [m for m in session.messages[-5:] if m.role in ("narrator", "player")]
    if recent:
        parts.append(f"scene: {recent[-1].content[:200]}")
    return ", ".join(parts)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _world_block(sc: Scenario) -> str:
    world = sc.world
    lines = [f"WORLD: {world.name}", f"Genre: {world.genre}  |  Tone: {world.tone}"]
    if world.description:
        lines.append(world.description)
    if world.time_period:
        lines.append(f"Time period: {world.time_period}")
    if world.location:
        # Where the story STARTS. It stays in every prompt, and labelled plainly
        # "Location:" it reads as where things are now, pulling long stories back.
        lines.append(f"Starting location (the story may have moved on since; follow where "
                     f"it is now): {world.location}")
    if world.lore:
        lines.append(f"Lore: {world.lore}")
    return "\n".join(lines)


def _characters_block(sc: Scenario, include_player: bool = True) -> str:
    lines = ["CHARACTERS:"]
    for c in sc.characters:
        if not include_player and c.is_player:
            continue
        line = f"  {c.name} ({c.role})"
        if c.description:
            line += f": {c.description}"
        if c.personality:
            line += f"  |  Personality: {c.personality}"
        if c.speaking_style:
            line += f"  |  Voice: {c.speaking_style}"
        lines.append(line)
    return "\n".join(lines)


def _narrator_block(sc: Scenario) -> str:
    nar = sc.narrator
    lines = [f"NARRATOR: {nar.persona}"]
    if nar.style:
        lines.append(f"Style: {nar.style}")
    if nar.perspective:
        lines.append(f"Perspective: {nar.perspective} person")
    if nar.voice:
        lines.append(f"Voice: {nar.voice}")
    return "\n".join(lines)


def _prose_rule(paragraphs: int, perspective: str = "third") -> str:
    return (
        f"Write exactly {paragraphs} paragraph(s) of {perspective}-person narrative prose. "
        "Output story content ONLY. "
        "Do NOT include any planning, numbered scene breakdowns, outlines, headers, "
        "bracketed notes, or meta-commentary of any kind. "
        "Do NOT repeat descriptions or phrasing you have already used — advance the scene with a new, "
        "concrete beat each time, and react to what just happened. "
        "Your very first word must be part of the story."
    )


def _history_to_messages(session: StorySession, max_msgs: int = MAX_HISTORY_MESSAGES) -> list[dict]:
    """Convert session message history to alternating user/assistant turns.

    - player  → user
    - narrator / character:* → assistant
    - system  → skipped (belongs in system prompt)

    Consecutive same-role messages are merged to satisfy the chat API's
    alternating-turn requirement.
    """
    raw: list[dict] = []
    # Skip turns already folded into the memory summary; keep the recent window.
    window = session.messages[session.memory.last_summarized_index:][-max_msgs:]
    for msg in window:
        if msg.role == "player":
            if msg.content:
                raw.append({"role": "user", "content": msg.content})
        elif msg.role in ("narrator", "event") or msg.role.startswith("character:"):
            raw.append({"role": "assistant", "content": msg.content})
        # "system" role messages are silently dropped — they live in the system turn

    # Merge consecutive same-role messages (guards against edge cases)
    merged: list[dict] = []
    for m in raw:
        if merged and merged[-1]["role"] == m["role"]:
            merged[-1]["content"] += "\n\n" + m["content"]
        else:
            merged.append({"role": m["role"], "content": m["content"]})
    return merged


def _ensure_ends_with_user(messages: list[dict], fallback: str = "Continue.",
                           session: StorySession | None = None) -> list[dict]:
    """Guarantee the list ends with a user turn (required by chat completions).

    After an Event (a scene event the player asked for), "Continue." read as "go on
    with the story" and the event got skipped past; the closing turn names it instead."""
    if not messages or messages[-1]["role"] != "user":
        latest = next((m for m in reversed(session.messages) if m.role != "system"), None) \
            if session else None
        if latest is not None and latest.role == "event":
            fallback = event_reaction_turn(latest.content)
        messages.append({"role": "user", "content": fallback})
    return messages


def event_reaction_turn(event: str) -> str:
    q = " ".join(event.split())
    if len(q) > 200:
        q = q[:200].rsplit(" ", 1)[0] + " …"
    return (f"Something just happened in the scene: \"{q}\"\n"
            "Continue from exactly there — show how the characters react to it, in the "
            "moment. Do not retell the event or jump ahead.")


# ---------------------------------------------------------------------------
# Story mode
# ---------------------------------------------------------------------------

def _story_messages(
    session: StorySession, sc: Scenario | None, user_input: str, action_type: str
) -> list[dict]:
    paragraphs = sc.generation.paragraphs if sc else 3
    perspective = (sc.narrator.perspective if sc else "third") or "third"

    parts: list[str] = []
    if sc:
        parts.append(_world_block(sc))
        parts.append("")
        if sc.characters:
            parts.append(_characters_block(sc))
            parts.append("")
        parts.append(_narrator_block(sc))
        parts.append("")
    parts.append(_prose_rule(paragraphs, perspective))

    messages: list[dict] = [{"role": "system", "content": "\n".join(parts)}]

    history = _history_to_messages(session)

    if not history:
        # No messages yet — seed the opening scene as the first assistant turn
        if sc and sc.opening_scene:
            messages.append({"role": "user", "content": "Begin the story."})
            messages.append({"role": "assistant", "content": sc.opening_scene})
    else:
        messages.extend(history)

    # The player message was already appended to session.messages before build_messages
    # was called, so it appears in history as the last user turn when user_input is set.
    # When there's no user input we just need a trailing "Continue." to keep things moving.
    _ensure_ends_with_user(messages, "Continue.", session)
    return messages


# ---------------------------------------------------------------------------
# Adventure mode
# ---------------------------------------------------------------------------

def _adventure_messages(
    session: StorySession, sc: Scenario | None, user_input: str, action_type: str
) -> list[dict]:
    paragraphs = sc.generation.paragraphs if sc else 2

    parts: list[str] = []
    if sc:
        parts.append(_world_block(sc))
        parts.append("")
        player = next((c for c in sc.characters if c.is_player), None)
        if player:
            parts.append(f"YOU ARE: {player.name}")
            if player.description:
                parts.append(player.description)
            if player.personality:
                parts.append(f"Your personality: {player.personality}")
            parts.append("")
        npcs = [c for c in sc.characters if not c.is_player]
        if npcs:
            parts.append("NOTABLE CHARACTERS:")
            for c in npcs:
                line = f"  {c.name}"
                if c.description:
                    line += f": {c.description}"
                parts.append(line)
            parts.append("")
    parts.append(_prose_rule(paragraphs, "second"))

    messages: list[dict] = [{"role": "system", "content": "\n".join(parts)}]

    history = _history_to_messages(session)

    if not history:
        if sc and sc.opening_scene:
            messages.append({"role": "user", "content": "Begin the adventure."})
            messages.append({"role": "assistant", "content": sc.opening_scene})
    else:
        messages.extend(history)

    _ensure_ends_with_user(messages, "Continue.", session)
    return messages


# ---------------------------------------------------------------------------
# RPG mode
# ---------------------------------------------------------------------------

def _rpg_messages(
    session: StorySession, sc: Scenario | None, user_input: str, action_type: str
) -> list[dict]:
    paragraphs = sc.generation.paragraphs if sc else 2

    parts: list[str] = []
    if sc:
        parts.append(_world_block(sc))
        parts.append("")
        player = next((c for c in sc.characters if c.is_player), None)
        if player:
            parts.append(f"PLAYER CHARACTER: {player.name}")
            if player.description:
                parts.append(player.description)
            parts.append("")

    if session.rpg_stats:
        st = session.rpg_stats
        parts.append(
            f"[Character Status]\n"
            f"HP: {st.hp}/{st.max_hp}  Level: {st.level}  Gold: {st.gold}\n"
            f"STR:{st.strength} DEX:{st.dexterity} INT:{st.intelligence} CHA:{st.charisma}\n"
            f"Inventory: {', '.join(st.inventory) if st.inventory else 'empty'}\n"
            f"Quests: {', '.join(st.quests) if st.quests else 'none'}"
        )
        parts.append("")

    parts.append(
        _prose_rule(paragraphs, "second") + " "
        "If HP changes or items are gained/lost, append a single tag at the very end of your "
        "response after the prose: [HP: -10], [GAINED: sword], [LOST: potion], [GOLD: +50]."
    )

    messages: list[dict] = [{"role": "system", "content": "\n".join(parts)}]

    history = _history_to_messages(session)

    if not history:
        if sc and sc.opening_scene:
            messages.append({"role": "user", "content": "Begin the adventure."})
            messages.append({"role": "assistant", "content": sc.opening_scene})
    else:
        messages.extend(history)

    _ensure_ends_with_user(messages, "Continue.", session)
    return messages


# ---------------------------------------------------------------------------
# Chat mode  (narrator + character hybrid, Perchance-style)
#
# The AI simultaneously plays the narrator (scene description, atmosphere,
# physical action) and the NPC character (voiced dialogue within that prose).
# Output is continuous narrative that includes the character speaking naturally,
# not a pure dialogue exchange.
# ---------------------------------------------------------------------------

def _chat_messages(
    session: StorySession, sc: Scenario | None, user_input: str, action_type: str
) -> list[dict]:
    chat_char = None
    player_char = None
    if sc:
        for c in sc.characters:
            if c.is_player:
                player_char = c
            elif chat_char is None:
                chat_char = c

    char_name   = chat_char.name   if chat_char   else "Character"
    player_name = player_char.name if player_char else "Player"

    parts: list[str] = [
        "You are a third-person narrator telling an interactive story.",
        "Your job is to describe what both characters do, feel, and say — not to speak AS either character.",
        "",
    ]

    if chat_char:
        parts.append(f"CHARACTER: {char_name}")
        if chat_char.description:
            parts.append(f"  {chat_char.description}")
        if chat_char.personality:
            parts.append(f"  Personality: {chat_char.personality}")
        if chat_char.appearance:
            parts.append(f"  Appearance: {chat_char.appearance}")
        if chat_char.speaking_style:
            parts.append(f"  Speaking style: {chat_char.speaking_style}")
        parts.append("")

    parts.append(f"PLAYER CHARACTER: {player_name}")
    if player_char:
        if player_char.description:
            parts.append(f"  {player_char.description}")
        if player_char.personality:
            parts.append(f"  Personality: {player_char.personality}")
    parts.append("")

    if sc:
        parts.append(_world_block(sc))
        parts.append("")

    # Chat is a back-and-forth exchange — keep responses tight
    paragraphs = min(sc.generation.paragraphs if sc else 1, 2)
    parts.extend([
        "RULES:",
        f"- Write {paragraphs} tight paragraph(s) of third-person narrative prose per response.",
        f"- The narrator's voice leads: describe the setting, both characters' body language,",
        f"  physical sensations, atmosphere, and emotional undertones.",
        f"- Dialogue from {char_name} may appear naturally inside the prose — quoted, attributed,",
        f"  brief. It should feel like one moment in the scene, not the whole response.",
        f"- Also narrate {player_name}'s reactions and presence — they are part of the scene.",
        "- Do NOT write a dialogue exchange. Prose comes first, dialogue is incidental.",
        "- Output narrative prose only. No headers, no planning, no meta-commentary.",
        "- Your very first word must be story prose.",
    ])

    messages: list[dict] = [{"role": "system", "content": "\n".join(parts)}]

    # Build history with player name prefixed on user turns for clarity
    history: list[dict] = []
    for msg in session.messages[session.memory.last_summarized_index:][-MAX_HISTORY_MESSAGES:]:
        if msg.role == "player":
            if msg.content:
                history.append({"role": "user", "content": f"{player_name}: {msg.content}"})
        elif msg.role in ("narrator", "event") or msg.role.startswith("character:"):
            history.append({"role": "assistant", "content": msg.content})

    # Merge consecutive same-role messages
    merged: list[dict] = []
    for m in history:
        if merged and merged[-1]["role"] == m["role"]:
            merged[-1]["content"] += "\n\n" + m["content"]
        else:
            merged.append({"role": m["role"], "content": m["content"]})

    if not merged:
        if sc and sc.opening_scene:
            messages.append({"role": "user", "content": f"{player_name} arrives."})
            messages.append({"role": "assistant", "content": sc.opening_scene})
    else:
        messages.extend(merged)

    _ensure_ends_with_user(messages, "Continue the scene.", session)
    return messages


# ---------------------------------------------------------------------------
# Events and drafts of the player's input (same feature as Pantheon's narrator)
#
# Their own short prompts, not mode variants: an Event is the world doing something,
# not the story's narrator moving the plot, and a draft is written as the player. The
# scene goes in as a labelled transcript in one user turn with the rules restated last
# — in Pantheon, with only the system rules, the narrator slid into writing the
# characters' lines for paragraphs.
# ---------------------------------------------------------------------------
SCENE_TURNS = 16

EVENT_SYSTEM = (
    "You add events to an ongoing interactive story. You do not tell the story and you "
    "are not a character in it. Write ONE short event that happens in the scene right now "
    "— something in the surroundings, a sound, a change in light or weather, someone else "
    "arriving, an object, news, an interruption — that gives the characters something to "
    "react to.\n"
    "Keep it neutral: it takes no side, resolves nothing, and does not push the scene toward "
    "romance, intimacy or violence. Third person, present tense, two to four sentences. "
    "Never write dialogue, actions, thoughts, feelings or decisions for {player} or for "
    "{cast}; describe only the world and anyone else in it. Stay consistent with the "
    "setting and what has happened. Do not recap."
)

DRAFT_SYSTEM = (
    "You write {player}'s next input in an ongoing interactive story. Write ONLY what "
    "{player} does and says next, reacting to the latest moment. Never write what anyone "
    "else says, does, thinks or feels, and do not narrate the world. Write it the way "
    "{player}'s earlier inputs are written — same person, tense and style (first person if "
    "there are none). Keep it short: one to three sentences. No preamble, no name label, no "
    "quotation marks around the whole input."
)


def speaker(role: str, player: str) -> str:
    if role == "player":
        return player
    if role.startswith("character:"):
        return role.split(":", 1)[1]
    return "Event" if role == "event" else "Narrator"


def _player(session: StorySession, sc: Scenario | None) -> str:
    name = persona_name(session, sc)
    return "The player" if name == "You" else name      # "You's next input" reads badly


def _cast(sc: Scenario | None) -> list[str]:
    return [c.name for c in sc.characters if not c.is_player] if sc else []


def scene_transcript(session: StorySession, player: str, turns: int = SCENE_TURNS) -> str:
    msgs = [m for m in session.messages[session.memory.last_summarized_index:]
            if m.role != "system" and m.content]
    return "\n\n".join(f"{speaker(m.role, player)}: {m.content}" for m in msgs[-turns:])


def _scene_context(session: StorySession, sc: Scenario | None, player: str) -> str:
    parts = []
    if sc:
        parts.append(_world_block(sc))
        if sc.characters:
            parts.append(_characters_block(sc))
    if session.memory.summary:
        parts.append("Story so far:\n" + session.memory.summary)
    scene = scene_transcript(session, player)
    if not scene and sc and sc.opening_scene:
        scene = f"Narrator: {sc.opening_scene}"
    parts.append("The scene, most recent last:\n" + (scene or "(nothing has happened yet)"))
    return "\n\n".join(p for p in parts if p.strip())


def build_event_messages(session: StorySession, direction: str = "") -> list[dict]:
    sc = session.scenario
    player = _player(session, sc)
    cast = " or ".join(_cast(sc)) or "the other characters"
    what = (f"Write this happening next, in your own words: {direction.strip()}. "
            if direction.strip() else "Write the next event now. ")
    ask = (what + f"One paragraph, two to four sentences, about the world only: what "
           f"happens, what is seen or heard. Write nothing that {player} or {cast} says, "
           f"does, thinks or feels — they react next, not you.")
    return [
        {"role": "system", "content": EVENT_SYSTEM.format(player=player, cast=cast)},
        {"role": "user", "content": _scene_context(session, sc, player) + f"\n\n[{ask}]"},
    ]


def build_draft_messages(session: StorySession, direction: str = "") -> list[dict]:
    sc = session.scenario
    player = _player(session, sc)
    ask = (f"Write {player}'s next input. {player} wants to: {direction.strip()}"
           if direction.strip() else f"Write {player}'s next input.")
    return [
        {"role": "system", "content": DRAFT_SYSTEM.format(player=player)},
        {"role": "user", "content": _scene_context(session, sc, player) + f"\n\n[{ask}]"},
    ]


def clean_piece(text: str, names: list[str]) -> str:
    """Drop a leading speaker label ("Event:", "*Narrator: …*", "Aria:") and wrapping quotes."""
    import re
    t = (text or "").strip()
    # A preamble before the piece itself: "I write: …", "Here is the event: …"
    t = re.sub(r"^(\*?)\s*(?:I write|I'll write|Here(?:'s| is) (?:the |an |a )?(?:next )?"
               r"(?:event|input|draft))\s*:\s*", r"\1", t, flags=re.I)
    for n in names:
        m = re.match(r"^(\*?)\s*" + re.escape(n) + r"\s*:\s*", t, re.I) if n else None
        if m:
            t = m.group(1) + t[m.end():]
            break
    if len(t) > 1 and t[0] == t[-1] == '"' and t.count('"') == 2:
        t = t[1:-1].strip()
    return t
