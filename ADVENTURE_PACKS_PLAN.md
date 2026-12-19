# Adventure packs as things of their own

Status: approved 2026-12-13

A scenario with a world can be made into an adventure pack: it gets a name, a line or two about it, and whether
its persona (and their secrets) go with it, and every export is built from it as it is then. An imported pack
stays one thing: every item it brought in carries the import's id, so a frontend can list imported packs and
delete one, with the campaigns started from it, in one call. Asked for by the owner on 2026-12-13 for Whimsy V2
(JotunheimPress/whimsy `ADVENTURE_PACKS_PLAN.md`, which builds the pages on these routes).

## Today

- `campaign/adventure.py` reads and writes the `whimsy_adventure` v1 format. `export_scenario` (line 266) takes
  `player` and `player_secrets` per call, and gives every export a new random `pack_id`. The manifest's `name`
  is the scenario's name.
- `import_pack` (line 466) adds the world, scenario, templates and persona as new items. Only the world is
  marked, with `World.extra["adventure_pack"] = {"pack_id"}` (`KEY`, line 58), which `seen_before` reads.
- The routes are `POST /imports/adventure[?dry_run=true]` and `GET /scenarios/{id}/adventure` (lines 492–520).
- Deletes live in `campaign/service.py` (lines 1531–1577). `delete_template` drops the template's chats and
  removes it from casts. `delete_player` refuses while a campaign uses the player. `delete_world` refuses
  while the world has scenarios. Campaigns are deleted with `DELETE /campaigns/{id}` (`campaign/api.py:263`).
- Every catalog model has `extra`. The export writes `extra` as `{}` for worlds, scenarios and personas, and a
  template's export uses only `extra.card`, so nothing added under another key leaves in a pack.
- Must not change: the pack format that companion reads, and the routes as they behave today when called
  without the new fields.

## Decisions

- **D-1: A pack is a live designation on a scenario, stored in narrative_engine.** (owner) It's a new field,
  `Scenario.pack: Optional[PackOffer]`. Each export builds from the scenario as it is at that moment. Storing it
  here, rather than in Whimsy, means Mythwarden or any other frontend sees the same packs. Cost if wrong: a pack
  can't be frozen while its scenario keeps changing.
- **D-2: `PackOffer` is `{pack_id, name, about, persona, persona_secrets, created_at, updated_at}`.** (Claude)
  - `pack_id` is made once, when the pack is made, and every export uses it. So an importer bringing in a
    later export of the same pack hears "you have imported this pack before".
  - `name` and `about` go into the manifest. `about` is a new manifest key; companion ignores keys it
    doesn't know.
  - Cost if wrong: an old copy and a new copy of the same pack both say "seen before", which is true.
- **D-3: Every imported item is tagged.** (Claude)
  - The tag is `extra["adventure_pack"] = {pack_id, import_id}` on the world, scenario, templates and persona.
    It's the same key the world uses today. `import_id` is new for each import, so two copies of a pack are
    two imports.
  - The world's tag also carries `name`, `about` and `imported_at`, for the list.
  - Cost if wrong: none outside narrative_engine; the tag never leaves in an export (see Today).
- **D-4: Deleting an import removes what it brought in and the campaigns started from it, except what is in
  use outside it.** (owner: "items and campaigns", items reused elsewhere kept and named)
  - **Gone:** every item with the import's `import_id`, and every campaign whose scenario is the import's
    scenario.
  - **A campaign is from the pack** if its `scenario_id` is the import's scenario, or if it has no scenario
    and its `world_id` is the import's world.
  - **Kept:** an item that anything outside the set refers to:
    - a world's cast;
    - a scenario's `world_id`, `cast`, `members` or `player_id`;
    - a campaign's `world_id` or `player_id`;
    - a chat with the template or persona.
  - This is repeated until nothing changes. Example: a scenario of the owner's own in the pack's world keeps
    that world, and the world's cast with it.
  - Being the persona in use is not a reason to keep: `delete_player` clears it.
  - Cost if wrong: a character someone only looked at, but never used, goes with the pack.
- **D-5: An import made before D-3 is listed and deletable as well.** (Claude)
  - It is found by its world's tag, and its id is `w-<world id>`.
  - It holds the world, the world's scenarios, and the templates and personas they name. D-4's keep rule
    applies.
  - Cost if wrong: a scenario someone made later in an imported world goes with it. The dry run lists it
    first.
- **D-6: Deletion happens in narrative_engine, in one call, with a dry run** that gives the same lists without
  changing anything. The frontend shows those lists and asks before deleting. (Claude)
  - Order: campaigns, scenario, persona, templates, world.
  - A failure partway returns what was deleted so far and what wasn't. A second call finishes the job, since
    what's left still carries the tag.
  - Cost if wrong: a crash partway leaves part of a pack until it's deleted again.
- **D-7: The new export arguments are optional.** (Claude) With no `player` argument, a scenario that has a
  `pack` exports by its settings. Calls that pass `player` behave as today. Cost if wrong: none.

## Open questions

None.

## Steps

### [x] S-1: A scenario can be made into a pack, changed, and unmarked; export follows it
- Files:
  - `campaign/models.py`: `PackOffer` and `Scenario.pack`.
  - `campaign/adventure.py`: export reads `pack`.
  - `campaign/api.py`: the new routes.
  - `campaign/tests/test_adventure.py`.
- Interfaces:
  - `PUT /scenarios/{id}/pack` with body `{name, about, persona, persona_secrets}` returns the scenario's
    `pack`. It keeps `pack_id` and `created_at` when the pack already exists.
  - `DELETE /scenarios/{id}/pack` returns `{ok}`.
  - `GET /scenarios/{id}/adventure` with no `player` argument uses `pack`'s settings, `pack_id`, `name` and
    `about`.
  - A scenario's ordinary PUT keeps `pack` when the body leaves it out.
- Values:
  - `name` is 1–80 characters, trimmed; `about` is at most 600 characters.
  - 422 "a scenario needs a world to be an adventure pack".
  - 422 "this scenario has no persona to include" when `persona` is true and `player_id` is empty or gone.
- Check: `.venv/bin/python -m unittest campaign.tests.test_adventure` passes, with new tests showing:
  - two exports of one pack share `pack_id` and carry `about`;
  - an edit to the scenario after making the pack appears in the next export;
  - an imported copy has no `pack`.

  `openapi/v1.json` is regenerated (`.venv/bin/python -m campaign.api > openapi/v1.json`), and the whole
  suite passes (`.venv/bin/python -m unittest discover -s campaign/tests -t .`). S-2 and S-3 also end with
  both.
- Needs: nothing
- Ticket: #112
- Done 2026-12-13: `unittest campaign.tests.test_adventure` → 29 OK (7 new, 4 mutants caught); campaign 566 OK (45 PG skipped), chat and rhapsode OK; openapi regenerated
### [x] S-2: Every imported item names its import, and imports can be listed
- Files: `campaign/adventure.py`, `campaign/api.py`, `campaign/tests/test_adventure.py`
- Interfaces:
  - The import report adds `import_id`.
  - `GET /packs` returns `{made: [...], imported: [...]}`:
    - each `made` row is `{scenario_id, scenario, world_id, world, persona_name, pack}`;
    - each `imported` row is `{import_id, pack_id, name, about, imported_at, world_id, scenario_id,
      player_id, counts: {characters, persona}}`.
  - Imports from before D-3 are listed by D-5.
- Check: tests that show:
  - after an import, every new item carries the tag;
  - two imports of one file are two rows;
  - a world tagged the old way is listed with id `w-<world id>`.
- Needs: S-1
- Ticket: #113
- Done 2026-12-13: `unittest campaign.tests.test_packs` → 6 OK (3 mutants caught); campaign suite OK (45 PG skipped); openapi regenerated
### [x] S-3: An import can be deleted, with a dry run
- Files: `campaign/adventure.py` (or a new `campaign/packs.py` if it passes ~150 lines), `campaign/api.py`, tests.
- Interfaces: `DELETE /imports/adventure/{import_id}[?dry_run=true]` returns:

  ```
  {"delete": {"campaigns": [{id, name}], "world": {id, name}|null, "scenarios": [{id, name}],
              "characters": [{id, name}], "persona": {id, name}|null},
   "keep": [{"kind", "id", "name", "reason"}],
   "done": bool, "failed": [{kind, id, error}]}
  ```

  Unknown `import_id` gives 404.
- Values: `reason` wording:
  - "in another world's cast";
  - "in your scenario <name>";
  - "in your campaign <name>";
  - "has chats".
- Check: tests for each keep rule in D-4, the old-style import (D-5), a dry run that changes nothing, a second
  call after a failure partway, and an import whose items were already deleted by hand.
- Needs: S-2
- Ticket: #114
- Done 2026-12-13: `unittest campaign.tests.test_packs` → 14 OK (5 mutants caught); campaign suite OK; `NE_PG_LIVE=1 unittest campaign.tests.test_on_pg` OK, now with test_adventure and test_packs; openapi regenerated
### [x] S-4: Live (running service: ask)
- Rebuild and restart the `narrative_engine` container on the merged code.
- Undo: restart it on the image it ran before (tag it `:pre-packs` first).
- Check: `GET /api/v1/projects/<owner's V2 project>/packs` lists Haldon Legacy under `imported`, with id
  its import id.
- Needs: S-3, merged
- Ticket: #115
- Done 2026-12-14: rebuilt on `ab79b88` (old image kept as `localhost/narrative_engine:pre-packs`). `GET …/packs` on the owner's V2 project lists Haldon Legacy under `imported` as its import id; its dry run names the world, The First Legacy and 16 characters, and no persona (D-15)
## Likely failures

1. A scenario saved by a frontend that doesn't know `pack` → the field is kept → S-1's PUT test.
2. A pack whose persona was deleted after it was made with `persona: true` → the export says "this scenario has
   no player character to include", and `GET /packs` shows `persona_name` empty, so the frontend can say so → S-1.
3. A campaign from the pack that uses the pack's persona → the campaign goes first, so `delete_player` doesn't
   refuse → S-3.
4. A template in two imports of the same pack → impossible, since each import makes new ids. Imported, then
   added by hand to a second import's world → kept ("in another world's cast") → S-3.
5. A large library (hundreds of scenarios and chats) → one pass over each list per round of D-4, no per-item
   requests → S-3 test with 300 items stays under a second.

## Not doing

- Frozen snapshots of a pack, or updating an imported pack in place from a newer file.
- Continue-mode packs (a campaign's story in the pack).
- Deleting a pack you made from the list deletes nothing but the designation; the scenario stays.

## Decided while building
- **D-8: Refusals are 400, not the 422 S-1 named.** `set_pack` raises `Refused`, which the API maps to 400 like
  every other refusal here; 422 stays FastAPI's for a body that doesn't parse. Cost if wrong: none; the message
  is the same. (Claude)
- **D-9: The delete answer lists `personas`, not one `persona`.** An import from before the tags (D-5) holds every
  scenario of its world, and they may name different player characters. Whimsy's S-1 reads the list. Cost if
  wrong: none. (Claude)
- **D-10: A character kept because the pack's own world is kept says so:** "in <world>, which is kept", beside
  S-3's "in another world's cast". (Claude)
- **D-11: What a delete keeps stops being part of the pack.** Its tag is removed, so it is an ordinary item of the
  project's: the pack leaves the list, and a second delete answers 404 instead of finding the kept items again.
  A kept world untagged means the import is no longer listed. Found by Whimsy's S-1 tests. Cost if wrong: none;
  a kept item can still be deleted by hand. (Claude)
- **D-12: From the code review, deleting keeps more of what is in use.** A pack's own scenario with chats is kept
  ("has chats"), and its world with it ("has Arrival, which is kept"). A character in one of your own campaigns'
  casts is kept ("in your campaign X"), checked before the other reasons. An import from before the tags holds only
  what was made within `SAME_IMPORT` (120 s) of its world, so a scenario or character added to that world later
  is the user's and isn't deleted. Kept items are untagged only when nothing failed, so a retry still finds them.
  Cost if wrong: a little more is kept than needed, which the user can delete by hand. (Claude)
- **D-13: Only the pack routes change `pack`, and a PUT keeps an item's import tag.** POST ignores `pack`, and PUT
  always keeps the stored one, so `set_pack`'s checks can't be skipped. PUT also carries `extra["adventure_pack"]`
  over, so an editor that doesn't send `extra` can't take an item out of its pack. (Claude)
- **D-14: Export follows the pack when its persona is gone, and for secrets.** A pack whose persona was deleted
  exports without one instead of refusing. `player_secrets` left out takes the pack's choice even when `player` is
  given. (Claude)
- **D-15: Rowan Halden isn't part of the old Haldon Legacy import.** He was copied into the owner's V2 project by hand
  after the import, so D-12's 120 s rule leaves him out: a delete of that import neither deletes nor lists him, and he
  stays as the owner's persona. The listing still counts him as its persona, since he is the scenario's. Cost if
  wrong: deleting the pack leaves Rowan behind, to delete by hand. (Claude)

