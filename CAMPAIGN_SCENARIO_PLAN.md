# A campaign keeps the scenario it started from

Status: approved 2026-12-15 (owner)

A campaign today stores only its scenario's id. Edit the scenario and nothing records what a running
campaign began with; delete it and the campaign can't say. The owner wants the scenario as a reference
point on each campaign (2026-12-15): what it started from, beside any later campaigns from the same
scenario with the same character. narrative_engine keeps a copy of the scenario at campaign start and
serves it; Whimsy shows it (JotunheimPress/whimsy `CAMPAIGN_SCENARIO_PLAN.md`).

## Today
- `service.start` (`campaign/service.py:104`) builds the state and cast from the scenario, then writes
  `campaign_created` (payload: `world_id`, `scenario_id`, `player_id`, maybe `core_ai_note`) and one
  event per opening line (`OPENING_EVENTS`: narration, note, setup). `Campaign` (`campaign/models.py:444`)
  holds `scenario_id` only.
- Every turn `load` (`service.py:75`) reads the **live** scenario: its description (the premise in the
  world layer), lore and scene buttons. The opening, setup, starting cast, place and date were copied once.
- `branch` (`service.py:1500`) copies the timeline up to a revision, `campaign_created` included.
- `GET /campaigns/{id}` (`service.view`) is the player's view, fetched after every turn and once per
  campaign by Whimsy's list. `player_events` keeps only `text`/`segments` of each event.
- The player-view export (`campaign/export.py:88`) keeps the **whole payload** of each kept event,
  `campaign_created` included.
- `campaign/files.py:306` and `campaign/pg.py:174` make a `campaign_created` for imported campaign files.
- Must not change: what a turn reads, the opening's events, `Campaign`'s fields, export format v1.

## Decisions
- **D-1: the copy goes in `campaign_created`'s payload, as `scenario`.** The first event never changes,
  branches already copy it, and both stores keep it with no schema change. A `Campaign` field would ride in
  every campaign list. Cost if wrong: moving it later means reading two places. (Claude)
- **D-2: turns don't change.** The live scenario is still read each turn; the copy is a reference only.
  The owner asked for a reference point, not frozen campaigns. (Claude)
- **D-3: player-safe by default.** The new route leaves out AI-only setup lines and lore that isn't
  public unless `secrets=true`, the export's rule. An imported adventure pack's setup is spoilers for its
  player; the owner can still choose to see it. (Claude)
- **D-4: "changed" compares content,** the scenario without `id`, `project_id`, `created_at`,
  `updated_at` and `pack`. Whimsy re-saves scenarios without edits (cast membership), so `updated_at` would
  say changed when nothing was. (Claude)
- **D-5: campaigns started before this have no copy.** The route says so (`started_from: null`) and
  still gives the current scenario; nothing is back-filled, since the scenario may have changed since.
  (Claude)
- **D-6: a branch keeps its original's copy** (it is the same story's start); `current` is the branch's
  own `scenario_id`. (Claude)
- **D-7: a route of its own, not more of `view`.** `view` is fetched after every turn and per campaign
  in a list; the copy can be several KB of opening and lore. (Claude)

## Open questions
None.

## Steps
### [x] S-1: a new campaign keeps a copy of its scenario
- Files: `campaign/service.py` (`start`), `campaign/tests/test_campaign_scenario.py` (new).
- Interfaces: `campaign_created.payload["scenario"] = {"copy": <Scenario.model_dump(mode="json")>,
  "names": {template_id: name}}` for `scenario.cast + scenario.members`; names from the templates loaded
  at start, so a later deleted template still has its name. No `scenario` key without a scenario.
- Check: `.venv/bin/python -m pytest -q campaign/tests/test_campaign_scenario.py`: a started campaign's
  first event has the copy and names; one started without a scenario has no key; a branch's first event
  has the original's copy.
- Needs: nothing.
- Ticket: #140
- Done 2026-12-15: pytest campaign/tests/test_campaign_scenario.py → 5 passed; full suite 1196 passed, 64 skipped

### [x] S-2: `GET /campaigns/{id}/scenario` serves it
- Files: `campaign/service.py` (`scenario_view`), `campaign/api.py`, `openapi/v1.json`
  (`.venv/bin/python -m campaign.api > openapi/v1.json`), the test file from S-1.
- Interfaces: `GET /api/v1/projects/{project_id}/campaigns/{campaign_id}/scenario?secrets=false`,
  operation_id `campaign_scenario`, returns
  `{"started_from": {…copy…, "names": {…}} | null, "current": {"id", "name", "updated_at"} | null,
  "changed": bool, "deleted": bool, "secrets_included": bool}`.
- Values: without `secrets`, `started_from.opening` has no `note_ai` lines and gets
  `"setup_hidden": <how many were left out>`; `started_from.lore` keeps only `visibility == "public"`
  entries and gets `"lore_hidden": <count>`. `changed` per D-4 (false when either side is missing);
  `deleted` when the campaign has a `scenario_id` and the catalog doesn't. A campaign with no
  scenario: `started_from` and `current` null, both flags false. Unknown campaign: 404.
- Check: the tests: player view drops setup and non-public lore and counts them; `secrets=true` keeps
  them; an edited scenario reads `changed: true`, a re-save with no edit `false`; a deleted one
  `deleted: true` with the copy still served; an old campaign (no key) `started_from: null` with
  `current` set. `test_api`'s spec check passes (no drift).
- Needs: S-1.
- Ticket: #141
- Done 2026-12-15: pytest campaign/tests/test_campaign_scenario.py campaign/tests/test_api.py → 32 passed (spec regenerated)

### [x] S-3: the player-view export doesn't carry the copy's secrets
- Files: `campaign/export.py`, the test file from S-1.
- Values: without `secrets`, a `campaign_created` event's `payload.scenario` is replaced by the S-2 player
  view of the copy (setup lines and non-public lore out). With `secrets`, unchanged. Format stays v1
  (an added payload key).
- Check: a test exports a campaign whose scenario has a setup line and narrator-only lore: neither text
  is anywhere in the player-view file; both are in the `secrets=True` one.
- Needs: S-1, S-2 (shares its filter).
- Ticket: #142
- Done 2026-12-15: pytest campaign/tests/test_campaign_scenario.py → 13 passed; full suite 1204 passed, 64 skipped

### [x] S-4: docs, then the running container (changes a running service: ask first)
- Files: `CLAUDE.md` (the campaign section: the copy, the route, D-2), this plan's ticks.
- Check: full suite `.venv/bin/python -m pytest -q` passes; after `./run-podman.sh --rebuild` (image tagged
  `pre-campaign-scenario` first; undo: retag it `latest` and rerun `./run-podman.sh`), a campaign started in
  Whimsy answers `GET …/scenario` with its copy, and one started before answers `started_from: null`.
- Needs: S-1–S-3.
- Ticket: #143
- Done 2026-12-15: full suite 1204 passed, 64 skipped; rebuilt (rollback `localhost/narrative_engine:pre-campaign-scenario`), health OK; a campaign started in Whimsy answered `…/scenario` with its copy (the setup only with `secrets`), and Haldon's, started before, answers `started_from: null` with its current scenario

## Likely failures
1. A scenario with a long opening and many lore entries → the first event grows by tens of KB → fine for
   both stores; S-1's test uses a 40-entry lore list and checks the campaign loads and lists as before.
2. An imported campaign file (`campaign/castimport.py`; `files.py`, `pg.py` make their own `campaign_created`) → no copy →
   served as D-5's old campaign; S-2's old-campaign test covers the shape.
3. `payload.scenario` mistaken for live data by code that reads `campaign_created` (`core_ai_note`
   readers) → nothing reads unknown keys today; S-1's check runs the full turn suites after the change.
4. A rollback to revision 1 or earlier → `campaign_created` is revision 1 and is never cut; S-1's test
   rolls back to 1 and reads the copy.
5. A scenario saved with a validation change since (an old copy that no longer validates) → the copy is
   served as stored JSON, never re-validated; S-2 reads it as a dict.

## Not doing
- Frozen campaigns (turns reading the copy instead of the live scenario).
- Back-filling copies for campaigns started before S-1.
- Restoring a scenario from a campaign's copy (a later "save as scenario" could use S-2).
- The Whimsy side: JotunheimPress/whimsy `CAMPAIGN_SCENARIO_PLAN.md`.

## Decided while building
- **D-8: the player's view also leaves out the copy's `initial_state`.** It can hold
  `undiscovered_secret_ids` and the seed's notes toward the player, which are the narrator's. Cost if
  wrong: a client that wants the starting state asks with `secrets=true`. (Claude, S-2)
- **D-9: the export keeps the copy's shape (`{copy, names}`), filtered, not S-2's flat view.** The campaign
  file import (`castimport`) keeps exported events as they are, so an imported campaign's first event is
  read by S-2 as its copy: the player's version of it. `scenario_view` ignores a payload not in that
  shape. Cost if wrong: an imported campaign shows no copy. (Claude, S-3)
