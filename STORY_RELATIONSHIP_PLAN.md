# Rhapsode — character / persona / relationship integration plan

**Goal:** bring the companion's **character cards, personas, relationship presets, and multi-axis
relationship system** into Rhapsode so RPG characters and scenarios **evolve with relational tension**
between the player's persona and the NPCs — the "Perchance RPG" feel. Companion stays a 1:1 personal
assistant; **this relational work lives only in Rhapsode.** (See global memory
`apps-direction-companion-vs-storymaker`.)

## Why / the gap
The current story/RPG interaction is comparatively static: NPCs have a `personality` string but no
evolving state, so the back-and-forth doesn't build or shift tension based on where the
persona↔character relationship actually is. The companion already solved this.

## Source (companion) → target (Rhapsode)
- `Persona` (the `{{user}}` card) → the **player's persona** (richer than the current `is_player` Character).
- `Relationship` (axes **affection / trust / attraction / tension**, stages, intimacy/consent,
  milestones) + `services/relationship.py` (`update` / `descriptor` / `escalate` / stages) → per
  **(NPC character × persona)**.
- `RelationshipPreset` → seeds a scenario's **starting** relationship/tension per character.
- `services/card_io.py` (V2/V3 PNG/JSON) → optional: import companion character cards as NPCs.
- `prompt_builder` wiring: inject each on-scene NPC's relationship **descriptor**; classify the turn's
  emotion/valence and evolve the relationship each turn.

## Current Rhapsode (what exists)
`Character{name, personality, is_player}` · `Scenario{world, characters, narrator}` · `RPGStats` ·
modes story/adventure/rpg/chat · chat-API `prompt_builder` (per-mode system + history) · **no
relationship logic**.

## Phases
1. ✅ **Models + engine port (done).** `Persona`, `Relationship`, `RelationshipPreset` in `schema.py`;
   `services/relationship.py` + `services/emotions.py` ported. `StorySession` stores `persona` +
   session-scoped `relationships{npc_id → Relationship}`. Verified serialize + evolve.
2. ✅ **Prompt wiring + evolution (done).** `prompt_builder.build_messages` injects each on-scene NPC's
   `descriptor` into the system turn (`relationship_block` + `active_npc_ids`, scoped to NPCs in play);
   `main.generate` lazily inits relationships, then after each reply classifies the emotion and
   `relationship.update()`s the active NPCs (tension rises on friction, eases on positive) — reported in
   the SSE `done.relationships` and persisted. Anti-repetition/advance-beat nudge added to prose rules;
   player-name stop-sequences already present. Verified live end-to-end.
   *Deferred within this phase:* `classify_activity`/`escalate` (physical escalation). Milestone beats
   and per-NPC emotion reads have since shipped (see CLAUDE.md, "Memory: Muninn").
3. ✅ **Scenario seeding (done).** `Character.seed_relationship` (a `RelationshipPreset`) sets an NPC's
   starting state; `_ensure_relationships` seeds via `relationship.from_preset` at session create + first
   turn. Verified live: an NPC can start hostile (tension 70 → "Strained") and de-escalate through play.
   ◻ **Remaining sub-item:** import companion V2/V3 character cards as NPCs via a ported `card_io`
   (needs Pillow) — a convenience, tracked separately.
4. ✅ **UI — relationship strip (done).** Per-NPC card (name + stage, "Strained" flagged red) with live
   **affection / trust / attraction / tension** bars in `#relationship-strip`; loads on session open via
   `GET /api/sessions/{id}/relationships` and updates each turn from the SSE `done.relationships`.
   ◻ **Remaining:** a scenario-editor control to author each NPC's `seed_relationship` (currently
   API/JSON only); optional persona editor.
5. ✅ **Memory (done).** `MemoryState` + `services/memory.py` fold older turns into a rolling summary
   (SUMMARIZE_AFTER=24, KEEP_RECENT=12) after each turn; injected as "STORY SO FAR" with a stay-consistent
   directive, and history is sliced past the fold so nothing is duplicated. Fixed native `max_length`
   (KoboldCPP `/api/v1/generate` ignores `max_tokens`) so the summary + classifier calls are bounded.
   ◻ Remaining polish: deferred engine bits (milestone beats, physical escalation, per-NPC emotion reads),
   seed-editor UI, companion card import.

## Open design decisions
- **Relationship scope:** ✅ **DECIDED — session-scoped.** Relationships live in `StorySession`, evolve
  within one adventure, and start from the scenario/preset seed. (Not persisted across adventures.)
- **Many NPCs:** only inject descriptors for characters that appear in recent turns (scan, like the
  lorebook) to bound prompt size.
- **Reuse vs fork:** ~~copy + adapt~~ **superseded:** the engine and models are now shared through
  Muninn (`../muninn`, see `../companion/MEMORY_CORE_PLAN.md`), because the copy drifted (it missed
  Pantheon's boundary-wording fix). Originally: copy + adapt companion's `relationship.py` (shared structure), keeping the two apps
  independent — no shared package yet.

## First step
Phase 1: land the models + `relationship.py` port behind the existing modes (no behavior change until
Phase 2 wires it into prompts), verify it loads/serializes in a session. Then Phase 2 is where the
tension starts actually showing up in play.
