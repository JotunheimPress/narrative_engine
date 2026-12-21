# Mythwarden's GM control, a core AI for the scene, and player helpers

Status: approved 2026-12-07 (owner)

Builds three specs the owner approved on 2026-12-07 (Mythwarden REQUIREMENTS D-16, D-17):
- **#34: GM control.**
  - Turn drafts the GM approves, edits or rejects, deciding the proposed changes one by one (#22).
  - Narration the GM writes.
  - NPCs the GM holds, so the narrator doesn't voice them.
  - Branches with their own scenario and player character.
- **#32: a core AI for the scene.** The GM makes one side character the scene's core AI, voiced from their own prompt, as in Whimsy (owner, 2026-12-07).
- **#33: player helpers.** Write for me, suggested moves, and a recap safe for the player.

Mythwarden waits on #34 for S2a part 2 (its issues #55–#57). #32 and #33 come next.

**#32 changed on 2026-12-07** (owner): "core AI should be scene centric based on the GM's initiation, and can change the way it can with Whimsy." So #32's proposal (up to 3 core NPCs, always in the prompt, kept across scenes) is replaced by Whimsy's core AI (its RPG_PLAN.md decision C1, phase 9a). Everything is
additive to `/api/v1`: a client that doesn't use the new fields sees no change.

## Today

- **`service.turn`** (`campaign/service.py:232`) does the whole turn in one go, then commits:
  - streams the narration;
  - parses speaker segments, guards them, and adds ephemerals;
  - runs arrivals and "met";
  - runs one extraction call (`state_mod.build_prompt` / `parse` / `apply`).
  Nothing can be held back for the GM.
- **The stores** (`campaign/ports.py` `CampaignStore`; `files.py`, `pg.py`) keep campaigns, revisions, events and checkpoints. Postgres schema migrations are `campaign/db/migrations/versions/` (only `0001_campaigns.py` so far), run at startup (CAMPAIGN_POSTGRES_PLAN.md D-6).
- **Background work:**
  - A memory fold commits its own revision (`memory_folded`, `campaign/jobs.py`) after turns.
  - `before_turn` and `jobs.step_aside` make background work wait for a turn. There is no queue (#25).
- **The cast** (`campaign/cast.py`):
  - `RANK` (line 26) is side, associate and ephemeral; the player's member is the only core (line 507).
  - `CAST_ROLES` (`campaign/models.py:439`) already names `primary_ai`, but nothing uses it: the port (from Whimsy `857c994`) predates Whimsy's core AI.
- **Whimsy's core AI** (El-Iguana/companion, read at `77cb735`), the source for S-6:
  - built in `fbe2279` (#57): `services/cast.py` `core_ai`, `end_core` and the `change_cast` rules (lines 570–603, 720–791); `services/campaign_prompt.py` `compile_core` (line 858) and `keep_voice` (line 756); the turn's `mode`;
  - later fixes for it: #101 ("since you last spoke"), #114 (only what they witnessed), #123 and #155 (a prompt KoboldCPP can reuse), #148 (an opening paragraph about someone else goes to them), and SCENE_SYNC_PLAN.md D-16 (`scene_limits.calls_in`: a player calling someone in goes to the narrator).
  - The prompt's roster is `narrator.in_view` (line 247) and `compile_turn` (line 312).
  - The guard (`campaign/guard.py`) removes only what writes the player.
- **`branch`** (`service.py:408`) copies `scenario_id` and `player_id` from the original.
- **Tests:**
  - `.venv/bin/python -m unittest discover -s campaign/tests -t .`, on the file store;
  - `NE_PG_LIVE=1` also runs the store and API suites on a scratch Postgres in podman.
  - `openapi/v1.json` is checked for drift by `test_api.py`.
- **Not touched:**
  - `rhapsode/` and the older routes;
  - auth (jp-parent `docs/spec-shared-auth.md`, S-5 and S-6);
  - the player-safe view (#35, a separate spec), except that the new player-facing routes in S-7 are player-safe from the start.

## Decisions

- **D-1: Order: #34, then #32, then #33.** #34 unblocks Mythwarden's S2a part 2 (the owner's priority); the other two are smaller and independent. (Claude)
- **D-2: The turn splits into `generate` and `compose`.**
  - `generate` streams, parses, guards, and asks the extraction call for its proposal. It writes nothing.
  - `compose(state, segments, proposal, accept=None)` makes the events and the new state from a narration and a proposal: ephemerals, arrivals, met, the applied proposal, `scene_changed`.
  - A plain turn is `generate` + `compose` + commit, exactly as today. A draft stores what `generate` made. Approving composes again with the GM's segments and only the accepted changes.
  - One code path, so drafts can't drift from turns.
  - Cost if wrong: a refactor of the busiest function. S-1 checks it with every existing test before anything new.
  - (Claude)
- **D-3: A draft's changes are the proposal's items, each with a stable id** `<kind>:<n>`. The kinds:
  - who arrives and who leaves;
  - place and time;
  - discoveries;
  - who learned what;
  - feelings;
  - promotions suggested;
  - new ephemerals (from speaker tags).
  Each item has a one-line `summary` for the GM. Items that `state_mod.apply` would reject anyway are listed as `rejected` with the reason and can't be accepted. (Claude)
- **D-4: Drafts are stored by the campaign store,** with new port methods `save_draft`, `load_draft`, `list_drafts` and `delete_draft`.
  - The file store keeps them in `drafts/<id>.json` in the campaign's folder; Postgres in a new `drafts` table (migration `0002_drafts`) that goes with its campaign.
  - A draft survives a restart, so a GM can take their time.
  - Cost: one migration on the live database, which S-9 asks before running.
  - (Claude)
- **D-5: One open draft per campaign, and no expiry.**
  - A draft whose campaign has moved on is still readable, but marked `stale`.
  - Approving a stale draft is a revision clash, except as D-6 allows.
  - A new draft turn while one is open is refused: "Approve or reject the open draft first."
  - (Claude; answers #34's open point on expiry)
- **D-6: Approving rebases over memory folds.**
  - When every commit since the draft's base is a `memory_folded`, the draft composes onto the current state, since folds touch only memories and the summary. Any other commit is a clash.
  - Why: a fold from the previous turn often lands while the GM reads the draft, and refusing every such approval would make Approve mode unusable.
  - (Claude)
- **D-7: GM narration doesn't run the extraction unless asked** (`extract: false` by default).
  - The GM is saying exactly what happens, and the GM has `scene` and `cast` for state.
  - It saves a model call.
  - (Claude; answers #34's open point)
- **D-8: A held NPC is `CastMember.held = true`.**
  - The prompt lists held NPCs under "Voiced by the GM: never give them words or actions."
  - The guard removes any segment whose speaker resolves to a held member. This needs no model call, because segments already carry member ids.
  - `hold` and `release` are new `CastChange` actions. Holding the player's member is refused.
  - (Claude)
- **D-9: The core AI works as in Whimsy, started by the GM.** (owner, 2026-12-07)
  - **One at a time, for the current scene.** The GM promotes a present side character with a template; promoting another sends the first back to side.
  - **It ends by itself** when the scene changes, or when they leave, are sent away or archived: they go back to side. The next scene starts with none, and the GM picks again.
  - Each step is in the member's history, so rollback and branching undo it like any other change.
  - **Their own prompt:** their template, what they know (never the narrator's notes or anyone's secrets but their own), their memories and ties, the scene, and only the turns they witnessed; "since you last spoke" after a long silence.
  - **Who answers a turn:** `TurnRequest.mode` is `""` (the core AI when there is one, else the narrator), `"narrate"` (the narrator, no player action needed) or `"core"`. A player who calls in someone not present goes to the narrator. The narrator's prompt says the core AI is played separately, and code drops any line it writes for them; the core AI's turn keeps only their own lines.
  - The guard and the extraction run on a core AI's turn as on a narration.
  - **The model never makes or suggests a core AI;** only the GM does (the player can't, in Mythwarden).
  - **A held NPC (D-8) can't be the core AI,** and holding the core AI is refused: the GM sends them back to side first.
  - Why: it is the owner's choice, and it is built and played in Whimsy, so the port carries its fixes rather than finding them again. Cost: #32's "matters even when absent" is gone; a companion who matters across scenes is promoted again in each scene.
- **D-10: `assist` doesn't queue.**
  - It makes background work step aside, as a turn does, and has a 60 s timeout.
  - It is refused while that campaign's turn or draft turn is being written, so it can't race one.
  - The real queue is #25.
  - (Claude; answers #33's first open point)
- **D-11: The recap is at most 300 words,** cached in memory by `(campaign, through_seq)`, the last 100. It is built only from the player's events. (Claude; answers #33's second open point)
- **D-12: Every new route goes into `openapi/v1.json`, additively;** the drift test keeps it honest. (Claude)

## Open questions

The specs' open points are answered by D-5, D-7, D-10 and D-11; #32's by the owner (D-9). The owner can change any of them.

- **Q-1 (owner): port two more Whimsy core AI fixes now, or later?** S-6 ported Whimsy's core AI as first built (#57) with #111, #114, #148 and the call-in rule. Two of the fixes D-9 lists need Whimsy machinery narrative_engine doesn't have:
  - **#101 "since you last spoke"**: a core AI back after a long silence gets 2–4 notes on what they saw since. It needs Whimsy's catch-up step in the memory job (about 250 lines there).
  - **#123 and #155, a prompt KoboldCPP can reuse**: they lay the core AI's prompt out like Whimsy's narrator after its #122, which narrative_engine's narrator doesn't have either. Done alone, the two prompts would be laid out differently; done together, it is a change to both, and faster turns on long campaigns.
  Proposed: later, as their own issue, since nothing in S-7 to S-10 needs them. Nothing waits on the answer.
  **Answered 2026-12-08 (owner): later, as its own issue: #45.**
- **Q-2 (owner): should a held NPC's actions in plain prose be caught?** In S-8 the narrator never gave a held Mara a tagged line, but wrote her actions in untagged prose ("Her hand moves to one of the lanterns"). Code only drops tagged lines (D-8); catching prose would need a model call per turn, like the guard makes for the player's character. Proposed: leave it, since the GM approves drafts and can edit such a line out, and file an issue if Mythwarden's play shows it matters. Nothing in this plan waits on it.
  **Answered 2026-12-08 (owner): leave it.**
  - 2026-12-21 (#16): this is about actions only. Untagged *speech* that is plainly a held NPC's is taken out in code (`narrator._held_speech`), with no model call; speech that could be someone else's stays.

## Steps

### [x] S-1: The turn splits into generate and compose, with no change in behaviour
- Files: `campaign/service.py`.
- Interfaces:
  - `async generate(tenant, model, campaign_id, input, direction, context_tokens) -> AsyncIterator[dict]` yields `{"token"}`, then `{"generated": Generated}`, or `{"error"}`;
  - `Generated` holds `base_revision`, `input`, `note`, `raw`, `segments`, `tidied`, `proposal`, `raw_proposal`, `lore_ids`, `prompt_tokens`;
  - `compose(p, generated, segments=None, accept=None) -> (events, state, report)`.
- Check: every existing test passes unchanged, on files and with `NE_PG_LIVE=1`; `openapi/v1.json` is unchanged.
- Needs: nothing.
- Ticket: #36
- Done 2026-12-07: unittest → 161 passed (36 skipped); `NE_PG_LIVE=1` → 236 passed; `openapi/v1.json` unchanged. Breaking `compose`'s apply fails 3 tests, skipping `generate`'s cast pass fails 1.

### [x] S-2: Drafts in both stores
- Files: `campaign/ports.py`, `campaign/files.py`, `campaign/pg.py`, `campaign/db/migrations/versions/0002_drafts.py`, `campaign/models.py` (`Draft`), `campaign/tests/store_contract.py`.
- Interfaces:
  - `Draft {id, campaign_id, base_revision, input, direction, segments, changes, generated, created_at}`;
  - the port methods of D-4.
  - Deleting a campaign deletes its drafts, and rollback and branch leave them alone.
- Check: the store contract tests on both stores (`NE_PG_LIVE=1`): save, load, list, delete, one per campaign, gone with the campaign, and a migration from 0001.
- Needs: S-1.
- Ticket: #37
- Done 2026-12-07: unittest → 168 passed (40 skipped); `NE_PG_LIVE=1` → 243 passed, including 0001 → 0002 → 0001 with a campaign kept. Removing the one-draft rule fails a test in each store.

### [x] S-3: Draft turns, approve and reject
- Files: `campaign/models.py` (`TurnRequest.draft`, `DraftApproval`), `campaign/service.py`, `campaign/api.py`, `openapi/v1.json`, `campaign/tests/test_drafts.py`.
- Interfaces:
  - `POST …/turn` with `draft: true`; `done` carries `draft_id`, `segments`, `changes` and `stale: false`;
  - `GET …/drafts`, `GET …/drafts/{id}`;
  - `POST …/drafts/{id}/approve` `{segments?, accept: [ids]}` → the same body as a turn's `done`;
  - `POST …/drafts/{id}/reject` → `{ok}`.
- Values: D-3, D-5, D-6. Edited segments are re-guarded; one that names the player as speaker is refused with "The GM can't write the player's words."
- Check, `test_drafts.py`:
  - a draft adds no event and leaves `state_revision`;
  - approve with an edit and half the changes commits exactly those;
  - approve after another turn is a clash, after only a fold it isn't (D-6);
  - reject leaves nothing;
  - a second draft turn is refused;
  - a marker in a draft never reaches the view, `player_events`, the export without secrets, or a later prompt.
- Needs: S-2.
- Ticket: #38
- Done 2026-12-07: `test_drafts.py` 8 passed, on files and on Postgres (added to `test_on_pg`); whole suite 176 passed (40 skipped), `NE_PG_LIVE=1` 259 passed. Breaking the fold rule, the guard on edits, the change filter or the refused voices each fails a test. `openapi/v1.json` regenerated: 4 new paths and `TurnRequest.draft`, nothing removed.

### [x] S-4: GM narration and held NPCs
- Files: `campaign/models.py` (`CastMember.held`, `GmNarration`), `campaign/cast.py`, `campaign/narrator.py`, `campaign/guard.py`, `campaign/service.py`, `campaign/api.py`, `openapi/v1.json`, `campaign/tests/test_gm.py`.
- Interfaces: `POST …/narration` `{segments: [{member_id, text}], extract: false}` → as a turn's `done`; `cast/{member}` actions `hold` and `release`.
- Values: D-7, D-8.
- Check, `test_gm.py`:
  - GM narration commits with `source: "gm"`, and its speakers arrive and meet the player;
  - a segment for the player is refused;
  - with an NPC held, `preview` shows the held line and a scripted model that voices them has that segment removed;
  - release restores them.
- Needs: S-1.
- Ticket: #39
- Done 2026-12-07: `test_gm.py` 5 passed, on files and on Postgres; whole suite 181 passed (40 skipped), `NE_PG_LIVE=1` 269 passed. Taking out the removal of held lines fails 2 tests, the held line in the prompt 1. `openapi/v1.json`: `POST …/narration`, `CastMember.held`.

### [x] S-5: Branches with their own scenario and player character
- Files: `campaign/models.py` (`BranchRequest`), `campaign/service.py`, `openapi/v1.json`, `campaign/tests/test_api.py`.
- Check: a branch given `scenario_id` and `player_id` reads them (its view and its next `preview`); an id not in the project is refused; without them it behaves as today.
- Needs: nothing.
- Ticket: #40
- Done 2026-12-07: `test_api` 14 passed (a new branch test); whole suite 182 passed (40 skipped), `NE_PG_LIVE=1` 271 passed. Ignoring the given scenario fails the test.

### [x] S-6: A core AI for the scene (#32, as Whimsy's)
- Files: `campaign/cast.py` (`core_ai`, `end_core`, `change_cast`, the scene change), `campaign/narrator.py` (`compile_core`, `keep_voice`, the narrator's "played separately" line), `campaign/models.py` (`TurnRequest.mode`), `campaign/service.py` (choosing the voice; `mode` in drafts too), `campaign/start.py` `initial_state`, `openapi/v1.json`, `campaign/tests/test_core_ai.py`.
- Interfaces:
  - `POST …/cast/{member}` `{action: "promote", tier: "core"}` and `{action: "demote"}` (back to side);
  - `TurnRequest.mode`: `""`, `"narrate"`, `"core"`; a turn's `done` names its `voice` (member id, or `""` for the narrator);
  - a scenario's `initial_state.core_ai_id`: a template id for the opening scene, used only if that character starts present, else left out with a note in the `campaign_created` event.
- Values, wording from Whimsy: "only a side character can be the core AI: promote them to side first"; "<name> has to be in the scene to be its core AI"; "the core AI needs a template"; "<name> is held by the GM: release them first".
- Port from Whimsy as code, adapted to narrative_engine's names (template for card, `Catalog` for the library). Each later fix comes with Whimsy's test for it.
- Check, `test_core_ai.py`:
  - promote, then promote another: one core AI, the first back to side;
  - a scene change, leaving and archiving each end it; rollback brings it back;
  - refused: absent, no template, an associate, a held NPC, holding the core AI;
  - their prompt (`preview` with `mode: "core"`) has their template and known lore, and a marker in narrator-only lore, another's secret, and a turn they didn't witness is absent;
  - Send with a core AI goes to them; "narrate" goes to the narrator; calling in someone absent goes to the narrator;
  - the narrator's lines for the core AI are dropped, and the core AI's turn keeps only theirs;
  - `core_ai_id` at start, present and absent.
- Needs: S-1, S-4 (held NPCs).
- Ticket: #41
- Done 2026-12-07: `test_core_ai.py` 12 passed, on files and on Postgres; whole suite 193 passed (40 skipped), `NE_PG_LIVE=1` 293 passed; rhapsode's tests pass. Eight deliberate breakages (named turns, the summary rule, the narrator dropping the core AI's lines, the call-in rule, leaving ends it, the opening retag, a new scene ends it, the knowledge filter) each fail a test. Not ported: see Q-1.

### [x] S-7: Write for me, suggestions and the recap (#33)
- Files: `campaign/service.py`, `campaign/narrator.py` (the player-view prompt), `campaign/api.py`, `openapi/v1.json`, `campaign/tests/test_assist.py`.
- Interfaces: `POST …/assist` `{kind: "write"|"suggest", input}`; `GET …/recap?through_seq=`.
- Values: D-10, D-11. `suggest` returns 3 moves of at most 120 characters each.
- Check, `test_assist.py`:
  - `write` respects each combination of `control`, and refuses when nothing is allowed;
  - a narrator-only entry and an NPC secret never appear in an answer (a model double that echoes its prompt);
  - neither route changes `state_revision` or adds an event;
  - `assist` is refused mid-turn.
- Needs: nothing.
- Ticket: #42
- Done 2026-12-07: `test_assist.py` 6 passed, on files and on Postgres; whole suite 199 passed (40 skipped), `NE_PG_LIVE=1` 305 passed; rhapsode's tests pass. Six deliberate breakages (the facts filter, player events only, the control filter, the busy refusal, the cache, a turn marking its campaign) each fail a test.

### [x] S-8: A live check on the GPU (ask the owner first)
- What: `eval/campaign/` gets a `gm.json` script on Lantern Harbor, run against KoboldCPP:
  - a draft turn, approved with an edit and one change refused;
  - a rejected draft;
  - GM narration;
  - two turns with Mara held (she must not speak);
  - Mara made core AI: two turns to her, one "narrate", then a scene change that ends it;
  - `write` and `suggest`;
  - a recap.
- Check: the run passes its asserts, and the outputs are read: the held NPC never speaks; Mara as core AI speaks only for herself and knows nothing from turns she missed; the recap holds nothing the player didn't see.
- Needs: S-3 to S-7. **Uses the shared GPU: ask first, with KoboldCPP idle.**
- Ticket: #43
- Done 2026-12-08 (owner approved the GPU use): `eval/campaign/gm.py` on cydonia-24b, context 16384, three runs, all 19 steps' asserts passed each time. Reading the first two found four faults, fixed and tested (D-30, D-31): Write for me answered with its instructions; a suggestion was the preamble; the recap began "Here is a recap: **Recap:**" and called Wren "him"; the core AI tagged itself "[Mara Vells]", which made a new member. The third run's output is right: the held Mara never speaks in a tagged line (but see Q-2); Mara as core AI speaks for herself and uses only what she saw and her own secrets; the recap holds only what Wren saw. Suite after the fixes: 203 passed (40 skipped), `NE_PG_LIVE=1` 313 passed.

### [x] S-9: Run it on this machine (changes the running service and the database: ask first)
- What:
  - rebuild the `narrative_engine` container. At startup it runs migration `0002_drafts` on `narrative_engine` in `jotunheim`;
  - check `/api/health`, and that Mythwarden's checks still pass (`checks/play.mjs all` on `mw-test`).
- To undo: the previous image, then `alembic downgrade 0001`, which drops the `drafts` table.
- Check: the migration is at 0002, the health is green, and Mythwarden's suite passes.
- Needs: S-8.
- Ticket: #43
- Done 2026-12-08 (owner approved): the previous image is kept as `localhost/narrative_engine:pre-drafts-0001`; `./run-podman.sh --rebuild` from 6ced368. The schema `narrative_engine` went from 0001 to 0002, and the `drafts` table is there. The container is healthy (its healthcheck `/api/kobold/status` 200; `/api/health` doesn't exist, see D-32); `GET /api/v1/projects/mw-test/campaigns` 200; the new routes are served. Mythwarden's `checks/play.mjs all` through Caddy on `mw-test` PASS (86 ok, as before).

### [ ] S-10: Docs and the specs closed
- Files: `README.md`, `CLAUDE.md` (the new routes and the turn's two halves), and this plan.
- Check: on the merge, #22, #32, #33 and #34 close with the merge commit; Mythwarden's #55–#57 get a comment that they can start.
- Needs: S-1 to S-9.
- Ticket: #44

## Likely failures

1. **A memory fold lands while the GM reads a draft.**
   - Expected: approve rebases (D-6); a real turn in between is a clash.
   - Checked: S-3.
2. **The refactor changes a turn's output subtly** (event order, `present`, what ends up in provenance).
   - Expected: S-1 changes nothing. The acceptance test compares whole event lists.
   - Checked: S-1, with the existing tests unchanged.
3. **The GM's edited text writes the player.**
   - Expected: the guard runs on edited segments, as on the model's, and a segment naming the player as speaker is refused.
   - Checked: S-3.
4. **A held NPC still speaks,** because the model names them in prose without a tag.
   - Expected: tagged segments are removed. Untagged speech attributed to them by `_carry_speakers` is removed too.
   - Checked: S-4 with a scripted model, and S-8 live.
5. **The narrator still voices the core AI** in prose without a tag.
   - Expected: `keep_voice` drops lines attributed to them, as Whimsy does.
   - Checked: S-6 with a scripted model, and S-8 live.

## Not doing

- The player-safe view and secrecy tests (#35), and auth (jp-parent spec S-5, S-6).
- A generation queue (#25).
- Several players (#19).
- Mythwarden's side: its S2a part 2, "Make core AI for this scene", and the helper bar. Mythwarden's Core circle in GM Setup (S1a D-9) allows several NPCs; it will need to become one core AI for the opening scene. Those are Mythwarden's own plans.
- Whimsy's general fixes since the port that aren't about the core AI.

## Decided while building
- **D-13: `compose` works the narration's cast changes out again from the base state,** rather than reusing what `generate` worked out for the extraction prompt. Why: a draft may be approved over a later memory fold (D-6), so it has to start from the current state; the extraction names people by name, never by id, so nothing in a proposal points at `generate`'s copy. Cost: new ephemerals get different ids from the ones the extraction saw, which nothing reads. (Claude)
- **D-14: `compose` takes the proposal to apply, not a list of accepted ids.** S-3 builds that proposal from the GM's choices. Why: `state_mod.apply` already checks a proposal whole, so a filtered proposal goes through the same checks. (Claude)
- **D-15: The one-draft rule is in the stores, not the service.** Postgres keys `drafts` by campaign, and saving a second draft is refused in the same statement; the file store checks under the campaign's lock. Why: two draft turns sent at once both pass a check in the service. Cost: none. (Claude)
- **D-16: A new voice in a draft is a change of its own (`ephemeral:n`).** Refused, the speaker's lines stay, as an anonymous voice, and no cast member is made. A speaker the GM adds in an edit joins as an ephemeral without being listed, since the GM wrote them in. (Claude)
- **D-17: Whether a change would be refused is checked one change at a time,** by composing the turn with that change alone. Approving applies the accepted changes together, and anything the engine then refuses is logged in the turn's `state_update` as for any turn. Why: no model call, and the reasons are the engine's own. Cost: a rare pair, such as the same person arriving and leaving, shows as acceptable here and is refused on approval. (Claude)
- **D-18: A draft's view leaves out what the model wrote before the guard** (`generated` holds it for composing). A draft's `done` lists its changes as objects, where a turn's `done` lists accepted changes as lines. (Claude)
- **D-19: The GM's own narration isn't guarded;** only a segment for the player is refused. The GM is a person and decides what the story says; the guard is there to stop the model deciding for the player. A GM's edit of a draft is still guarded (S-3), as the plan says, because it starts from the model's text. (Claude)
- **D-20: Events get a fifth source, `gm`,** for the GM's narration. Clients that list sources see a new value. (Claude)
- **D-21: Held NPCs are named twice in the prompt:** in the scene layer and in the closing note, where small models follow instructions best (Whimsy's boundary note found the same). The GM's narration may voice a held NPC. (Claude)
- **D-22: A branch's player character is meant as the same character (Mythwarden's copy of the persona),** so the cast's player member is kept as it was, name included. An unknown scenario or player is 404, as when a campaign is created; a scenario for another world is refused. (Claude)
- **D-23: A core AI who missed part of the story gets no summary at all.** Whimsy gives them the finished scenes they were in instead (its #99 scene records), which narrative_engine doesn't keep. Cost: such a core AI has only their notes, ties and the turns they witnessed. (Claude)
- **D-24: A core AI's turn is guarded with them as the writer,** using their template's pronouns (they/them when it has none), as Whimsy does, so their "she" isn't taken for the player's. (Claude)
- **D-25: A core AI who leaves in a turn (the extraction's `left`) stops being the core AI in the same turn,** and the turn's changes say so. Whimsy ends it when the GM moves them; narrative_engine's extraction can move them too. (Claude)
- **D-26: A scenario's `core_ai_id` who doesn't start in the opening scene is left out,** with a note in the `campaign_created` event's `core_ai_note`, as Whimsy's import does. (Claude)
- **D-27: The player helpers' prompt is built in a module of its own (`campaign/assist.py`) from an allow-list,** not from the narrator's prompt with parts taken out: the player character without their secrets, place and date, the names of who is here, the facts the player knows, and the story as the player saw it. Why: a new field in the narrator's prompt can't leak into it. Cost: Write for me doesn't see NPC descriptions or the narrator's style notes. (Claude)
- **D-28: `write` enforces `control` in code as well as in the prompt** where it can be checked: quoted words go when dialogue is off, and only quoted words stay when dialogue is the only thing on. Thoughts can't be told apart from actions in code, so for those the prompt is the only guard. (Claude)
- **D-29: The recap is cached by the ids of the events it was made from,** not by `through_seq` alone, so a rollback that undoes turns can't serve a recap of them. A timeout or empty answer isn't cached. (Claude)
- **D-30: Write for me and suggestions go to the model as chat messages,** the rules in a system message as the narrator's are, not as one prompt through `generate_answer`. Why: in S-8 the model echoed the rules back when they came as a user prompt, and followed them as a system message. Answers lose a preamble, labels and markdown (`assist.unwrap`); a `write` that still echoes the rules is tried once more, then refused (`ASSIST_ECHO`), and a suggestion that does is dropped. The recap stays on `generate_answer` (it worked) and now carries the player's pronouns. Cost: an answer that uses an instruction word in earnest ("in character") is retried. (Claude)
- **D-31: On a core AI's turn, a tag one letter from their name that names nobody in the cast is theirs** (`narrator.near_name`: a letter added, dropped or changed, or a trailing "'s"; names of at least 4 letters). Why: S-8's "[Mara Vells]" made a new member and a promotion suggestion. Cost: a new person whose name is one letter from the core AI's is read as them on that turn. (Claude)
- **D-32: S-9's health check is the container's own** (`/api/kobold/status`, and a campaign read on `mw-test` for the database), since narrative_engine has no `/api/health`; the plan named it wrongly. To undo S-9 the order matters: `alembic downgrade 0001` from the new image first, then `localhost/narrative_engine:pre-drafts-0001`, because the old image refuses to start on a schema it doesn't know (`SchemaTooNew`). (Claude)

