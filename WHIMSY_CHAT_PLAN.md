# Whimsy chat scenes: narrative_engine plays one-to-one chats as companion does

Status: approved 2026-12-09 (owner)

Whimsy has two ways to play: campaigns, which WHIMSY_PARITY_PLAN.md brought into narrative_engine,
and **chat scenes**: one player character talking with one card, over many sessions, with a
relationship that grows and a memory of earlier conversations. The owner kept chat scenes and put
them in narrative_engine (parity plan D-8, 2026-12-08). This plan adds them to the project API
(`/api/v1/projects/{project}/…`), so the Whimsy frontend (JotunheimPress/whimsy#6) can run chats headlessly,
as it will campaigns. MythWarden doesn't use chats; nothing of its changes.

## Today

- **Companion (the reference, `77cb735`)** runs chats in `main.py` (`create_session` 943, `chat` 1628,
  swipe, edit, delete, truncate, clear, options, narrate 2038, draft 2087, suggest 2114, sweep 1207),
  with:
  - `models/schema.py`: `ChatSession` 437, `ChatMessage` 354 (with `swipes`), `GenerationConfig` 418,
    `Relationship` 28, `CharacterMemory` 384, `MoodState` 411, `SessionOptions`;
  - `services/prompt_builder.py` `build_messages` 1223: twelve system layers, a trailing note,
    `_fit_system` with `SYSTEM_EVICTION` (#88), `REPLY_LENGTHS`;
  - `services/relationship.py`: six axes per (character, persona), the stage ladder, physical tiers,
    milestones, `descriptor` and `boundary_note`;
  - `services/emotion.py` and `services/fortuna.py`: the emotion read after each reply (#117) and the
    intimacy read (#121), Fortuna first with a KoboldCPP fallback;
  - `services/memory.py`: the session's rolling summary, the pairing's long-term memory
    (`fold_into_longterm`, consolidation, review, auto-facts), recall indexes (pairing, story, scene),
    episodic moments;
  - storage: JSON files per user (`sessions/`, `relationships/`, `memories/` with SQLite vector files).
- **narrative_engine today:**
  - campaigns only on the project API (`campaign/api.py`, `campaign/ports.py` `CampaignStore`), on two
    stores (files, Postgres; migrations `campaign/db/migrations/versions/0001`–`0003`);
  - templates (cards) and player characters (personas) in the catalog (`campaign/models.py`
    `Template` 177, `PlayerCharacter` 265), scenarios (companion's presets) at 356;
  - the model client (`services/kobold.py`, chat completions since parity S-2), Muninn `v0.1.0a4`,
    the embedder (`muninn[embed]`, parity S-14), recall over the campaign store (`campaign/recall.py`);
  - the old Rhapsode app's own chat mode (`/api/sessions`, `StoryMode.CHAT` in `main.py` 476–1060,
    `services/emotions.py`, `muninn.relationship`): file sessions outside projects, from before the port.
  - Fortuna: not called (parity D-7). A `fortuna-local` container runs on `ai-net` (port 8009); it has
    no `fortuna` alias, which is the name companion uses.
- **Must not break:** campaigns and Mythwarden's use of them, the Rhapsode story modes and the old
  `/api/sessions` app, both stores and their migrations, the project file (`campaign/projectfile.py`).

## Decisions

- **D-1: The reference is companion at `77cb735`,** as in the parity plan; chat fixes merged later
  in JotunheimPress/whimsy or companion are added under "Decided while building". (Claude)
- **D-2: Behaviour, not files, except three self-contained modules.** `relationship.py`, `emotion.py`
  and `fortuna.py` are copied unchanged but for imports (as parity D-23 did with `scene_habits.py`),
  so later companion fixes port as they are. Muninn's own `relationship` module has drifted from
  companion's and isn't used for chats. Everything else is written onto NE's stores and routes, and
  companion's tests come along, adapted. (Claude)
- **D-3: Chats are a package of their own, `chat/`, beside `campaign/`, with their own store.**
  A chat's messages are edited, deleted, truncated and swiped in place, which doesn't fit the
  campaign event log. Chats reuse the model client, Muninn, the embedder, the tenant, auth and the SSE
  helper, as D-8 of the parity plan expected ("shares only memory and recall"). Cost if wrong: two
  stores to keep in step; no checkpoints or branches for chats (companion has none either).
- **D-4: Three records, on both stores.**
  - a **chat** (companion's session): id, project, `template_id`, `player_id`, optional
    `scenario_id`, title, messages, `memory` (summary, pinned, `last_summarized_index`), `mood`,
    `relationship` (only for a scenario chat), `pending_milestone`, `options`, `revision`;
  - a **pairing** per (template, player character) in a project: the `Relationship` (axes,
    overrides, milestones) and the `CharacterMemory` (facts, long-term summary, `swept_sessions`,
    moments), with a `revision`;
  - **chat recall rows**: like the campaign `recall` table, owned by a pairing or a scenario chat.
  - Postgres: migration `0004_chats` with tables `chats` (the chat as one JSON document), `pairings`
    and `chat_recall`, and a downgrade that drops them. Files: `chats/`, `pairings/`, `chat_recall/`
    under the project's folder.
  - Concurrency: every save names the revision it read, as campaigns do (`RevisionClash`). A finished
    turn that clashes applies only its own message adds and removes onto a fresh read, and stored
    memory always wins: companion #85's `_save_turn`, done with revisions. (Claude)
- **D-5: A chat starts from a template and a player character, as companion's from a card and a
  persona.** A scenario makes it a scenario chat: a relationship of its own seeded from the scenario,
  its own scene recall, the scenario's people, lore and buttons, and no cross-session memory (as
  companion). The card's companion fields (`system_prompt`, `post_history_instructions`,
  `extensions.pantheon.writing`, `power_dynamic`, `social_acceptance`, `character_book` `min_stage`)
  are read from `Template.extra["card"]`, where adventure-pack import already keeps them (parity D-28).
  (Claude)
- **D-6: The routes follow companion's, under `/api/v1/projects/{project}/chats`,** with NE's SSE
  events: `text` for tokens, `done` with companion's fields (`message_id`, `mood`, `valence`,
  `relationship`, `milestones`, `content`/`tidied`, `note`), `error`, and the keep-alive comment.
  `openapi/v1.json` is regenerated. Cost if wrong: Whimsy's chat stream reader changes from
  companion's `token` to `text`, but it then reads campaigns and chats the same way. (Claude)
- **D-7: Fortuna is used for chats, Fortuna first with KoboldCPP as fallback,** as companion: the
  emotion read and the intimacy read are each one call per reply, and the fallback keeps chats
  working when Fortuna is down. `FORTUNA_URL` (empty turns it off) and `EMOTION_ENGINE`,
  `INTIMACY_ENGINE`, `GUARD_ENGINE` (`fortuna` or `kobold`) as in companion. Companion's `compare`
  mode isn't ported: its job (earning Fortuna the default) is done there. `run-podman.sh` sets
  `FORTUNA_URL=http://fortuna-local:8009` when that container exists on `ai-net`, else empty. Parity
  D-7 still holds for campaigns. (Claude)
- **D-8: Companion's per-user memory settings become per-project chat settings**
  (`summarize_after` 24, `keep_recent` 12, `summary_max_tokens` 400, `recall_enabled`,
  `recall_top_k` 4, `story_memory`, `auto_facts_enabled`, `auto_facts_max_new` 3,
  `longterm_consolidate`), one record in the catalog with companion's defaults, read and changed by
  `GET`/`PATCH …/chat-settings`. Why: Whimsy has a project per player (whimsy#5). (Claude)
- **D-9 (its repetition penalties replaced by D-31): The samplers are companion's `GenerationConfig` defaults,** `rep_pen` 1.1 and DRY over the
  whole context included, although parity S-3 moved campaigns off them. Why: parity first; chats in
  companion still use them. Cost if wrong: the prose decay #113 found on long campaigns may show on
  long chats; a later change. (Claude)
- **D-10: The idle sweep is the client's,** as in companion: Whimsy calls `POST …/chats/{id}/sweep`
  after 5 minutes idle. The engine doesn't run timers. (Claude)

## Open questions

- **Q-1 (owner): the intimacy ladder in narrative_engine.** Answered 2026-12-09: behind a per-project
  switch (D-14).

## Steps

Every step's check includes:
- companion's tests named in the step, ported, and the new tests, pass on files and with `NE_PG_LIVE=1`;
- each new rule is broken on purpose once, and a test fails;
- campaign and rhapsode tests pass;
- `openapi/v1.json` is regenerated when routes change.

### Phase 1: chats and their store (PR 1)

### [x] S-1: Chats and pairings are stored on both stores
- Files: `chat/models.py`, `chat/ports.py` (`ChatStore`), `chat/files.py`, `chat/pg.py`,
  `campaign/db/migrations/versions/0004_chats.py`, `campaign/server.py` (`Stores`, `Tenant` gain `chats`).
- Interfaces: `ChatStore.create/load/list/save(chat, expected_revision)/delete`,
  `pairing(template_id, player_id)`, `save_pairing(p, expected_revision)`, `recall_rows/add/drop`
  keyed by owner. Deleting a template deletes its chats and pairings (companion #87).
- Check: a store contract test (`chat/tests/store_contract.py`) runs on both stores; `alembic upgrade
  0004` and `downgrade 0003` on a copy of the test database.
- Needs: nothing.
- Ticket: #82
- Done 2026-12-09: `chat/tests/test_store.py` → 13 contract tests on files; with `NE_PG_LIVE=1` the same plus 2 race tests on Postgres, and `test_pg` upgrades 0003 → 0004 and downgrades back, keeping campaigns; 12 mutants, all caught; full suite 700 passed (files), 758 (`NE_PG_LIVE=1`).

### [x] S-2: Chats can be made, read, edited and cleared through the API
- Files: `chat/api.py`, `chat/service.py`, `main.py` (mount).
- Interfaces: `GET/POST …/chats`, `GET/DELETE …/chats/{id}`, `PATCH …/chats/{id}/options`,
  `PUT/DELETE …/chats/{id}/messages/{mid}`, `POST …/chats/{id}/truncate`, `DELETE …/chats/{id}/messages`,
  `PUT …/chats/{id}/swipe`, `GET/PATCH …/chat-settings`.
- Values: companion's: a greeting by `greeting_index`, else `*{name} looks up as you arrive, ready to
  talk.*`; the greeting can't be deleted; delete and truncate shift `last_summarized_index` and the
  pairing's `swept_sessions` mark, and a cut below the summary resets it; a scenario chat's opening
  (`note_ai` as a pinned fact "Scenario setup, for the story to build toward (never state it
  outright): …", `note_user` as a `system` message). No player character → 409, as companion.
- Check: ported `test_messages.py` and the opening-scene parts of `test_batch1.py`, `test_batch3.py`.
- Needs: S-1.
- Ticket: #83
- Done 2026-12-09: `chat/tests/test_api.py` → 26 passed on files, and again on Postgres (`chat/tests/test_on_pg.py`, `NE_PG_LIVE=1`); 27 mutants, all caught (one after adding the greeting-order case); full suite 726 passed (files), and the 8 new paths are in `openapi/v1.json`.

### Phase 2: the turn (PR 2)

### [x] S-3: The chat prompt is built as companion builds it
- Files: `chat/prompt.py`.
- Values: companion's twelve layers and order, `DEFAULT_ROLEPLAY` and `DEFAULT_STORY` wording, the
  trailing note's order (retake, length or story note, direction at 400 characters, boundary, focus),
  `SYSTEM_EVICTION` (`examples, lore, roster, summary, longterm, pinned, character`; rules, persona,
  control and relationship never cut), `REPLY_LENGTHS` (`short` 110, `paragraph` 200, `two` 340,
  `passage` 600 tokens), `STORY_MAX_TOKENS` 600, the roster at 900 characters.
- Check: ported `test_context_budget.py`, `test_repetition_guards.py` (retake note), the prompt parts of
  `test_batch1.py`–`test_batch3.py`, `test_people.py`, `test_personas.py`.
- Needs: S-2.
- Ticket: #84
- Done 2026-12-09: `chat/tests/test_prompt.py` → 44 passed (pure functions, no store); 40 mutants, all caught (one after adding the case of a person with nothing written about them); full suite passes on files, and the chat suite with `NE_PG_LIVE=1`. `test_personas.py`'s parts are chat creation (S-2); `test_batch2.py`'s prompt parts are the guard and suggestions (S-4, S-5).

### [x] S-4: A chat turn streams, and Another take and Continue work
- Files: `chat/service.py`, `chat/api.py`.
- Interfaces: `POST …/chats/{id}/turn` with `text`, `direction`, `regenerate`, `continue_turn`;
  SSE as D-6.
- Values: `(( … ))` on a last line joins `direction`, a note-only message is a Continue; the memory
  job is aborted at most `MEMORY_MAX_YIELDS` 2 times running; stops `"\n{player}:"`, `"\n{player} —"`;
  the guard when `guard_user` is on; a dropped client cancels the turn unsaved; D-4's save.
- Check: ported `test_chat_stream.py`, `test_memory_yields.py`, the guard parts of `test_batch2.py`.
- Needs: S-3.
- Ticket: #85
- Done 2026-12-09: `chat/tests/test_turn.py` → 28 passed on files and again on Postgres (`test_on_pg.py` now runs it too); 27 mutants, all caught (one after adding a chat deleted while the guard judges); full suite passes, and `POST …/chats/{id}/turn` is in `openapi/v1.json`.

### [x] S-5: The narrator, Write for me and suggestions work in chats
- Interfaces: `POST …/chats/{id}/narrate`, `…/draft`, `…/suggest`.
- Check: ported `test_roleplay_scene.py` and the suggestion parts of `test_batch2.py`.
- Needs: S-4.
- Ticket: #86
- Done 2026-12-09: `chat/tests/test_scene.py` → 35 passed on files and again on Postgres; 37 mutants, all caught (three after adding a story chat's narration cap, the narrator's direction through the route, and a paragraph that is only dialogue); full suite passes, and the three routes are in `openapi/v1.json`.

### Phase 3: the relationship (PR 3)

### [x] S-6: The relationship grows from each reply, with mood, milestones and moments
- Files: `chat/relationship.py` (D-2), `chat/emotion.py`, `chat/service.py`.
- Interfaces: `GET/PUT …/pairings/{template_id}/{player_id}` (the relationship, its `power_dynamic`
  and `social_acceptance` overrides, the long-term memory read-only until S-9).
- Values: companion's `relationship.py` constants unchanged; mood EMA `a` 0.35 on non-neutral
  feelings; no relationship move, emotion read or moment on Another take; a scenario chat moves its
  own relationship and records no moment.
- Also: `chat-settings` `intimacy` (D-14), off by default; off, no physical tiers in the prompt and no
  `physical_willingness` move.
- Check: ported `test_relationship_engine.py` (its snapshot), `test_relationship_feel.py`,
  `test_relationship_grounding.py`.
- Needs: S-4.
- Ticket: #87
- Done 2026-12-10: `chat/tests/test_relationship.py` → 27 passed on files and again on Postgres (companion's snapshot unchanged, its feel and grounding tests, milestones, the switch, the pairing routes); 34 mutants, all caught (three after adding a read that raises, a milestone reached meanwhile and the stage gating lore in a turn; one more was equivalent and dropped); full suite passes; the pairing routes are in `openapi/v1.json`. Companion's "the modal removes moments" test waits for the memory editor (S-9).

### [x] S-7: The emotion and intimacy reads ask Fortuna first
- Files: `chat/fortuna.py` (D-2), `chat/emotion.py`, `chat/relationship.py`, `run-podman.sh`, `Containerfile`.
- Values: D-7; Fortuna `TIMEOUT_S` 12, `BACKOFF_S` 60, `TOUCH_MIN_P` 0.5; the intimacy read only when
  the tier is at least 1 and valence at least 0, and never with `intimacy` off (D-14).
- Check: ported `test_emotion_fortuna.py`, `test_intimacy_fortuna.py`, `test_guard_fortuna.py`; with
  Fortuna stopped, a turn still finishes and logs the fallback.
- Needs: S-6.
- Ticket: #88
- Done 2026-12-10: `chat/tests/test_fortuna.py` → 43 passed on files and again on Postgres (companion's three Fortuna suites; a turn with Fortuna answering each read, and with it stopped: the turn finishes on the model and logs `[guard]`/`[emotion] Fortuna unavailable`); 14 mutants, all caught (one after pinning the control verbs; two more were equivalent or a config line, checked by hand: `run-podman.sh`'s detection finds `fortuna-local` on `ai-net` here); full suite passes. The service wasn't restarted.

### Phase 4: memory and recall (PR 4)

### [x] S-8: A chat keeps a rolling summary, and the memory editor can't overwrite a newer one
- Files: `chat/memory.py`, `chat/jobs.py` (or `campaign/jobs.py` made general).
- Interfaces: `GET/PUT …/chats/{id}/memory` and `PUT …/pairings/{t}/{p}/memory` with `base`; 409
  `SUMMARY_MOVED` when the summary changed meanwhile (companion #85).
- Values: D-8's settings; `muninn.rolling.fold` in passes (`muninn.fold.drive`), one job per chat.
- Check: ported `test_memory_modal.py`, `test_fold_drive.py`, `test_fold_merge.py`,
  `test_summary_stand_line.py`, `test_memory_checks.py`.
- Needs: S-4.
- Ticket: #89
- Done 2026-12-10: `chat/tests/test_memory.py` → 31 passed on files and again on Postgres (companion's stand-line, fold-drive and memory-checks summary tests, the memory step of its chat-stream and memory-yield tests, and its memory-modal tests through the routes); 33 mutants, all caught (four after adding tests: a deleted chat's job fails quietly, a job with nothing to fold saves nothing, a clash while it writes is read again, an editor save without `base` keeps a fact's origin; one more was equivalent and dropped; three that hung the tests now fail them, with a 5 s wait); full suite passes, the campaign suite too on Postgres (`campaign/jobs.py` changed). `test_fold_merge.py` is the long-term fold's, so it comes with S-9.

### [x] S-9: What the character remembers carries into the next chat
- Interfaces: `POST …/chats/{id}/sweep` (D-10).
- Values: companion's `LONGTERM_KEEP_BULLETS` 16, `LONGTERM_MAX_FACTS` 40 (auto facts evicted first,
  200 characters each), duplicates over cosine 0.86, `LONGTERM_BUDGET_CHARS` 2400,
  `LONGTERM_SUMMARY_SHARE` 0.6, the review on the sweep only, `swept_sessions` idempotence, the
  pairing's fold under its own lock; none of this for a scenario chat.
- Check: ported `test_longterm_consolidation.py`, `test_story_memory.py`.
- Needs: S-8.
- Ticket: #90
- Done 2026-12-10: `chat/tests/test_longterm.py` → 36 passed on files and again on Postgres (companion's consolidation tests, the long-term ones of its memory-checks and fold-drive tests without the index, its fold-merge tests, and the job, the sweep route and the prompt block); 35 mutants, all caught (seven after adding tests: one extraction read per piece, one copy of a fact, the fact cap per fold, no review call for one bullet, none after a turn, a review alone stored, the auto-facts switch with new facts; four more were equivalent and dropped, two of them only for now: the evicted bullets and the facts' list are S-10's index's); full suite passes. `test_story_memory.py` moved to S-10 (D-26).

### [x] S-10: Chats recall earlier moments and find lore by meaning
- Files: `chat/recall.py` (over `ChatStore` recall rows, with parity D-20's gate).
- Values: companion's and Muninn's: top-k 4, `MIN_SCORE` 0.45, `MIN_MARGIN` 0.10, `MIN_INDEX` 3,
  `MIN_QUERY_WORDS` 3, `MAX_CHARS` 240, `MAX_VECTORS` 2000; story recall top-k 2, 8 entries, 0.55;
  `RECALL_RESERVE_CHARS` 600, `SCENE_RECALL_CHARS` 900; user turns, facts and evicted bullets indexed.
- Check: ported `test_recall_store.py`, `test_lore_recall.py`, `test_story_memory.py` (from S-9, D-26).
- Needs: S-9.
- Ticket: #91
- Done 2026-12-10: `chat/tests/test_recall.py` → 60 passed on files and again on Postgres (companion's story-memory tests, its lore-recall tests through a turn, the narrator, Write for me and suggestions, and the parts of its recall-store tests that aren't about index files; recall in a turn's prompt for a pairing and a scenario chat, with the shared budget); 54 mutants, all caught (twelve after adding tests, among them: a gated lore entry can't take an open one's room, a second fold indexes only new turns, both recall budgets, the job's facts and evicted bullets; four more were equivalent and dropped); full suite passes. Companion's tests of `.npz`/`.db` index files and of deleting cards, personas and scenarios have no counterpart: the rows go with their owner (S-1).

### Phase 5: files (PR 5)

### [x] S-11: The project file is a clean start: default relationships travel, history doesn't
- Files: `campaign/projectfile.py`, `chat/models.py` (`RelationshipDefault`, `Pairing.default`), `chat/service.py`
  and `chat/api.py` (`PUT`/`DELETE …/pairings/{template_id}/{player_id}/default`).
- Values: the owner's call (2026-12-10), replacing "chats and pairings travel": the file carries the catalog,
  the chat settings and each pairing's default relationship, and **no history**: no campaigns, chats,
  memories, moved relationships or recall rows. A pairing it brings starts at its default; one the project
  has saved is left alone. History moves with a backup and restore of its own (#99). D-30.
- Check: export, import into an empty project on the other store: the defaults and settings equal, each
  pairing at its default with nothing remembered, no chats.
- Needs: S-10.
- Ticket: #92
- Done 2026-12-10: `chat/tests/test_projectfile.py` → 10 passed on files and again on Postgres (11 with `NE_PG_LIVE=1`): defaults and settings go out and nothing that happened does (no chats, memory, moved relationship, milestones or recall rows; a pairing without a default isn't sent); a brought pairing plays on from its default; a pairing the project has is left alone, one never saved there or deleted comes in; a dry run writes nothing; a failed write removes what it added; damaged defaults are refused; files → an empty project on Postgres → files, a clean start each time. `test_relationship.Defaults` (6): a default applies at once while the pairing has no chat (a scenario chat doesn't count) and remembers nothing, is only kept after that, clears back to zero, and is checked (404, 422, nothing saved for an unknown id). `campaign/tests/test_projectfile.py`: campaigns stay behind, and a v1 file's are counted as left out without being read. The store contract gained 3 tests (`pairings`, `restore_pairing`, `delete_pairing`). 32 mutants, all caught (two after adding tests: the format version, nothing saved for an unknown template; one more was redundant code, removed); full suite passes, on Postgres too; `openapi/v1.json` regenerated (the default routes).

### Phase 6: verify (no PR of its own)

### [x] S-12: Side by side on a real chat (GPU, and changes the running service: ask first)
- What: one of the owner's companion chats (Q-2, asked when reached), about 10 turns played on
  companion and here with the same script; then a rebuild of the running container with migration
  0004, and Mythwarden's `checks/play.mjs all`.
- To undo: the previous image, then `alembic downgrade 0003`.
- Check: the replies read as well here, side by side; the relationship moves alike over the same
  turns; Mythwarden's checks pass.
- Needs: S-11.
- Ticket: #93
- Side by side, 2026-12-10 (owner's OK; cydonia-24b q4_k_m; Fortuna first on both sides). Q-2: the owner's
  only companion chat with turns was set aside, because its card is sexual and its persona is 17; Lola's and
  The first pick's cards no longer exist. The owner chose **Vivienne Halden with Rowan**: a 10-turn family script
  (home for the holidays, the raven, the Covenant), written for the run. The card, persona and script are the
  owner's world, so they stay in the git-ignored `eval/chat/results/`. This engine played it in an image
  built from master f2a7450 (`eval/chat/run.py`, host network, the embedder in), and companion in its venv
  with a throwaway library (`eval/chat/companion_side.py`); `eval/chat/compare.py` put them side by side.

  | | narrative_engine | companion |
  |---|---|---|
  | errors | 0/10 | 0/10 |
  | turns tidied by the guard | 0 | 0 |
  | median first token | 1.8 s | 1.4 s |
  | median turn | 13.4 s | 16.6 s |
  | median reply | 92 words | 139 words |
  | relationship at the end | affection 10, trust 7; Stranger | affection 22, trust 15; Acquaintance |

  - Read side by side, the replies read as well here: the same Vivienne (guarded scholar, then protective),
    the same family lore (its founders, its pact, its omens), no lines written for Rowan. Both
    misspell her "Vivenne", and both slip into Rowan's first person once or twice ("my words"), from the
    persona's writing style. No reply here reached the 220-token cap; companion's are longer on most turns,
    by the model's own choice on one sample each.
  - **The relationship moves alike over the same turns.** Where both read the same feeling, the axes moved
    by the same amounts; each run's feelings put through this engine's `relationship.update` give that
    run's axes exactly (largest difference 0.0000). The end differs because the replies did: on turns 4–7
    Vivienne here was afraid for him, and Fortuna read fear, fear, realization, realization; companion's
    Vivienne was keen, then proud, read curiosity, curiosity, caring, pride. Both reads fit their text.
  - Found on the way: six chat tests assumed the venv's missing embedder and failed in the image (the real
    one answers, so a "no embedder" test found lore and the fact dedupe merged by meaning). The chat test
    package now turns the embedder off; tests that need one turn it on (`chat/tests/__init__.py`). Two campaign
    tests fail in the image only because it doesn't ship `openapi/v1.json` or the example world, as before.
  - Found on the way, not this engine's: the shared `postgres` container (database `jotunheim`) had been down
    since 13:00 UTC: a backend died of a bus error (signal 7, usually its 256 MB `/dev/shm` running out) and
    the on-failure restart didn't bring it back, so this engine answered 503. Started again with the owner's
    OK (`podman start postgres`), clean recovery, settings unchanged.
  - Running service, 2026-12-10 (owner's OK): the running image is kept as `localhost/narrative_engine:pre-chat-12`;
    `localhost/narrative_engine:latest` is the image built from master f2a7450 (Muninn from `../muninn`,
    v0.1.0a5, as D-13 of the parity plan describes), and `run-podman.sh` recreated the `narrative_engine`
    container on it. Its start migrated the schema from 0003 to 0004 (`chats`, `pairings`, `chat_recall`); the
    campaign and chat routes answer. To undo: `alembic downgrade 0003` with the new image, then run
    `pre-chat-12`.
- Done 2026-12-10: side by side as above, the replies read as well here and the relationship moves alike;
  `spike/signed-in.sh ../checks/play.mjs https://<host>:8443 all` in Mythwarden → PASS (86 ok, no FAIL;
  `turns` not run: `all` leaves it out).

## Likely failures

1. **Fortuna isn't reachable from the container** (no `fortuna` alias; `fortuna-local` can stop) →
   the fallback answers and the turn finishes → S-7's check with Fortuna stopped.
2. **Two turns or a turn and the memory job race on one chat or pairing** → D-4's revisions, the turn
   keeps its own adds, stored memory wins → S-4 and S-8 (ported `test_chat_stream.py`).
3. **A card imported before parity D-28 has no `extra["card"]`** → the chat uses defaults
   (`DEFAULT_ROLEPLAY`, no reply length, power and social 0 and 50) → a test in S-3.
4. **The embedder is slow on CPU for chats too** (an index per pairing) → indexing runs in the memory
   job, never in the turn → S-10 measures one turn's indexing.
5. **The migration on the live database** → 0004 only adds tables; downgrade drops them → S-1's check
   and S-12's undo.

## Not doing

- Group chats (companion has none).
- Moving companion's chats and memories into NE (whimsy#7).
- The Whimsy chat UI (whimsy#6).
- Changing or removing the old Rhapsode `/api/sessions` chat mode.
- Fortuna's `compare` mode (D-7).
- Checkpoints and branches for chats (D-3).
- Moving a project's history between installs: a backup and restore of its own (#99, D-30).

## Decided while building

- **D-11: The chat routes join campaign/api.py's router (`chat.api.add_routes`)** instead of a router mounted in `main.py`, so they share its tenant, problem responses and committed spec; `main.py` is unchanged. A missing player character answers 409 with its own problem type, `no-player`, since the `revision-clash` one says "The campaign moved on". Without `player_id`, the project's only player character is used: NE has no "active persona". (Claude)
- **D-12: A new chat's `guard_user` comes from the player character's `guard`, as companion's from the persona's, but NE's default for that field is on** (for campaigns), where companion's is off. A player character made in NE therefore starts chats with the guard on: one more model call a turn (S-4). Cost if wrong: one `PATCH …/options`, or a different default for chats only. (Claude)
- **D-13: `relationship.py` and `fortuna.py` came over in S-2,** because a scenario chat's relationship is seeded by the ladder's model (`from_preset`, here `service._preset_relationship` from the scenario's kept preset fields). `fortuna.py` writes compare logs with `campaign.files.append_lines` (the same function as companion's `services/atomic.py`); nothing calls Fortuna until S-7. The chat settings (D-8) are a catalog collection, `chat_settings` (a `records` kind on Postgres, a folder on files). (Claude)
- **D-14: The physical side of the relationship is behind a per-project switch, `chat-settings` `intimacy`,
  off by default** (Q-1, owner, 2026-12-09). Whimsy turns it on for its projects; Mythwarden and any other
  project never see it. Off: the descriptor and the boundary note leave out the physical tiers and acts,
  `physical_willingness` doesn't move, no intimacy read is made and no physical milestone fires; the
  emotional axes, stages and mood work as with it on. On: companion's behaviour unchanged (D-2). S-6 adds
  the setting and the "off" wording, S-7 the read. Cost: one setting for Whimsy to set when it makes a
  project. (owner)
- **D-15: The prompt reads a `Card`, built by `chat.prompt.card_view(template, scenario)`,** in place of
  companion's unsaved card copies (`with_scenario_lore`, `with_scenario_people`, `with_people`): the
  scenario's lore after the card's, its people first and winning on a name (up to 40), and one lore
  entry per person with something written about them. The template and scenario are never changed, and
  `Template.people`'s cap of 20 doesn't apply to the joined list. The narrator, drafts and suggestions
  (S-5) read the same `Card`. (Claude)
- **D-16: Lore is scanned over the last 4 messages always:** NE's card import keeps no book `scan_depth`
  (companion's default is 4, and cards rarely set it). A lore entry's `min_stage` is read from its
  `extensions`, where the import puts it. "About {user}" and the control note are `campaign.player`'s,
  which are companion's word for word. (Claude)
- **D-17: A turn in S-4 sends no relationship descriptor, boundary note, long-term memory or recall,
  and moves no mood:** those come with S-6, S-9 and S-10, which fill the notes `build_messages` already
  takes. The stage still gates lore. Between the Phase 2 and Phase 3 PRs, a chat on master plays
  without them; nothing calls chats yet (whimsy#6). (Claude)
- **D-18: Where the turn differs from companion's, on purpose:** an empty message (no text, not
  Continue or Another take) is refused with 400 before the stream, where companion saved an empty user
  turn (its page never sends one); an empty reply is an `error` and nothing is saved, where companion
  saved it; a chat deleted while its reply streamed gets an `error` and stays deleted, where companion's
  save made it again; `done` also carries the chat's `revision`. Companion's `disable_thinking`
  (`/no_think`) isn't ported: NE has no such setting, and campaigns don't use it. The turn steps aside
  the same `MemoryJobs` campaigns use, so the chat memory job (S-8) registers there. (Claude)
- **D-19: The narrator, Write for me and suggestions are companion's prompts, ported into `chat/prompt.py`,**
  not the campaign's `campaign/assist.py`, which writes from a campaign's state and the player's view of it
  (D-2: behaviour). `clean_piece`, `split_ooc`, the secrets note and the guard are the campaign's, which are
  companion's word for word. A narration is saved through `service.change` (a fresh read, at its revision),
  and `replace` pops only the narration it re-rolled, if that is still the last message; its `done` carries
  the saved `text` and the chat's `revision`. Side characters are read fresh after the stream, as the guard
  option is. A narration starts the memory job, as a turn does (S-8). (Claude)
- **Open for whimsy#6: the chat's scene buttons.** Companion's chat lists them (built-in, then the card's
  `extensions.pantheon.scene_beats`, then the scenario's; "Someone arrives" hidden with side characters
  off). No step serves them yet; the campaign view's `beats` is the model to follow when the frontend
  needs them. (Claude)
- **D-20: A turn's relationship step is `chat/bond.py`,** so `relationship.py` and `emotion.py` stay
  companion's word for word (D-2; `emotion.py` came over whole, its Fortuna path included, which stays
  unused until S-7 sets `FORTUNA_URL`). With `intimacy` off (D-14):
  - the descriptor is companion's with its physical clause and the consent sentence after it cut out
    (a wording change in `relationship.py` that breaks the cut raises rather than sending half of it);
  - there is no boundary note;
  - `physical_willingness` is put back after `update`, either way;
  - `first_kiss` and `first_intimacy` don't fire, but stay unrecorded so they can fire once it is on;
  - summaries (`done`, a scenario chat's `relationship_summary`, the pairing view) leave out
    `physical_willingness`, `physical_tier` and `physical_tier_label`.
  The stages' hints are unchanged ("Intimate" still says "physically at ease"): D-14 keeps stages as
  they are. (Claude)
- **D-21: A turn saves the pairing after the chat, onto a fresh read:** the turn's axes, the overrides as
  stored (a `PUT` made while the reply streamed stays), the milestones of both, and only the turn's own
  change to the moments (companion's rule). If the chat was deleted meanwhile, the relationship doesn't
  move. Companion wrote the relationship it read, whole. (Claude)
- **D-22: The pairing routes check that the template and the player character exist** (404), where
  companion's made a relationship for any pair of ids; `PUT` bounds power to -100..100 and social to
  0..100 (422) and answers with the whole pairing view, as `GET` does. The card's own power and social
  are read from `extra["card"]`, or from `extra["card"]["unmapped"]`, where the import puts a companion
  card's top-level fields; out of range is clamped, not a number is ignored. (Claude)
- **D-23: The chat guard asks Fortuna first too (`chat/guard.py`, companion's `services/guard.py`),** over
  `campaign.guard`'s candidates, model prompt and removal; campaigns keep judging with the model only
  (parity D-7), and a test says so. Companion's `compare` mode stays inside the three modules copied whole
  (D-2), untouched and undocumented; the guard's isn't ported and reads as `fortuna` (D-7). The image sets
  `FORTUNA_URL` empty, so a container started without `run-podman.sh` never looks up `fortuna:8009`;
  `compose.yaml` passes it through from the environment. A turn's reads run guard, then emotion, then
  intimacy: when Fortuna is stopped the first one waits for it, logs the fallback, and the back-off
  (60 s) spares the rest. (Claude)
- **D-24: The chat memory job runs in the shared `MemoryJobs`,** through a general `run(key, model, work)` beside
  the campaign fold (key `{project}:chat:{chat_id}`): one job per chat at a time, any chat or campaign turn makes
  it step aside (`MAX_YIELDS` 2), and it stores nothing when it does. It starts after a turn and after a
  narration, as companion's. In S-8 it only writes the summary; the long-term fold (S-9) and a scenario chat's
  own recall (S-10) join it. Its write is onto a fresh read at that read's revision, retried on a clash with the
  same checks (summary and index unmoved, folded turns unchanged). (Claude)
- **D-25: The memory editor's two routes are companion's handlers, not its page's combined save:**
  `PUT …/chats/{id}/memory` (pinned, summary) and `PUT …/pairings/{t}/{p}/memory` (facts, history, moments),
  each with its own `base`; a summary written since the editor loaded answers 409 with a new problem type,
  `summary-moved` (detail: companion's "… Save again to keep your text, or Cancel to keep the new one."). A
  field sent as `null` is left alone, where companion's chat handler cleared the summary. Edited facts aren't
  re-indexed for recall on every save that sends `facts` (S-10). (Claude)
- **D-26: Story memory (episodes and world lines) comes with S-10, not S-9:** it writes into a recall
  index of its own, and S-10 makes the chat's recall rows. S-9 folds the summary and facts only; the
  fold's evicted bullets and new facts are kept in its working state for S-10 to index. (Claude)
- **D-27: The long-term fold runs inside the chat's memory job, under the pairing's lock** (one per
  `{project}:{template}__{player}`, taken after the chat's job lock), and stores by merging onto a fresh
  read (companion's `_store_fold`): facts it added or evicted by id, the history and review mark only if
  nobody edited them meanwhile, marks by max. The sweep returns `{ok, swept, reviewed, reason?}`; a sweep
  that fails says `ok: false` rather than 500. (Claude)
- **D-28: Recall rows per owner and kind:** a pairing's and a scenario chat's `turn` (the player's turns; for a
  pairing also its facts and evicted bullets) and `story` (episodes, world lines) indexes, and a per-chat `lore`
  vector cache (companion's was per card and scenario: a chat re-embeds its lore once, and the cache goes with
  the chat). Clearing a scenario chat, or cutting into its summary, drops its `turn` and `story` rows, not its
  lore cache. The gate and eviction are Muninn's, written out in `chat/recall.py`: the pinned Muninn
  (v0.1.0a4) has the gate only inside its file-based `index_search`. (Claude)
- **D-29: A fold's recall entries are written after the fold is stored,** where companion wrote them inside the
  fold: a sweep that yields during its review stores nothing, and would have indexed its turns twice on the
  next run. The story's episode call is made only with `story_memory` on and an embedder there: without one
  nothing could be indexed, so the call would be wasted. (Claude)
- **D-30: The project file is a clean start, not a backup** (owner, 2026-12-10). It carries templates, player
  characters, worlds, scenarios, the chat settings and, per pairing, a **default relationship**
  (`Pairing.default`, a `RelationshipDefault`: the six axes and the power and social overrides). Rowan
  Halden's family starts close; Hermione and Ron start over. Nothing that happened travels: no campaigns,
  chats, memories, moved relationships, milestones or recall rows. This reverses the campaign half of parity
  D-29: a v1 file still imports, its campaigns counted as `left_out` and never read; `snapshot` and
  `CampaignStore.restore` stay for the backup and restore (#99), which is how history will move.
  - A default is set per pairing (one template, one player character), through `PUT`/`DELETE
    …/pairings/{template_id}/{player_id}/default`. It applies to the relationship at once while the pairing
    has no history: no chat (a scenario chat has its own relationship, so it doesn't count) and nothing
    remembered. After that it is only kept, for the file. A pairing with no default isn't sent, and starts at
    zero as before. (owner: per pairing)
  - On import, a pairing the project has saved is **left alone** (owner); one it hasn't is stored at its
    default, revision 1, remembering nothing.
  - Format v2: `pairings/<template_id>__<player_id>.json` (a `PairingDefault`) and `chat_settings/chat.json`.
    An older engine refuses it as "made by a newer version". The settings go too, because a project played
    with `intimacy` on would otherwise start elsewhere with it off; like every record, they're skipped when
    the project has its own.
  - Cost if wrong: a moved project starts over, by design; anyone wanting their chats elsewhere waits for #99.
    Whimsy's own library export (companion #134) carries chats and memories, so the two differ on purpose.
- **D-31: A chat's turn gets what campaigns' turns have learned since** (owner, 2026-12-28: chats should play as well
  as campaigns). This is the "later change" D-9 left open, and replaces D-9 for the repetition penalties:
  - **Samplers:** the campaign's `TURN_REP_PEN` 1.0, DRY on repeats of 3 or more over the last 2048 tokens of story, and
    speaker and people's names as breakers. Companion's 1.1 and whole-context DRY are what wore the articles out of long
    campaigns. A chat saved before still holds its old values; they are ignored. Temperature, top_p, top_k and min_p
    were already the same.
  - **Prompt order:** the relationship note, lore, long-term memory and recall change every turn, so they moved from the
    first message to just before the player's newest one (`PER_TURN`), as `stable_first` does in campaigns. Everything
    before them can be reused by KoboldCPP. What gets cut when the window is small, and in what order, is unchanged.
  - **Clean-up:** another turn the model writes after its own is cut, a leading "Mira:" goes, and a reply near its token
    cap ends at its last whole sentence. A shorter one keeps its ending ("~", an emoji).
  - **One retry:** an empty reply, or one that replays an earlier one, is written once more, with the campaign's `retry`
    event. A worn line or two is only cut. `done.content` is now sent whenever the saved text isn't what streamed;
    `tidied` still means the guard.
  - **`options.reply_length`** (`short`, `paragraph`, `two`, `passage`, or "" for the card's own), as campaigns have. With neither set, a
    chat-style reply is asked for about 120 words: without that, 6 of 10 ran into the 220-token cap.
  - **Openings** (`opening_note`): the penalties leave names alone, so all 20 replies of a test chat opened "*Vivienne's …".
    When either of the last two began with the character's name, or both with the same word, the prompt asks for another
    opening.
  - **A finished reply isn't resumed** (`services/kobold.py`, campaigns too): KoboldCPP says "length" for a stop sequence as
    well, and a reply ending "….*" wasn't seen as finished, so it was sent back three times (82 s for one turn).
  - Not brought over: what needs a campaign's world state (cast, scene, timeline, storyteller, saves), and D-3 stands.
  - **Measured** (2026-12-28, Cydonia 24B, one 20-turn chat, one run a side): replies 156 → 84 words on average and no longer
    growing (85 to 270 before, 59 to 107 after); at the token cap 10 → 0; articles 4.6% → 6.7% of words; opening on the name
    0 → 7 of 20 (20 without the note). First word on undisturbed turns about 1.4 → 2.7 s: the per-turn notes are read again
    each turn, but the whole chat no longer is (up to 14 s before). Later turns shared the GPU and aren't timed.
  Cost if wrong: the notes sit nearer the end of the prompt, so the model may lean on them more. (Claude)
