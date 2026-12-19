# Campaign port plan: Whimsy's roleplay code into narrative_engine

The one-time port that JotunheimPress/jp-parent#43 decided. Whimsy (El-Iguana/companion) built
RPG campaigns in its RPG_PLAN phases 2–8. This brings that code into narrative_engine once, as
of companion commit `857c994` (2026-11-11). From then on the two copies evolve separately, and a
later Whimsy fix comes over only by a deliberate cherry-pick.

## What comes over

- **Player character** (Whimsy's persona):
  - age, traits and abilities
  - narrator-only secrets
  - control rules for what the AI may write for the player
- **Guard:** removes sentences that write the player's choices, words or thoughts.
- **Knowledge visibility:** public / family / restricted / narrator / undiscovered, enforced by
  knowledge records rather than by labels.
- **The seven-layer narrator prompt:**
  - budgets per layer
  - `[Name]` speaker tags
  - imported text framed as data
- **Campaign store:**
  - append-only events and revisioned commits
  - crash recovery
  - checkpoints, rollback and branching
- **Character circles:** tiers (core, side, associate, ephemeral), presence, ephemerals,
  promotion suggestions, and directed relationship edges.
- **State extraction:** the model proposes changes and code validates them. Model output never
  writes canon.
- **Memory fold:** the session summary, and per-member notes drawn only from events each member
  witnessed.
- **Import and export:**
  - seed packs
  - SillyTavern World Info
  - the `whimsy_cast` v1 export, which narrative_engine#7 imports

## How it is adapted (owner's decision, 2026-11-11: "port now behind seams")

None of the target foundation exists yet:
- Postgres and the core package (jp-parent #9, #10)
- shared auth (#14)
- npc_maker's template API (#22)

So the code is ported **now**, named in jp-parent's terms, with storage and characters behind
interfaces (`campaign/ports.py`). Today's implementations are JSON files (`campaign/files.py`).
When the foundation lands, new implementations of the same interfaces plug in without changing
the logic.

| Whimsy | narrative_engine | Owner later |
|---|---|---|
| `CharacterCard` + `extensions.whimsy` | **`Template`**: flat fields (speech_style, goals, secret_ids, groups…). Cards convert at import | npc_maker (#9, #22) |
| `Persona` | **`PlayerCharacter`**, with `groups` as a field | open: npc_maker or the session (#20) |
| `World` | `World` with `project_id` | narrative_engine (#11) |
| `RelationshipPreset` (as scenario) | **`Scenario`**, only the campaign fields | narrative_engine (#11) |
| `Campaign` | `Campaign` with `project_id`: one playthrough of a world, the jp-parent #12 **session** | narrative_engine |
| `CastMember` (`card_id`, `persona_id`) | `CastMember` (**`template_id`** may be empty, **`player_id`**): the #12 **instance**, or an ephemeral with no template (narrative_engine#2) | narrative_engine |
| `LorebookEntry` | `LoreEntry`; its id is the fact id (narrative_engine#4) | narrative_engine |
| edges, member notes in `WorldState` | still in `WorldState` for now | npc_maker (#15): moves behind a port when its API exists |
| the user folder (`Ctx`) | **`Tenant`**: a `project_id` and its stores. Single-user today, project `local` | auth (#14) |

The names are narrative_engine's own:
- package `campaign/`
- API `/api/v1/campaigns…` (#13)

`rhapsode/` (arcs and quests) and the story modes are untouched; this sits beside them.

**Scope:** API and tests only, by the owner's choice. Screens come later as pytincture pages (#16).
Rhapsode, as the Gamemaster tool, will be one client of this API (#42).

## Phases (one PR each)

1. **Core data.**
   - The models: `campaign/models.py`.
   - The ports: `CampaignStore`, `Catalog` (templates, players, worlds, scenarios), `Tenant`.
   - The file implementations: atomic writes, the campaign store with revisions, crash cut,
     schema migrations, checkpoints, rollback and branch.
   - Knowledge visibility.
   - Tests from Whimsy's `test_rpg_data_layer.py`.
2. **Cast and circles.** ✅ Done.
   - Build a cast, the name index, ephemerals, arrival, scene change, tier and presence changes.
   - Promotion to side creates a template through `Catalog`. That is the seam where npc_maker's
     "template from instance" call goes (narrative_engine#5).
   - Tests from Whimsy's `test_character_circles.py`.
   - Ported from companion `5ecfd6c`, not `857c994`: the cast fixes made since are in
     (family seeds count as already met, #50; shortened names, #53; family words in speaker
     tags and Merge into…, #55). For those: `SeedRelationship.has_met`, `Person` lists on
     templates and scenarios (Whimsy's People, which become associates),
     `RelationshipEdge.relation` and `WorldState.merged`.
   - The service calls (`campaign/service.py`: start, change_cast, change_scene) came forward
     from phase 5, so the cast is tested through the store. Phase 5 adds only the routes.
3. **Narrator.** ✅ Done.
   - The seven-layer prompt compiler.
   - Segment parsing with speaker attribution, including the phase 8 live-run fixes.
   - The player-character prompt lines and the guard.
   - It runs on narrative_engine's own KoboldCPP client.
   - As built:
     - `campaign/narrator.py` (compiler, speaker tags, `(( note ))`), `campaign/player.py`,
       `campaign/guard.py`, and a `Model` port that `services/kobold.KoboldClient` satisfies
       as it is.
     - `service.turn` (streams `{"token"}`, then `{"done"}`) and `service.preview`.
       `Scenario.lore` was added.
     - The turn has no state extraction, promotion suggestion or memory fold yet; phase 4
       adds them.
     - The guard runs when `PlayerCharacter.guard` is on (the default). Whimsy ran it on every
       campaign turn.
     - Not ported: Whimsy's per-user `/no_think` setting and the stream keep-alive. They
       belong to the API layer (phase 5).
   - Live check, 2026-11-12, Cydonia-24B on KoboldCPP, two turns in a scratch tenant:
     - Every tag resolved to the right member, and Old Tom joined the scene when he spoke.
     - Nothing needed the guard.
     - The model sometimes leaves out a line's opening quotation mark. That is in the raw
       output, not the parse.
4. **State and memory.** ✅ Done.
   - Extraction prompt, parse and validated apply.
   - Promotion suggestions.
   - The memory fold, which runs as a yielding background job like `_memory_job`.
   - As built:
     - `campaign/state.py` and `campaign/memory.py` are ported.
     - `campaign/jobs.py` holds `MemoryJobs`: the fold runs in the background and steps aside
       when a turn starts.
     - `service.turn(…, jobs=)` makes a running fold step aside before generating, and starts
       one after the commit.
     - The `Model` port gained `generate_answer_full`. Aborting uses the model's `abort` when it
       has one (KoboldClient does).
   - Live check, 2026-11-12, Cydonia-24B, three turns:
     - "Old Tom left" was accepted.
     - The scene moved to the lighthouse cottage, and Mara came along because she spoke.
     - A promotion for a side character was refused.
   - The live check found one bug: the model names facts as the prompt lists them,
     "debt: The debt", which was rejected as unknown. Fixed here (`state._fact`). Whimsy has
     the same bug.
   - Not checked live: a fold, which needs 24 turns. Its tests run on a fake model.
5. **API.** `/api/v1` routes:
   - campaigns: create, list, get, delete, preview, turn (SSE), cast, scene, checkpoints,
     rollback, branch, export
   - worlds, templates, players and scenarios (CRUD)
   - seed-pack and World Info import
   - `whimsy_cast` import (narrative_engine#7)

   Split in two PRs:
   - **5a, routes.** ✅ Done.
     - `campaign/api.py`, under `/api/v1/projects/{project_id}/`.
     - jp-parent#13's conventions: problem+json errors with stable `type` codes, cursor
       pages, and SSE (`text`, `done`, `error`, plus keep-alive comments).
     - The spec is committed as `openapi/v1.json`, with a drift test.
     - `campaign/export.py` writes the `whimsy_cast` v1 format exactly, so Whimsy's files and
       these read the same way.
     - `main.py` serves it from `CAMPAIGN_DATA_DIR` (default `data/campaign`). Rhapsode's
       memory jobs and the campaign folds step aside for each other's turns.
     - Deleting a world that still has scenarios is refused. Whimsy turned them plain, but a
       scenario here only exists for its world.
     - Not yet: Bearer auth (#14, the `tenant` dependency is the seam), and RFC 3339 UTC
       timestamps (the models still write local ISO time).
   - **5b, imports.** ✅ Done.
     - `campaign/convert.py`: V2/V3 card JSON or an NPC seed → template, with card fields
       kept in `extra`. Whimsy's three persona formats → player characters.
     - `campaign/worldinfo.py`: SillyTavern World Info both ways, the same files Whimsy reads
       and writes.
     - `campaign/seedpack.py`: a seed-pack folder (from the command line:
       `python -m campaign.seedpack`) or a zip over the API, matched by seed id on
       re-import.
     - `campaign/castimport.py`: `whimsy_cast` → a new campaign (#7). Templates are matched
       by name; facts become a new world's lore unless an existing world is named. Member and
       event ids are kept, and the summary's end is mapped onto the new event numbers.
     - Routes: `/imports/{seed-pack,world-info,template,players,whimsy-cast}`, plus
       `/worlds/{id}/world-info`.
     - Not ported: PNG cards (JSON only), and Whimsy's habit of adding a card's
       relationships to its People. Here `cast.build` makes edges from them directly.
     - Live check, 2026-11-12, on the real Haldon files:
       - The seed pack zip imported (10 items, the same 6 content warnings as Whimsy). The
         Homecoming campaign started, and "[Mum]" went to Vivienne.
       - Whimsy's Haldon campaign, exported from a copy of its data, imported (8 members,
         38 events) and played a turn.
       - That turn had garbled tags ("[Vivienne Ashcrofthald]", "[Alistair MorganHalden]",
         "[AlistairGareth]") that became new people. Fixed in `cast.py`: run-together names
         split, a cut-short full name matches its one member, and a tag made only of cast
         names' words is never a new person. Whimsy has the same gap.
6. **Verification.** ✅ Done. The port is complete.
   - Whimsy's original example world (Lantern Harbor).
   - The end-to-end acceptance test.
   - The live eval script.
   - As built:
     - `examples/worlds/lantern_harbor` is Whimsy's example world, copied.
     - `campaign/tests/test_acceptance.py` runs the brief's acceptance criteria through the
       HTTP API: seed-pack zip, separate voices, the player never written, a new NPC with no
       code, separate knowledge, a restart from disk, a second campaign sharing nothing, and
       the cast file carried to another project.
     - `eval/campaign/run.py` plays `eval/campaign/lantern_harbor.json` against KoboldCPP.
   - Live eval, 2026-11-12, Cydonia-24B, 16K window, against Whimsy's run of the same script on
     the same model (2026-11-11):

     | | narrative_engine | Whimsy |
     |---|---|---|
     | turns, errors | 12, 0 | 12, 0 |
     | extraction parsed | 12/12 | 12/12 |
     | tagged / untagged speech paragraphs | 27 / 3 | 52 / 3 |
     | turns the guard tidied | 1 | 0 |
     | changes accepted / rejected | 15 / 14 | 18 / 33 |
     | people met in passing made by mistake | 0 | 1 ("Mara continues") |
     | median first token / whole turn | 13.9 s / 62 s | 9.5 s / 60 s |
     | median words per narration | 183 | 215 |
     | fold | 105 s, summary and notes for 3 members | 132 s |

     - One run each, so the differences are within what sampling varies by.
     - The share of missed tags is higher here (3 of 30 speaking paragraphs against 3 of 55).
       Worth watching on longer runs.
     - The extraction found both of the world's secrets in play: Wren found out the
       forty-first lantern, then the debt once Mara told it.

## Not in this port

- Whimsy's one-on-one chat, relationship metrics, sprites and voice.
- Postgres, auth, npc_maker calls and the Rhapsode GM views. They come when their foundation
  exists, through the ports above.
