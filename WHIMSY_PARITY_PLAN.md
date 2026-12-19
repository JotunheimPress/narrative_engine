# Whimsy parity: narrative_engine plays campaigns as well as companion does

Status: approved 2026-12-08 (owner)

The new Whimsy (JotunheimPress/whimsy, forked from El-Iguana/companion at `77cb735`, planned for public
release) becomes a frontend with no game data of its own. It uses narrative_engine headlessly for
worlds, scenarios, player characters, campaigns, turns, memory, recall, saves and exports, and
npc_maker for the character library (whimsy#1). Mythwarden uses the same engine. Companion is the
feature guide: until narrative_engine plays a campaign at least as well as companion does, the switch
is a step back (whimsy#3).

narrative_engine got companion's roleplay code once, at `857c994` (2026-11-11, CAMPAIGN_PORT_PLAN.md).
Companion then merged 70 feature and fix PRs. This plan brings over the ones that are engine work,
adds what the Whimsy UI needs from the API, and leaves chat scenes to a plan of their own (D-8).

## Today

- **The audit** (2026-12-08) sorted all 70 PRs (`git log 857c994..77cb735` in companion) and 4 open
  companion issues:
  - **already here, 13:** #50, #53, #55, #56, #57, #60, #66, #84, #148, and parts of #58, #111, #114, #160.
    The port started from `5ecfd6c`, and NE fixed some of these first (#13, #15, #17, #18).
  - **to bring over, about 45:** listed by step below.
  - **npc_maker's, 10:** Create with AI (#67–#73), portraits (#106), the Cast screen (#91 UI).
  - **UI only, 4:** #59, #107, #161, and #91's filters.
  - **chat scenes only, 5:** #85, #87 (chat part), #88, #117, #121. These go to the chat scenes plan (D-8).
- **Foundations behind companion:**
  - Muninn is pinned at `0b61f3d`, from before 0.1 (`Containerfile` `MUNINN_REF`); companion is tested on `v0.1.0a4`.
  - Helper calls go through a hand-written ChatML prompt (`services/kobold.py` `generate_answer_full`); companion moved them to `/v1/chat/completions` (#95).
  - The narrator's samplers (`service.NARRATION_PARAMS`) keep `rep_pen` 1.1 and DRY over the whole context, which companion's #113 found makes prose decay on long campaigns.
- **No recall at all** (companion #98, #99, #133, #89): no embedder in the image, no index store.
- **Memory:**
  - only the 3 most involved witnesses of each fold get notes (`memory.MEMBERS_PER_FOLD`);
  - the summary is rewritten whole each fold;
  - there's no summary history and no rebuild.
- **Prompt layout:** `narrator.compile_turn` and `compile_core` put scene, place, date and lore before the turns, so KoboldCPP re-reads almost the whole prompt every turn (companion #122, #123, #155).
- **Ties:** once the extraction writes a feeling, it overwrites `edge.note`, and `_ties` never shows `relation`, so a seeded tie such as "mother" drops out of the prompt after the first feeling.
- **Must not break:**
  - Mythwarden's use (drafts, GM narration, held NPCs, the core AI, assist, recap: MYTHWARDEN_GM_PLAN.md);
  - the Rhapsode story modes in this repo (`rhapsode/`);
  - the file and Postgres stores and their migrations (`campaign/db/migrations`).

## Decisions

- **D-1: The reference is companion at `77cb735`.** Whimsy fixes merged after it (in JotunheimPress/whimsy or companion) are added to this plan as they land: a row under "Decided while building" and a step, or a note that they're UI only. Why: the target keeps moving until cutover (whimsy#10). (Claude)
- **D-2: Bring over behaviour, not files.** Each step ports the companion PRs it names onto NE's own modules and stores, with companion's values (caps, thresholds, prompt wording) unless the step says otherwise. Each step also ports those PRs' tests, adapted. Why: NE has diverged (Postgres, drafts, GM controls); a copied file would undo that. Cost: slower than cherry-picks.
- **D-3: One phase per PR, in the order below.** Foundations come first, because nearly every later step depends on the Muninn pin, the model client and the prompt layout. Each phase is merged before the next starts. (Claude)
- **D-4: Muninn moves to `v0.1.0a4`,** the version companion is tested on, not `v0.1.0a5` (which adds memory lanes). Why: parity first; lanes are a later choice. (Claude)
- **D-5: Recall vectors live in the campaign store,** a `recall` table in Postgres (vectors as bytes, cosine computed in Python over one campaign's rows) and a file per campaign in the file store. No pgvector. Why: the stack's shared Postgres needs no extension, and one campaign's vectors are few. Cost: slow past about 100k vectors in one campaign. (Claude)
- **D-6: The embedder is Muninn's** (`muninn[embed]`, the BGE model on onnxruntime, as companion). It's built into the image, which grows by about 150 MB. (Claude)
- **D-7: Fortuna stays out of campaign turns for now.** For campaigns, companion's Fortuna use is a speed-up only: the guard (#119) and promotions (#120). The non-Fortuna halves are brought over. (Claude)
- **D-8: Chat scenes are kept, in narrative_engine (owner, 2026-12-08), but as a plan of their own:** `WHIMSY_CHAT_PLAN.md`, written once phase 3 has merged. It covers sessions, the relationship ladder, long-term memory and Fortuna's emotion and intimacy classifiers (#117, #121). Why: it's a second engine (one-to-one, the relationship ladder) that shares only memory and recall with campaigns.
- **D-9: Options that are per campaign in companion stay per campaign** (`Campaign.options`: reply length, Guard my character), and a campaign's option wins over the player character's `control`. Why: one player character can play several campaigns. (Claude)
- **D-10: Debug views are a GM's.** The raw state, every summary, notes, scene records and the prompt by layer are new GM routes. They aren't marked player-safe; that waits for #35. (Claude)
- **D-11: The helper calls' switch to chat completions (#95) covers the Rhapsode story modes too,** and their tests must pass. Why: one model client. (Claude)
- **D-12: Every phase keeps both stores working.** Its tests run on files and with `NE_PG_LIVE=1`, and a schema change comes with a migration and a downgrade. (Claude)

## Open questions

- **Q-1 (owner):** may the side-by-side check (S-25) use a copy of one of your real companion campaigns, and if so, which? Only S-25 waits for the answer.
  - Answered 2026-12-09: yes, **The First Legacy**, as a fresh-start pack (D-28: only those import), played from the start on both sides.

## Steps

Every step's check includes:
- the ported companion tests and the new tests pass, on files and with `NE_PG_LIVE=1`;
- each new rule is broken on purpose once, and a test fails;
- rhapsode's tests pass;
- `openapi/v1.json` is regenerated when routes change.

The list below gives only what the check adds.

### Phase 1: foundations (PR 1)

### [x] S-1: Muninn 0.1.0a4, with rolling summaries
- Companion: #97 (rolling summary, the memory eval), #116 (past tense), #138 (fold a long turn whole or not at all), #104 (drop notes about people the story never mentioned).
- Files: `Containerfile`, `requirements.txt`, `campaign/memory.py`, `campaign/jobs.py`.
- Check: a fold over a turn longer than its budget folds it whole or not at all; a summary pass the check refuses keeps the passes before it; Rhapsode's memory still works.
- Ticket: #47
- Done 2026-12-08: `test_rolling_memory.py` 11 passed, ported from Whimsy's #94, #97, #104 and #138 tests, plus tests for condensing and for names only the player character's text gives; whole suite 213 passed (40 skipped), `NE_PG_LIVE=1` 324 passed; rhapsode's tests pass; the older Rhapsode modules import on a4. Breaking whole-turn commits, the known names, or condensing each fails a test.

### [x] S-2: Helper calls through chat completions
- Companion: #95 (notes, not story; `reads_as_story`; NOTES_CAP 12; the core AI sees all its notes).
- Files: `services/kobold.py`, `campaign/memory.py`, `rhapsode/llm.py` if it shares the client.
- Check: a fold answer written as story is refused.
- Ticket: #48
- Done 2026-12-08: `services/kobold.generate_answer_full` sends one user turn to `/v1/chat/completions` (max_length → max_tokens, stop_sequence → stop, the rest passed through, `genkey` too); 12 notes per member, and the core AI's prompt shows all of them. The story refusal came with S-1 (`rolling.check`). `rhapsode/tests/test_generate_answer.py` 5 passed (2 ported from Whimsy), `test_core_ai` +2; whole suite 215 passed (40 skipped), `NE_PG_LIVE=1` 328 passed. Breaking each of the three fails a test. Checked on the GPU in the live GM check (see S-4).

### [x] S-3: The narrator's samplers
- Companion: #113 (no rep_pen; DRY over the last 2048 tokens), #93 (DRY sequence breakers from the cast's names), #129 (`dry_window`, `COMMON_FIRST_WORDS`).
- Files: `campaign/service.py`, `campaign/cast.py`.
- Check: the params for a turn, a core AI turn and Write for me match companion's; "house" no longer matches "House Elves".
- Ticket: #49
- Done 2026-12-08: turns send `rep_pen` 1.0, DRY with `dry_allowed_length` 3 over `narrator.dry_window` (2048 tokens of story back from the newest narration), and `narrator.dry_breakers` (the standard six, then the player's and the cast's name words, at most 128); Write for me and suggestions send the same without DRY (`service.ASSIST_PARAMS`); `cast.COMMON_FIRST_WORDS` aren't first names. `test_samplers.py` 7 passed (ported from Whimsy's samplers and breakers tests); whole suite 223 passed (40 skipped), `NE_PG_LIVE=1` 335 passed. Breaking each of the five fails a test.

### [x] S-4: A prompt KoboldCPP can reuse
- Companion: #122 (stable first), #123 (core AI the same), #155 (the core AI's feeling goes into the NOW block), #164 (other characters' turns shown as the narrator's in the core AI's prompt), #126 (Write for me and suggest share a prefix).
- Files: `campaign/narrator.py`, `campaign/assist.py`.
- Check: two turns in a row share the prompt up to the turns (a stable-prefix test, as companion's); Mythwarden's held NPCs, core AI and drafts tests still pass.
- Closes NE#45's second half.
- Ticket: #50
- Done 2026-12-08: `CAMPAIGN_PROMPT_ORDER` (`stable_first` default, `classic` fallback) in `compile_turn` and `compile_core`: rules, world or self, player and the story so far first, then the turns, then a system message with the scene and lore (and the core AI's `NOW` block: ties to others in view, the passing feeling); `_tie_bits` shows a tie's relation and the feeling as `just now:`; `core_history` gives the core AI `assistant` only for their own segments, the rest `(Narrator)` user-side (issue #164); Write for me and suggestions share their prompt up to the task. `test_prompt_reuse.py` 6 passed; whole suite 229 passed (40 skipped), `NE_PG_LIVE=1` 341 passed, rhapsode OK (Mythwarden's held NPC, core AI and drafts tests among them). Breaking each of the five fails a test.
- Live GM check 2026-12-08 (owner's OK; cydonia-24b q4_k_m, 16k): `eval/campaign/gm.py` on Lantern Harbor, all 19 steps pass (`results/gm-20261208-1047`). The held NPC never speaks, the core AI answers in its scene, drafts and refusals are as before. KoboldCPP's log shows the prompt reused (from the third turn on, most calls process 0.00 s). Turns are slower than the 06:20 run before phase 1 (step 2: 26.5 s vs 9.3 s) because replies are longer (narrator 140–207 tokens vs 42–109) under Whimsy's samplers; S-5 and S-21 take that up. A 200-token call ran to its cap.

### Phase 2: turn quality (PR 2)

### [x] S-5: Turns end cleanly
- Companion: #111 (the rest: `drop_unfinished`, the `---` separator, a stage direction in brackets kept as an action), #149 (no ending at "Mr."), and issue #163 (retry a turn that copies an earlier one word for word).
- Files: `campaign/narrator.py`, `campaign/service.py`.
- Check: a cut-off answer ends at its last whole sentence; a verbatim copy is retried once.
- Ticket: #51
- Done 2026-12-08: `narrator.drop_unfinished` (with #149's titles) runs on every turn before parsing; `parse_segments` skips `---`-style separators and keeps "Adds thoughtfully:" and a bracketed stage direction (as an *action*, `_lead_off`). Issue #163 is still open in companion, so it's built from its proposal: `narrator.copied_run` (12 words, case and punctuation set aside) against the turns in the prompt; a copy is generated once more with `retry_note` at the end of the prompt, the stream sends a `retry` event (D-15), the first take goes to the narration's `provenance.retry`, and a second copy is kept and logged. `test_narrator` +10 (Endings 4, Speakers 2, Turns 3 incl. 2 ported from Whimsy's #111/#149 tests), `test_api` +1; campaign suite 239 passed (40 skipped); pytest 387 passed (40 skipped), `NE_PG_LIVE=1` 427 passed. Breaking each of ten rules fails a test.

### [x] S-6: Names in speaker tags
- Companion: #92 (a long tag misspelt more than a letter), #109 (titles and epithets; "Tom" outside the quotes is Old Tom's).
- Files: `campaign/cast.py`.
- Check: companion's tag cases, and none of NE's current cases change.
- Ticket: #52
- Done 2026-12-08: `cast.close_match` (difflib, ≥10 letters, ratio 0.84, lead 0.08) is `match`'s last resort; `cast.given_name` with `TITLES` and `EPITHETS` keys a name by the word after any title or epithet, and NE's `COMMON_FIRST_WORDS` (Whimsy #129) applies to those keys too. `test_cast` +3 (ported from Whimsy's #92 and #109 tests, plus a group word and a too-short tag); NE's existing name and tag tests unchanged and passing. Campaign suite 242 passed (40 skipped); pytest 390 passed (40 skipped), `NE_PG_LIVE=1` 430 passed. Breaking each of six rules fails a test.

### [x] S-7: Guard my character sees the player's action
- Companion: #127, #130.
- Files: `campaign/guard.py`.
- Check: a sentence retelling the player's action stays; a sentence with no possible player act isn't judged.
- Ticket: #53
- Done 2026-12-08: `guard.guard_candidates` takes the action and judges a sentence only if the player could be acting in it (`_user_acts`, `_retells`); `build_guard_prompt` tells the judge the action (`guard_action_terms`, capped at 1500 characters on one line) and leaves the prompt as it was without one. Turns pass `scene.player_input` (not the (( note ))), and a GM's edited draft passes the draft's action. KoboldCPP only (D-7). New `test_guard.py` 12 tests (ported from Whimsy's `test_guard_candidates.py` and the KoboldCPP half of #127's tests), `test_drafts` +1 assertion. Campaign suite 254 passed (40 skipped); pytest 402 passed (40 skipped), `NE_PG_LIVE=1` 442 passed. Breaking each of nine rules fails a test.

### [x] S-8: Extraction after the turn, on one line
- Companion: #126 (the turn's `done` before extraction, then an `update` event), #120 (single-line JSON, promotions apart: `promotion_candidates`, without Fortuna), #112 (`WorldState.declined`).
- Files: `campaign/service.py`, `campaign/state.py`, `campaign/cast.py`, `campaign/api.py`.
- Interfaces: `TurnRequest.changes_after` (opt-in, D-16): `done` at once with `pending: true` and no changes, then a new SSE event `update {changes, revision, present, scene, location, date, suggestions, cast}`. Without the flag a turn is as before (`done` gains only `pending: false`), so Mythwarden is unaffected. Drafts still extract before they're stored (MYTHWARDEN D-4).
- Check: a dismissed promotion isn't suggested again; a truncated extraction no longer happens on companion's long case.
- Ticket: #54
- Done 2026-12-08: #112: `WorldState.declined` (a JSON field, no migration), recorded on dismiss, honoured by `state.suggest`, dropped on merge. #120: the extraction asks for one line, and asks about promotions only for `state.promotion_candidates` by name (D-17). #126, opt-in (D-16): `service.turn(changes_after=True)` commits the turn without its changes, sends `done`, then `_extract_after` proposes and commits them onto a fresh read as their own revision (none if the turn was rolled back meanwhile; a clash is tried again, 3 times), and an `update` follows; the memory fold starts after it. The next turn or draft, a GM's narration and an approval wait for it (`settle`). A client leaving after `done` doesn't stop it. `test_changes_after.py` 10 tests (new), `test_state_memory` +5 (ported from Whimsy's #112 and #120 tests, one of #112's assertions changed as in Whimsy). "Companion's long case": the one-line instruction is checked by a test; whether the model keeps to it is for the live check (S-25). Campaign suite 269 passed (40 skipped); pytest 417 passed (40 skipped), `NE_PG_LIVE=1` 457 passed. Breaking each of sixteen rules fails a test.

### [x] S-9: Turns survive memory commits; rollback stops folds
- Companion: #108 (rebase a turn over a mid-turn memory commit), #86 (rollback steps aside; a fold can't commit undone turns).
- Files: `campaign/service.py`, `campaign/jobs.py`, `campaign/memory.py`.
- Check: a fold committing mid-turn no longer fails the turn; a fold over turns rolled back meanwhile is dropped.
- Ticket: #55
- Done 2026-12-08: `service._commit_turn` composes a turn again onto the campaign as it is now when only memory folds committed meanwhile (`_moved_on`, as approvals already did), up to 3 times; anything else is still a clash. `memory.apply_fold` takes the timeline and refuses a fold whose turns were undone; `MemoryJobs.stop` aborts a campaign's running fold whatever its yields, and the rollback route calls it. Companion copies the memory fields onto the turn's state instead; composing again is NE's way (D-2) and applies the turn to the fresh state. `test_state_memory` +5 (ported from Whimsy's #86 and #108 tests), `test_api` +1. Campaign suite 275 passed (40 skipped); pytest 423 passed (40 skipped), `NE_PG_LIVE=1` 463 passed. Breaking each of seven rules fails a test.

Phase 2 live checks, 2026-12-08 (owner's OK; cydonia-24b q4_k_m, 16k):
- `eval/campaign/gm.py`: all 19 steps pass (`results/gm-20261208-1142`). No turn needed a copy retry. Every turn's changes were stored; the held NPC never spoke.
- `eval/campaign/run.py` (Lantern Harbor, 12 turns, `results/lantern_harbor-20261208-1150`): 0 errors, extraction parsed 12/12, 61 tagged and 0 untagged speech paragraphs, 0 turns tidied, 18 changes accepted and 20 rejected, median first token 5.0 s and whole turn 32.3 s (the port's run on 2026-11-12: 27 / 3 paragraphs, 13.9 s / 62 s). Every stored turn ends on a whole sentence.
- KoboldCPP's log: the longest of 8 one-line extraction answers was 77 of 300 tokens.
- Not exercised live: `changes_after` (no client sends it yet; the stub tests cover it) and a copy retry (none happened).

### Phase 3: memory (PR 3)

### [x] S-10: Everyone who was there gets notes
- Companion: #100 (`notes_through` backlog, tier order, `condense_notes`, `trim_note`), #115 (no "already remembered" list; `match_facts` dedupe), #124 (capped calls, the transcript first).
- Files: `campaign/memory.py`, `campaign/models.py`, a migration if state columns change.
- Check: a member present in 10 turns gets notes even when three others were more involved.
- Ticket: #56
- Done 2026-12-08: `memory.compute` ported from companion's current form (#100, #115, #124, and #138's pieces for one long event): `WorldState.notes_through` (a JSON field, so no migration; old states load with `{}`), four members a fold in tier order, a backlog caught up later, `trim_note`, `condense_notes` (applied only onto the notes it was computed from), notes calls not shown stored notes with `muninn.facts.match_facts` dropping repeats, the transcript first, `NOTES_CALL_CHARS` = 24,000, an ephemeral's backlog newest part only. New `campaign/tests/test_member_notes.py` (15, ported). Campaign suite 290 passed (40 skipped); pytest 438 passed (40 skipped), `NE_PG_LIVE=1` 478 passed. Breaking each of 15 rules fails a test.

### [x] S-11: Finished scenes get records
- Companion: #99 (`SceneRecord`, `scene_recorded`), #114 (the rest: `scenes_seen`).
- Files: `campaign/memory.py`, `campaign/models.py`, `campaign/narrator.py`.
- Check: a core AI sees only the records of scenes they were in.
- Ticket: #57
- Done 2026-12-08: `SceneRecord` and `WorldState.scene_records` (JSON, old states load with `[]`); `memory.finished_scenes`, `scene_record`, `short_notes` (companion's current `_short_notes`, with the grounded-names check), `scenes_seen`; `MemoryJobs.record_scenes` runs first in each memory job, up to 2 scenes, as its own revision with a `scene_recorded` event, dropping scenes the timeline lost. `compile_core`'s memory layer gets the scenes a core AI was in when they didn't see the whole story. `memory.MEMORY_EVENTS` (folds and records) is what a turn or approval is composed again over. Indexing records for recall waits for S-14/S-15. New `test_scene_records` (10), `test_core_ai` +1. Campaign suite 301 passed (40 skipped); pytest 449 passed (40 skipped), `NE_PG_LIVE=1` 489 passed. Breaking each of 11 rules fails a test.

### [x] S-12: "Since you last spoke"
- Companion: #101.
- Files: `campaign/memory.py`, `campaign/jobs.py`, `campaign/narrator.py`, `campaign/cast.py`.
- Check: a core AI back after a long silence gets 2–4 catch-up notes, and only from what they witnessed.
- Closes NE#45.
- Ticket: #58
- Done 2026-12-08: `CatchUp` and `WorldState.catch_up` (JSON, old states load with `{}`); `memory.last_spoke`, `catch_up_due`, `catch_up` (through `short_notes`); `MemoryJobs.catch_up_core` after the scene records, its own revision with a `caught_up` event, not stored if they spoke or the core AI changed meanwhile; `caught_up` joins `MEMORY_EVENTS`. `_core_self` shows it until they speak again, in the moving part under `stable_first`. The cast route starts the memory job on a promotion to core. New `test_core_catch_up` (9). Campaign suite 310 passed (40 skipped); pytest 458 passed (40 skipped), `NE_PG_LIVE=1` 498 passed. Breaking each of 12 rules fails a test, but one: dropping the "since ≥ summary end" early return changes nothing, as that window is empty anyway.

### [x] S-13: Summary history and rebuilding memory
- Companion: #103 (keep and restore earlier summaries), #102 (`rebuild-memory` from the event log).
- Interfaces: `GET …/campaigns/{id}/summaries`; `POST …/summaries/{n}/restore`; `POST …/memory/rebuild {dry_run, force}` (one marked revision); `python -m campaign.memory rebuild`.
- Check: a rebuild of a played campaign gives the same fields as the memory job did.
- Ticket: #59
- Done 2026-12-08: `SummaryVersion`, `WorldState.summary_history` (JSON, old states load with `[]`); `memory.keep_summary` (in `apply_fold`, restore and rebuild), `restore_summary`, `rebuild` (D-19), `python -m campaign.memory rebuild` (D-18). `GET …/summaries`, `POST …/summaries/{index}/restore {expected_revision}` (a `summary_restored` event; stops a running fold and holds the job lock), `POST …/memory/rebuild {dry_run, force}` (400 when it covers fewer turns unless forced, 409 when the campaign changed meanwhile; one `memory_folded` revision with `provenance.rebuilt`). New `test_summary_history` (13), `test_api`'s route count 31 → 34; `openapi/v1.json` regenerated. The check: 16 turns played with the memory job after each, then a rebuild, give the same summary, coverage, notes, `notes_through` and scene records. Campaign suite 323 passed (40 skipped); pytest 471 passed (40 skipped), `NE_PG_LIVE=1` 511 passed. Breaking each of 15 rules fails a test.

Phase 3 live checks, 2026-12-08 (owner's OK; cydonia-24b q4_k_m, 16k):
- `eval/campaign/gm.py`: all 19 steps pass (`results/gm-20261208-1251`). The memory job recorded the first scene after the scene change. The record has 2 notes, but the model used `**Events**:`-style headings, and one note runs to ~35 words against the prompt's 30 (companion's prompt unchanged).
- `eval/campaign/run.py` (Lantern Harbor, 12 turns, `results/lantern_harbor-20261208-1258`): 0 errors, extraction 12/12, 62 tagged and 0 untagged speech paragraphs, median first token 3.5 s and whole turn 27.9 s. The memory job folded at turn 12, then the script's own fold took 31.2 s (the port's run, 2026-11-12: 105 s for 3 members). Mara Vell, Old Tom and Jory Pike got 6 notes each over the two folds, all from turns they were in.
- Not exercised live: the catch-up (no core AI went silent past a fold) and the rebuild (stub tests cover both).

### Phase 4: recall (PR 4)

### [x] S-14: Lore found by meaning
- Companion: #89 (keyless lore by meaning), #87 (the vector cleanup when a scenario, world or campaign is deleted).
- Files: `Containerfile` (D-6), `campaign/recall.py` (new), `campaign/pg.py`, `campaign/files.py`, migration `0003_recall`.
- Check: a keyless lore entry is found by a turn about it; deleting a campaign drops its vectors; the image builds and starts.
- Ticket: #60
- Done 2026-12-08: Likely failure 3 measured first: embedding one 152-word turn takes 13 ms on this machine's CPU (the model loads in 0.17 s), far under 1 s. `Containerfile` bakes companion's int8 BGE-small (33 MB) and installs `muninn[embed]`; the image grows 308 → 462 MB. Recall rows in both stores (`recall_rows/add/drop` on the campaign store, in `store_contract`): Postgres `recall` table (migration `0003_recall`, on delete cascade), `recall/<kind>.json` in a file campaign's folder, so deleting a campaign drops its vectors by construction; companion's #87 cleanup for worlds and scenarios isn't needed, as the cache is per campaign. `campaign/recall.py`: `find_lore` with companion's gates and caps, its vectors cached per campaign by entry text. `narrator.lore_queries`, `CampaignScene.found_lore`, `select_lore` switches found entries on; `service.scene_for` finds them (in the turn's thread: ~15 ms). New `test_lore_recall` (14), store contract +2, `test_pg` +1 (0002 → 0003). The image, built against Muninn `v0.1.0a4` with scratch Postgres, starts, migrates to 0003 and loads the embedder. Campaign suite 342 passed (43 skipped); pytest 487 passed (43 skipped), `NE_PG_LIVE=1` 530 passed. Breaking each of 17 rules fails a test, but one: the per-query minimum score repeats the per-hit one below it.

### [x] S-15: Turns recall earlier moments
- Companion: #98 (recall limited to what the voice witnessed), #133 (recall every turn, uncapped index), #160 (recall hits marked as past).
- Files: `campaign/recall.py`, `campaign/narrator.py`, `campaign/service.py`.
- Check: a core AI never recalls a turn they missed; a rollback or branch drops the recall of undone turns.
- Ticket: #61
- Done 2026-12-08: `campaign/recall.py` ports companion's `campaign_recall`: `chunks` (600-char pieces labelled with who speaks), `sync` (every turn the summary covers, once, plus each scene record with who was in it; entries whose events left the timeline dropped), `search` (input and note, then each of the last 2 turns, as separate queries through Muninn's gate; a recalled action brings the first piece of its answer), `allowed_ids` (the narrator: any covered turn; a core AI: `memory.witnessed(named=False)` and scenes they were in), `block` (past-marked, each moment with where it happened, 1600 chars). The memory layer carries it for both voices, in the per-turn system message under `stable_first`. The memory job syncs before its steps, after scene records and after a fold. New `test_turn_recall` (20). Campaign suite 362 passed (43 skipped); pytest 507 passed (43 skipped), `NE_PG_LIVE=1` 550 passed. In the image with the real embedder: indexing 580 turns (870 pieces) takes 6.2 s, in the job's thread; a search over them 17 ms. Breaking each of 25 rules fails a test, but two: "no summary, no search" (nothing is allowed then anyway) and the gate's score floor (the per-hit floor below it repeats it).

Phase 4 live checks, 2026-12-08 (owner's OK; cydonia-24b q4_k_m, 16k), run inside the phase 4 image (its embedder loaded) on the host network, since the venv has no embedder:
- `eval/campaign/gm.py`: all 19 steps pass (`results/gm-20261208-1845`).
- `eval/campaign/run.py` (Lantern Harbor, 12 turns, `results/lantern_harbor-20261208-1855`): 0 errors, extraction 12/12, 108 tagged and 0 untagged speech paragraphs, median first token 5.5 s and whole turn 41.4 s, the script's fold 38.5 s. The replies ran about twice as long as phase 3's (1144 against 600 characters at turn 1), which is where the time went. Turn 1's prompt is byte for byte the same on `master`, on this branch, and with the embedder on or off, so the length is the model's sampling, not this phase.
- Not exercised live: lore by meaning (Lantern Harbor has no keyless lore) and turn recall (the first fold comes after the last turn, so no turn had a summary to recall from). The stand-in embedder tests and the image timing (17 ms a search) cover them.

### Phase 5: scene and cast (PR 5)

### [x] S-16: The scene holds who the turn names
- Companion: #125 (quiet minor characters fade), #128 (arrivals must be named; "First seen" tied to its place).
- Files: `campaign/cast.py`, `campaign/state.py`.
- Ticket: #62
- Done 2026-12-08: (The step had no Check line; companion's tests for #125 and #128 are the check.) `CastMember.quiet` (a JSON field, no migration); `cast.fade_quiet` (3 quiet turns: nearby, 6: absent; associates and ephemerals only; speaking, being named, arriving, a new scene or a GM presence change resets it), run by `state.apply` before the proposal, so a failed extraction still fades. An extracted arrival who neither speaks nor is named (`cast.named_in`, which also takes a surname or a "nickname") is refused, "the turn doesn't name them". `cast.current_profile` drops a "First seen (met at X)" profile from the compact line and the roster while the scene is elsewhere (`compile_core`'s template-less fallback reads it too, but a core AI always has a template here). Three draft tests and one state test now name the arrival in the turn, as companion's did. New `test_scene_presence` (14). Campaign suite 376 passed (43 skipped); pytest 521 passed (43 skipped), `NE_PG_LIVE=1` 564 passed. Breaking each of 20 rules fails a test, but one: "no location keeps the profile" (an empty place matches any place anyway).

### [x] S-17: The scene stays put, and fuller rooms are harder to join
- Companion: #131, and #58's scene buttons (Someone arrives, Time skip, Change of scene) as `direction` presets, plus `Scenario.scene_beats`.
- Files: `campaign/state.py`, `campaign/cast.py`, `campaign/models.py`.
- Ticket: #63
- Done 2026-12-08: (No Check line; companion's `test_scene_limits` is the check.) `campaign/scene_limits.py` ports #131 as it merged (S-18 brings its later `own_move` and drift parts): `turn_limits` from the input and the turn's direction, `place_allowed`, `strip_headings`, `gate_newcomers`, `prompt_line` for both voices. `cast`: `join_gap`, `quiet_turns`, `arrivals_open`, `note_turn`, `thin_room`, and `fade_quiet` faster in a fuller room (pinned characters stay; side characters only keep count). `WorldState.scene_turn`/`last_arrival` and `Scenario.scene_beats` (JSON fields, no migration). `service`: limits in `scene_for`, headings and newcomers dropped after parsing, scene turns counted in `compose`, limits passed to `state.apply` there and in the late extraction (`Generated.direction` keeps the turn's note for it); GM narration isn't limited. The campaign view lists the buttons as `beats`; seed-pack scenarios carry `scene_beats`. Five older tests now have the player move or name the newcomer, as companion's did. New `test_scene_limits` (30). Campaign suite 406 passed (43 skipped); pytest 551 passed (43 skipped), `NE_PG_LIVE=1` 594 passed. Breaking each of 49 rules fails a test, but one: "the player is never invited" (they are always in the scene, which already rules them out).

### [x] S-18: Scene and time shifts stick, with drift warnings
- Companion: #147, #160 (`own_move`), and issue #144's check on a branch.
- Interfaces: `state_update.drift`; `POST …/drift/{event_id}` with `accept | fix | dismiss`.
- Ticket: #64
- Done 2026-12-08: `unittest discover -s campaign/tests` → 446 OK (43 skipped; `test_scene_sync` 40 new); pytest 591 passed; `NE_PG_LIVE=1` pytest 634 passed; spec regenerated (35 paths). Mutations: 46/46 caught (one survivor was an unreachable `plan_place` term in `place_allowed`, removed rather than kept). #144's check (morning, the Great Hall, an agreed dinner place, each with its source) needs the GPU and a real campaign: it goes with phase 5's live checks.

### [x] S-19: Habits and relations
- Companion: #132 (the habits line), #151 (fill a relation from memories; `relation_by`, `relation_basis`, `relation_suggested`).
- Also: the ties bug (Today): `_ties` shows `relation`, and a feeling no longer overwrites the note.
- Interfaces: cast action `relation {target, text}`.
- Ticket: #65
- Done 2026-12-08: `unittest discover -s campaign/tests` → 472 OK (43 skipped; `test_habits_relations` 26 new); pytest 617 passed; `NE_PG_LIVE=1` pytest 660 passed; spec unchanged. Mutations: 29/31 caught; the 2 survivors are equivalent (a core AI is the only one in `here`, so "not everyone has to react" never shows for it; `models.CAST_ACTIONS` is read by nothing). A third, the self-relation guard, was unreachable behind cast.change's own player check, and was removed. The ties bug was already fixed in phase 1 (#72, Whimsy #155): this step's test pins it down.

### [x] S-20: Storyline members
- Companion: #91 (engine part: `Scenario.members`, added at start as absent side characters).
- Files: `campaign/models.py`, `campaign/start.py`, `campaign/seedpack.py`, `campaign/export.py`.
- Ticket: #66
- Done 2026-12-08: `unittest discover -s campaign/tests` → 478 OK (43 skipped; `test_storyline_members` 6 new); pytest 623 passed; `NE_PG_LIVE=1` pytest 666 passed; spec regenerated (`Scenario.members`). Mutations: 9/10 caught; the survivor is equivalent (seedpack adding the cast to `members` by hand, which saving the scenario does again through its validator). The campaign start is in `service.start` and `cast.build`, not `start.py`; `export.py` is the campaign cast export and only names the scenario, so neither changed. A deleted template now leaves `members` too.

Phase 5 live checks, 2026-12-08 (owner's OK; cydonia-24b q4_k_m, 16k), in a throwaway phase 5 image on the host network:
- `eval/campaign/gm.py`, first run: failed twice, at step 10 (Mara held) and, on a rerun traced filter by filter, at step 15 (a narrate turn with Mara the core AI). Both times the narrator wrote only Mara, who was alone with the player, and her lines were removed, so "the narrator came up empty". S-18's "begin with what someone does or says" line left it nobody it may write: fixed by D-24 (6/6 mutations caught). After the fix, all 19 steps pass (`results/gm-20261208-2252`).
- `eval/campaign/run.py` (Lantern Harbor, 12 turns, `results/lantern_harbor-20261208-2303`): 0 errors, extraction 12/12, 73 tagged and 0 untagged speech paragraphs, median first token 5.9 s and whole turn 29.1 s (phase 4: 41.4 s), the script's fold 28.4 s. It ends on the pier at night.
- New `eval/campaign/shift.py` with `shift_lantern_harbor.json`, standing in for companion #144's check on an example world (Q-1 is still open) (`results/shift-lantern_harbor-20261208-2255`): 6 of 7 turns as expected. Walking to the Lantern Keeper's House took place and time from the where-and-when call, and so did "The next morning, I walk down to the pier". Time skip moved dusk to night, from the narration's heading. The turns that should stay stayed. Two findings, both companion's behaviour as ported, left as they are:
  - "I'll meet her at the Harbour Master's Office tomorrow morning" raised a false "missed" drift warning, since "tomorrow" in a plan reads as the turn moving time on (`_TIME`, the same in companion).
  - "Sounds good. I'll see you there." didn't move the scene, rightly: the narration before it held no plan, since Mara never agreed to meet. The script's expectation was wrong.

### Phase 6: the player's tools and the GM's view (PR 6)

### [x] S-21: Another take, reply length, campaign options
- Companion: #58 (the rest: Another take or Rewrite with a note replaces the last turn in one commit, with the same voice; reply length reaches both narrator and core AI prompts).
- Interfaces: `POST …/turn {retake: true, note}`; `Campaign.options {reply_length, guard}`; `PATCH …/campaigns/{id}/options`.
- Needs: S-9 (a retake steps aside like a rollback).
- Ticket: #67
- Done 2026-12-09: (no Check line; companion's #58 tests are the check.) `TurnRequest.retake`: `service.retake_base` takes the last model narration, refused (400) with none or when its checkpoint is gone, and a clash (409) when anything but its own late changes or the memory job's events came after it (`_retake_id`, also the view's new `retake_id`). The turn is written from the checkpoint before it, at the current revision, with its action unless a new one is given, in the same voice (the core AI who answered, else the narrator), and with `narrator.retake_note` quoting the old take (280 characters) after the player's own note; the scene limits read only the player's note. One commit holds `rolled_back {retake, replaces}` and the new turn; a fold running is stopped first, and one committed meanwhile is undone with the old take (the take stays on its base). A failed take stores nothing; `done` has `retake`. `Campaign.options` (`CampaignOptions {reply_length, guard}`, on the campaign document: no migration, no revision) through `PATCH …/options`: `reply_length` is companion's (short 110 tokens, paragraph 200, two 340, passage 600) and adds "This turn's length: …" to the narrator's (both closings) and the core AI's focus; `guard` off skips the judging call on turns and on a GM's draft edit. New `test_retake_options` (19), `test_api` path count 35 → 36, spec regenerated. Campaign suite 498 OK (43 skipped); pytest 643 passed, `NE_PG_LIVE=1` 686 passed. Mutations: 42/42 caught.

### [x] S-22: The GM's debug view
- Interfaces: `GET …/campaigns/{id}/debug`: the raw state, notes, scene records, the last turn's prompt by layer, lore hits and changes (D-10).
- Ticket: #68
- Done 2026-12-09: (no Check line; the check is that the rebuilt prompt is the one the turn sent.) `service.debug` returns:
  - `state`: the raw state, hidden ids included.
  - `notes`: members' notes, by member id, with each member's name.
  - `scene_records`.
  - `summary`: the current summary and the earlier ones kept.
  - `last_turn`, for the last model narration: its text, raw reply, `tidied`, `retry`, prompt tokens, its lore with names, and its own changes (`accepted`, `rejected`, `proposal`, `proposal_raw`, `shift`, `drift`, and `pending` while a late extraction hasn't stored them).
  - `prompt`: the last turn's messages, layers, lore, active members, budget and voice, rebuilt by `_replay` (shared with Another take) from the checkpoint before it (D-26). It is `null` when that checkpoint isn't kept, or before any turn, and `prompt_note` says why.

  Tests: new `test_debug_view` (11). In it, the rebuilt prompt equals the sent one for a narrator turn, a core AI's turn, a turn with recall, and after a GM change. `test_api` path count 36 → 37; spec regenerated. Campaign suite 509 OK (43 skipped); pytest 654 passed; `NE_PG_LIVE=1` 697 passed. Mutations: 15/15 caught. One survivor, `_replay_voice`'s "the core AI is the one who answered", was always true at the turn's own checkpoint, so it was removed; S-21's mutations are still all caught after it.

Phase 6 live checks, 2026-12-09 (owner's OK; cydonia-24b q4_k_m, 16k), in a throwaway phase 6 image on the host network:
- `eval/campaign/gm.py`: all 19 steps pass (`results/gm-20261209-1214`).
- `eval/campaign/run.py` (Lantern Harbor, 12 turns, `results/lantern_harbor-20261209-1225`): 0 errors, extraction 12/12, 42 tagged and 0 untagged speech paragraphs, median first token 5.5 s and whole turn 27.1 s.
- New `eval/campaign/retake.py` (default length, each reply length, Another take, and a rewrite with the note "Old Tom answers with a riddle"), run twice (`results/retake-lantern_harbor-20261209-1218`, `-1231`, the second after D-27):
  - 0 errors. The debug view's rebuilt prompt matched the sent one on all 6 plain turns, both runs.
  - Another take replaced the turn in one commit.
  - Reply lengths are caps, not targets. Words (first run / second run):
    - default: 110 / 201
    - short: 107 / 54
    - paragraph: 118 / 46
    - two: 165 / 186
    - passage: 279 / 165

    A turn can run past its cap to finish a sentence (KoboldCPP's auto-continue, up to 3 rounds of 80 tokens), as companion found with "short" (46 to about 130 words). The rest is the model's own sampling.
  - The first run's rewrite lost its note: it was joined to the quote of the old take. Fixed as D-27 (3/3 mutations caught; campaign suite 510 OK, pytest 655, `NE_PG_LIVE=1` 698). After the fix, the rewrite shared no 5-word run with the take before it, but still wrote no riddle. The note is in the prompt; following it is the model's part.
  - A take without a note can repeat much of the one it replaces (25 shared 5-word runs in the second run, 9 in the first), though it is told to differ.

### Phase 7: packs (PR 7)

### [x] S-23: Adventure packs
- Companion: #135 (`whimsy_adventure` v1: a fresh-start pack with world, scenario, cards and an optional persona; fresh ids on every import; a persona-secrets option).
- Interfaces: `POST …/imports/adventure`, `GET …/scenarios/{id}/adventure`.
- Check: a pack exported by companion imports here; a pack exported here imports into companion.
- Ticket: #69
- Done 2026-12-09: `campaign/adventure.py` (D-28). `campaign/tests/fixtures/companion-fresh.whimsy-adventure.zip` was made by companion's own `adventure_io.export_pack` (its test library, fresh, with the persona and their secrets). `test_adventure` (17) imports it, starts a campaign from it, refuses damaged and harmful archives, and exports a scenario both ways. Packs exported here (with the persona's secrets, without them, without a persona) import into companion: `cd ../companion && .venv/bin/python ../narrative_engine/eval/campaign/adventure_companion.py PACK` → 3 cards, 2 lore, persona and secrets as asked, 2 present at start. Mutations 53/53 caught; campaign suite 527 OK, pytest 672 passed, `NE_PG_LIVE=1` 715 passed.

### [x] S-24: The project as one file
- Companion: #134 (NE's part: worlds, scenarios, players and campaigns of a project out and in, without overwriting). Cards are npc_maker's.
- Interfaces: `GET …/export`, `POST …/imports/project`.
- Ticket: #70
- Done 2026-12-09: `campaign/projectfile.py` (`narrative_engine_project` v1, D-29) and `CampaignStore.restore` in both stores. `test_projectfile` (14, also on Postgres through `test_on_pg`): a played campaign (turns, a pinned checkpoint, a rollback) goes into another project with the same events, timeline, checkpoints and state, and plays on there; an import into a project that has it skips everything and changes nothing; a deleted item comes back; dry run writes nothing; a failed write removes what it added; a turn committed mid-export doesn't tear the campaign; damaged and harmful archives are refused. Mutations 33/33 caught (3 Postgres-only, run on Postgres); campaign suite 541 OK, pytest 686 passed, `NE_PG_LIVE=1` pytest 729 passed and `test_on_pg` 141 OK.

Phase 7, no live check (2026-12-09): neither step calls the model, so there is nothing for the GPU to show. S-23 was checked against companion's own exporter and importer, S-24 on the file store and on Postgres.

### Phase 8: verify (no PR of its own)

### [x] S-25: Side by side on a real campaign (GPU, and changes the running service: ask first)
- What:
  - a copy of one companion campaign (Q-1), imported into project `whimsy-parity`, played about 10 turns on companion and here;
  - companion issue #154's wait-time measure;
  - then a rebuild of the running container with the migrations, and Mythwarden's `checks/play.mjs all` on `mw-test`.
- To undo: the previous image, then `alembic downgrade` to the revision before.
- Check: the turns read as well here (read side by side, and the eval measures from `eval/campaign/run.py`); Mythwarden's checks pass.
- Ticket: #71
- Side by side, 2026-12-09 (owner's OK; cydonia-24b q4_k_m, 32k window; Q-1's The First Legacy as a fresh-start pack made by companion's own exporter, 16 characters, 10 lore entries). This engine played the 10-turn script (`eval/campaign/run.py`, a throwaway image on the host network), then companion played the same script (`eval/campaign/companion_side.py`, a throwaway library). McGonagall was the core AI from turn 4, and again before turn 9. The pack and the script hold the owner's campaign, so they stay outside the repo. The first attempt stopped at turn 9 on both sides: both ended the core AI when the scene moved on, as both should, and the script hadn't allowed for it (fixed in the harness).

  | | narrative_engine | companion |
  |---|---|---|
  | errors | 0/10 | 0/10 |
  | extraction parsed | 10/10 | 10/10 |
  | tagged paragraphs / untagged speech | 22 / 0 | 36 / 0 |
  | turns tidied by the guard | 2 | 3 |
  | changes accepted / refused | 13 / 11 | 10 / 10 |
  | median turn, total | 44.0 s | 57.1 s |
  | median first token: narrator / core AI | 10.5 s / 15.1 s | 18.0 s / 21.7 s |
  | memory fold | 54 s | 71 s |

  - Read side by side, the turns read as well here: the same voice for McGonagall, the same facts, and no player lines written for him. Companion's turn 2 put Rowan's own words under McGonagall's tag; its guard cut turn 6 to 48 words and left a dangling line in turn 8.
  - Companion #154's wait measure: this engine's first token is about half of companion's for both kinds of turn (the stable-first prompt order). Neither total is near 10 s; #154's target is prompt processing only, which these totals don't separate out.
  - Found in both apps, not a parity gap: a departure the extraction proposes is accepted for anyone present, without the turn showing it. Here it took McGonagall out of the scene on turns 4 and 7 while she walked on with Rowan, which ended her turn as the core AI (companion's model didn't propose it on that sample). Turn 7 here also carried on McGonagall's walk instead of seating Rowan at the table; companion's turn 7 kept him in the hall too.
  - Running service, 2026-12-09 (owner's OK): the running image was kept as `localhost/narrative_engine:pre-parity-8`, a new `localhost/narrative_engine:latest` was built from `master` d5fbe4d (Muninn v0.1.0a4, as pinned), and `run-podman.sh` recreated the `narrative_engine` container on it. Its start migrated the schema from 0002 to 0003. To undo: `alembic downgrade 0002` with the new image, then run `pre-parity-8`. Mythwarden (on `mw-test`, behind its Caddy) reports narrative_engine and its store up.
- Done 2026-12-09: side by side as above, the turns read as well here; `spike/signed-in.sh ../checks/play.mjs https://<host>:8443 all` in Mythwarden → PASS, no FAIL in any section (`turns` not run: `all` leaves it out).

## Likely failures

1. **The Muninn 0.1 API differs from `0b61f3d`** → S-1 adapts `memory.py`, and Rhapsode's memory tests must pass → S-1's check.
2. **The new prompt layout breaks Mythwarden's held NPC or core AI rules** → their tests run in S-4's check, and the live GM check (`eval/campaign/gm.py`) runs again before PR 1 merges (GPU: ask).
3. **The embedder doesn't fit the image or is slow on CPU** → S-14 measures embedding one turn on this machine; over 1 s → a question for the owner before PR 4.
4. **A Postgres migration on existing campaigns** (new state fields) → defaults that read old rows, with tests that load a campaign saved before the migration → each phase with a migration.
5. **The `update` SSE event confuses clients that end on `done`** → `done` keeps every field, `update` only adds; Mythwarden's checks passed in S-25.

## Not doing

- Chat scenes (D-8: their own plan).
- Fortuna in campaign turns (D-7).
- Create with AI, portraits and the character library (npc_maker's, whimsy#4).
- Sign-in, a project per player, and the Whimsy frontend (whimsy#5, #6).
- Mythwarden's own requirements (NE #19–#26, #35), except where a step here touches them.

## Decided while building

- **D-16: A turn's changes come after `done` only when the client asks (`changes_after`) (owner, 2026-12-08).** S-8 said Mythwarden was unaffected, but after `done` Mythwarden stops reading the stream and fetches the story and scene at once, before a late extraction commits: its scene panel would lag a turn. Opt-in keeps Mythwarden's turns as they were; Whimsy asks for it. Mythwarden can take it up by reading `update` (a Mythwarden ticket). Cost: two paths in `service.turn`.
- **D-17: Without Fortuna (D-7), "promotions apart" means the extraction asks about promotions only for who could be promoted** (`state.promotion_candidates`, listed by name), and leaves the key out when nobody could be. Promotions were 46% of what the model wrote in this call in Whimsy, most of them dropped. (Claude)
- **D-18: `python -m campaign.memory rebuild` asks the running server (`POST …/memory/rebuild`) instead of opening the store itself.** The server holds the campaign's memory job lock, its Postgres connection and the model; a CLI of its own would need all three and could fold beside the job. Companion's `manage.py` backed the campaign's folder up first; here the rebuild is one revision, so a rollback to the revision before undoes it. Cost if wrong: it needs the server running (`--url`, default `http://127.0.0.1:7866`). (Claude)
- **D-19: The rebuild folds after each narration, not after every event as companion's does.** The memory job runs after a turn or a GM's narration; folding after every event started a fold between a player's action and its reply, and a 16-turn campaign rebuilt one turn short of what the job had folded (S-13's check). Cost if wrong: none found; a fold due mid-turn waits for the reply. (Claude)
- **D-20: Recall keeps its gate in NE, over the campaign store's rows, instead of calling `muninn.recall.index_search`.** Muninn's gate sits inside its file-backed index search, and NE's vectors live in Postgres (or a file campaign's `recall/`), so `recall.gate` repeats it with Muninn's constants. Branches get no copied entries: the job indexes a branch from its own events the first time it runs. Cost if wrong: a later change to Muninn's gate needs copying here; a note on JotunheimPress/muninn#25 asks for a vectors-in gate. (Claude)
- **D-21: S-17's interfaces.** The limits live in a new `campaign/scene_limits.py`, as in companion, rather than in `state.py`. The scene buttons are listed in the campaign view (`GET …/campaigns/{id}`, field `beats`: the five built-in ones, then the scenario's own, cleaned to at most 6) instead of a route of their own, and a client sends a button's `direction` text as the turn's `direction`, as companion's UI does; the engine recognises Time skip, Change of scene and Someone arrives by that text. GM narration (`POST …/narration`) isn't limited: the GM moves the scene at will. The limits apply to every player turn, Mythwarden's included, with no opt-in (unlike D-16): holding the scene still unless the player moves is the fix itself. Cost if wrong: Mythwarden's players find extracted moves refused where they weren't before; an opt-out flag would be a small change. (Claude)
- **D-22: S-18's scope and shape.** Ported from companion HEAD: the shift signals (`own_move` from #160, an agreed plan, the Time skip and Change of scene buttons), the `# place — time` heading, read from any paragraph and never stored, a where-and-when call (80 tokens, temperature 0.1) only when an expected shift's heading left something out, and the warning. Also #147's other fixes, because the same turn showed them: the note-only turn, `drop_echoes`, `keep_names` in the guard, and the walk-in speaker rule. Left out: #160's calling someone in (`calls_in`), which S-18 doesn't list; the relation and `_tie_bits` work and `narrator_habits`, which are S-19's. The standing warning is in the campaign view (`drift`, with its `event_id` and `turn`) rather than a route of its own. Settling it is one revision with a `drift_settled` event, plus a `scene_changed` event when a place is set: a place starts a new scene with everyone present, a time alone keeps the scene. A new scene from the GM, or a rollback, also clears it. A refused settle is a 400 (`Refused`), as elsewhere. Cost if wrong: a client that wants the call-in rule waits for a later step; the view field is additive. (Claude)
- **D-23: S-19's shape.** `scene_habits.py` is companion's, unchanged but for its imports, so later fixes port as they are. The note goes between the scene limits and the focus for both voices, as in companion. A relation the memory job writes is marked `relation_by: "engine"` (companion: `"whimsy"`); the player's is `"player"`, the seed's `""`. The `relation` cast action takes its target as the member and `text` as the relation, with the player as the other end, so it needs no new field on `CastChange`; empty text hands the tie back to the memory job. The job works out at most 2 members a run, after the core catch-up and before the fold, as its own revision with a `relation_updated` event; that event counts as a memory event, so a turn that raced it is composed again over it (companion needs its own `rebase_turn` for this; NE already recomposes). A suggestion is shown only through the state's edges (`relation_suggested`); a client accepts it by sending it back with the `relation` action. Cost if wrong: a client that wants the target named separately needs a new field; the `"engine"` value is a stored string, so renaming it later means a one-line read fallback. (Claude)
- **D-24: The narrator isn't told to begin with someone it may not write.** Companion's "the place hasn't changed: … Begin with what someone does or says" line (S-18) is left out of a narrator turn when everyone else in the scene is held for the GM (#34) or is the core AI, since companion has no hold. The phase 5 GM check failed twice that way: a held Mara (step 10), then a core Mara on a narrate turn (step 15), each alone with the player, and the narrator wrote only her lines, which were then removed ("the narrator came up empty"). A core AI's own turn still gets the line. Cost if wrong: such a turn may describe the setting again, as before phase 5. (Claude)
- **D-25: S-21's shape.** The rewrite's note is the turn's own `direction` or `(( note ))`, not a new `note` field, as companion's. Another take isn't for drafts (400): a GM rejects a draft and plays again. The guard's judging call runs only when both the player character's `guard` and the campaign's are on. Companion's `suggest_actions` option isn't ported: NE's `assist` `suggest` is asked for when wanted (#33). Cost if wrong: a client wanting suggestions after every turn calls `assist` itself. (Claude)
- **D-26: The debug view rebuilds the last turn's prompt instead of storing it.** A turn keeps only its prompt's token count. The view rebuilds the prompt from the checkpoint before the turn, the timeline before it, and its action and voice, as Another take does; tests check that it equals what was sent. The player's `(( note ))` and button aren't kept ("never saved"), so a turn that had one is shown without it, and `prompt_note` says so. Cost if wrong: the shown prompt can differ from the sent one by that note, or after a code change between the turn and the look; storing every prompt would cost about 10–20 KB a turn. (Claude)
- **D-27: Another take's quote of the old take is its own line in the closing note, apart from the player's note.** Companion joins them into one direction, which reads "Old Tom answers with a riddle This is another take on…", and the note was lost in front of the quote (phase 6 live check). The player's note stays outermost (phase 5), and the quote goes inside it, before the scene limits. Cost if wrong: one more bracketed line in a retake's prompt. (Claude)
- **D-28: Adventure packs here are fresh-start only, and companion's fields NE has no place for ride along.** A `continue` pack (a story under way) is refused with a message saying to export it as a fresh start: its campaign files are companion's event log, and converting them is S-24's question, not S-23's. A preset's sliders, `character_id`, `style` and `scenario_note` go into `Scenario.extra["preset"]`, a lore entry's `min_stage` into its extensions, and a card's unmapped fields into `Template.extra["card"]`, so a pack that comes back out matches. On export, a scenario's player character who stays behind is taken out of its People too, so they don't come back as an NPC; the persona never goes out as `is_default`. Cost if wrong: a continue pack has to be re-exported in companion before it can come here. (Claude)
- **D-29 (its campaign half replaced by WHIMSY_CHAT_PLAN.md D-30, 2026-12-10: the file is now a clean start, campaigns stay behind, history moves with a backup, #99): The project file is NE's own `narrative_engine_project` format, and it carries templates.** Companion's `whimsy_library` is a copy of its own folders, which NE's stores don't have; the project file uses the file store's layout instead, so `importfiles.read_campaign` reads it on either store, and a new `CampaignStore.restore` writes a campaign whole. Templates go in although "cards are npc_maker's": they are NE's catalog until npc_maker's template API takes the port, and worlds, scenarios and campaigns name them, so a file without them would arrive with broken references. Items keep their ids (an install-to-install copy, unlike an adventure pack's fresh ids), and an id the project already has is skipped, never overwritten, even when its content differs. Recall rows (a cache the memory job rebuilds) and open drafts stay behind; a catalog record's `updated_at` becomes the import's time, because saving stamps it. Cost if wrong: a project file can't open in companion, and skipping by id can't tell a stale copy from a newer one. (Claude)
- **D-15: A copied take is announced with a new SSE event, `retry {copied}`,** and the `text` events after it start the reply again. The first take's tokens have already been streamed, and a client can't tell where the second begins without it. `api.py` sends it as its own event (it would otherwise have gone out as `done`). Mythwarden ignores events it doesn't know, so until it handles `retry` it shows the first take with the second after it, until `done` replaces both. Cost if wrong: one more event for Whimsy and Mythwarden to handle. (Claude)
- **D-14: `rhapsode/llm.py` keeps its own client on the native endpoint,** narrowing D-11. It isn't `services/kobold.py`: it sends GBNF grammars and seeds for the Rhapsode story modes, which Whimsy doesn't use. The older Rhapsode memory (`services/memory.py`) does use `services/kobold.py`, so it moves to chat completions with everything else. Cost: two ways of asking the model in this repo until Rhapsode's future is decided. (Claude)

- **D-13: Which Muninn runs, corrected.** The plan's Today said NE runs on `0b61f3d`. That pin applies only when there's no `../muninn` checkout: `run-podman.sh` builds from the local checkout when there is one (as companion's does), so the running container already had 0.1.0a5, and the venv had 0.1.0. S-1 pins the image to the tag `v0.1.0a4` (as companion), and the venv is installed from that tag (`uv pip install --no-deps` from `git archive v0.1.0a4`) so the tests run on it. A live build still uses whatever `../muninn` holds, as companion's does. (Claude)

