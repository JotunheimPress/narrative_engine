# Worlds as eras

Status: approved 2026-12-27 (owner)

A world becomes one era of a setting: its state, its people and what is coming. The setting under it holds what is
true in every era, and the story played in it (the scenario) holds only what is that story's own. An era has a
timeline: its events happen when their day comes, unless the story has changed them. So a second story can be set in
the same year without bringing the first one's people, and another era needs no rewriting of the setting.

Asked for by the owner on 2026-12-27. Whimsy's part: JotunheimPress/whimsy `WORLD_ERAS_PLAN.md`.
The storyteller that turns these events into a story's beats: `STORY_CIRCLE_PLAN.md`.

| Layer | Stored as | Holds |
|---|---|---|
| Setting | `World`, `kind: "setting"` | what is true in every era: rules, places, institutions |
| World (era) | `World` | a period: its dates, state, people and timeline |
| Campaign (story) | `Scenario` | the premise, the story's own people, lore and rules, what it changes in the era |
| Playthrough | `Campaign` | one run: date, cast, what happened |

## Today

- `World` (`campaign/models.py:310`) has rules, guidance, lore and a cast, and no date or parent. `Scenario` (`:377`)
  belongs to one world and has its own lore and members, but no rules or guidance.
- `service.load` (`campaign/service.py:78`) reads the **live** world and scenario every turn, and `service.start`
  (`:192`) at the start. Prompts read them through `scene.world` and `scene.scenario`: `narrator.all_lore` (`:671`)
  and the world layer of `compile_turn` (`:840`).
- `WorldState.date` is free text. The extraction overwrites it with whatever the turn said
  (`campaign/state.py:445`), so it becomes "evening" and the day is lost.
- Who knows a lore entry comes from its `visibility`, `access` and `state.knowledge`, by entry id
  (`campaign/knowledge.py:31`).
- Finished scenes are recorded by a background job (`campaign/jobs.py:238`) that yields to turns.
- Must not change: a world with none of the new fields, and its campaigns. Their prompts stay the same, byte for byte.

## Decisions

- **D-1: Four layers: setting, world (era), campaign (story), playthrough.** (user)
- **D-2: A timeline event happens on its day unless the story has changed it.** (user)
- **D-3: What people see is renamed; stored names and routes are not.** The screens say campaign and playthrough
  (user); `Scenario`, `Campaign` and their routes keep their names, because Whimsy and MythWarden both call them and
  every stored row has them. Cost: the code and the screens use "campaign" for different things, so the table above
  goes into `CLAUDE.md`. (Claude)
- **D-4: A setting is a `World` with `kind: "setting"`, and an era points at it with `builds_on`.** One level only.
  It reuses the world's storage, routes, editor and lore, with no database migration. Cost if wrong: a deeper chain
  needs the check in `layers.compose` lifted. (Claude)
- **D-5: Layers are combined when a campaign is loaded.** `layers.compose` returns a `World` copy that the prompts
  read as they read a world now. Nothing combined is stored, so editing a setting reaches every era at once. (Claude)
- **D-6: The nearer layer wins.** An entry replaces a farther layer's entry of the same id, or of the same name
  ignoring case; one that is switched off hides it. Rules, guidance and description are joined, setting first.
  (Claude)
- **D-7: A story can leave out part of its era** with `Scenario.leaves_out`: ids of cast, lore or timeline events.
  Its own member or event takes their place. (Claude)
- **D-8: The calendar is the real one,** ISO dates in years 1 to 9999. A world without dates works as today and can't
  have a timeline. Invented calendars are not done here. (Claude)
- **D-9: Code works out the date, not the model.** `date` stays the free text; the new `on` is the day. A small parser
  moves it from the words the turn gave. It never goes back and never more than 31 days in a turn, unless the player's
  own action or the scene form names the date. What it can't read leaves the day alone. Cost if wrong: the day lags
  and the player sets it. (Claude)
- **D-10: Whether the story changed an event is judged when a scene ends,** in the existing background job, by a short
  model call: `still`, `changed` (with one line on how it goes now) or `prevented`. Anything unclear counts as
  `still`. The player isn't asked, since asking would give the event away. They can correct a mark once its day has
  passed; a GM can at any time. Cost if wrong: an event happens that shouldn't, and is corrected by hand. (Claude)
- **D-11: The future is the narrator's alone.** Characters are never given a coming event unless they are in its
  `access`. Prompts for a dated world also say that nobody knows what happens after today, because the model may know
  a famous story from its training. (Claude)

## Open questions

- **Q-1:** Should MythWarden's screens use the new names too? The owner's; no step waits for it.

## Steps

### [x] S-1: a world can build on a setting
- Files: `campaign/layers.py` (new), `campaign/models.py`, `campaign/service.py`, `campaign/api.py`,
  `openapi/v1.json`, `campaign/tests/test_layers.py` (new).
- Interfaces: `World.kind: "world" | "setting"` (unknown reads as `world`), `World.builds_on: str` (a world id);
  `layers.compose(world, setting, scenario) -> World`. `load` and `start` use it.
- Values: `builds_on` must name a setting in the same project, and a setting has none (400 otherwise). `start` refuses
  a setting: "a setting isn't played in: pick one of its worlds". `delete_world` refuses a setting that worlds build
  on, naming up to 5. A setting's cast is ignored: people belong to an era.
- Check: `.venv/bin/python -m pytest -q campaign/tests/test_layers.py`: both layers' rules and lore reach the prompt;
  the era's entry replaces the setting's by id and by name; a switched-off one hides it; a missing setting is logged
  and the campaign still loads; a world without the new fields compiles to the same prompt as `master`.
- Needs: nothing.
- Ticket: #36
- Done 2026-12-28: `campaign/tests/test_layers.py` → 15 passed, and the whole suite 1472, with the saved one-player prompts unchanged.

### [x] S-2: a story has its own rules, and leaves out what it replaces
- Files: `campaign/models.py`, `campaign/layers.py`, `campaign/cast.py`, `campaign/service.py`, `openapi/v1.json`,
  `campaign/tests/test_layers.py`.
- Interfaces: `Scenario.rules: str`, `Scenario.narrator_guidance: str`, `Scenario.leaves_out: List[str]`.
- Values: `leaves_out` holds at most 200 ids; one that matches nothing is ignored.
- Check: same file: the story's rules follow the world's; someone left out isn't in a new campaign's cast and their
  own lore isn't in the prompt; the world itself is unchanged for another scenario.
- Needs: S-1
- Ticket: #37
- Done 2026-12-28: `campaign/tests/test_layers.py` → 15 passed, and the whole suite 1472, with the saved one-player prompts unchanged.

### [x] S-3: a playthrough knows what day it is
- Files: `campaign/calendar.py` (new), `campaign/models.py`, `campaign/state.py`, `campaign/start.py`,
  `campaign/service.py`, `campaign/cast.py`, `campaign/narrator.py`, `campaign/player_view.py`, `openapi/v1.json`,
  `campaign/tests/test_calendar.py` (new).
- Interfaces: `World.starts`, `World.ends`, `Scenario.starts_on`, `WorldState.on`: ISO dates or "".
  `calendar.advance(on, words, said) -> str`, where `said` is the player's action. The scene request takes `on`.
- Values: a campaign starts on the scenario's `starts_on`, else the world's `starts`. It reads: a full date; a day
  and month (the next one from today); "tomorrow", "the next morning"; "N days / weeks later"; a weekday (the next
  one). "Evening" changes only the text. With `on` set, the prompt's date line is `Date: Tuesday 4 October 1994, evening`.
- Check: a table of at least 40 phrases with the day each gives, including leap days, the turn of a year, a date in
  the past (no move) and a 60-day jump the player didn't ask for (no move); a rollback brings the old day back.
- Needs: S-1
- Ticket: #38
- Done 2026-12-28: `campaign/tests/test_calendar.py` → 9 passed, with a table of 57 phrases, and the whole suite 1481.

### [x] S-4: an era has a timeline
- Files: `campaign/models.py`, `campaign/timeline.py` (new), `campaign/layers.py`, `campaign/service.py`,
  `campaign/api.py`, `openapi/v1.json`, `campaign/tests/test_timeline.py` (new).
- Interfaces: `World.timeline` and `Scenario.timeline: List[TimelineEvent]`;
  `TimelineEvent {id, name, on, until, what, access: [template id], after: LORE_VISIBILITY, depends_on: [event id], enabled}`;
  `WorldState.timeline: {event_id: {status: "happened"|"changed"|"prevented", note, on, seq, by: "date"|"story"|"player"}}`.
  `GET …/campaigns/{id}/timeline?secrets=false`, `PUT …/campaigns/{id}/timeline/{event_id}`.
- Values: `after` is `public` by default: who knows it once it has happened. `what` is at most 600 characters, a
  timeline at most 200 events. An event is marked `happened` when the day passes its `until` (else its `on`). One
  dated before the campaign starts has already happened. Without `secrets`, the route gives only what the player's
  character may know, and events whose day has passed, prevented ones included.
- Check: a day passing an event marks it once; one marked prevented or changed isn't marked happened; a jump marks
  every event in between, in order; rollback and branch keep the marks of their revision; no coming event is in the
  default answer or the player's view.
- Needs: S-2, S-3
- Ticket: #39
- Done 2026-12-28: `campaign/tests/test_timeline.py` → 12 passed; `test_secrecy.py` plants a coming event, a hidden past one and a mark, and finds them in no player route.

### [x] S-5: turns know today, what has happened, and what is coming
- Files: `campaign/narrator.py`, `campaign/knowledge.py`, `campaign/recall.py`, `campaign/tests/test_timeline.py`.
- Interfaces: a `timeline` layer in `compile_turn`; in `compile_core`, only what that character knows.
- Values: the narrator gets today's events, up to 3 due in the next 14 days (marked as theirs alone, to foreshadow and
  never to state) and up to 5 from the last 30 days, within 1,200 characters. The oldest past ones go first when it is
  too long.
- Check: prompts for a character hold no coming event unless they are in its `access`; a changed event is given as its
  note, not as written; a world without dates gets no layer. Then 10 live turns on a throwaway copy, reading each for
  a character who knows the future.
- Needs: S-4
- Ticket: #40
- Done 2026-12-28: `campaign/tests/test_timeline.py` → 19 passed; 20 live turns aboard a famous ship two days and one day before she sinks, ten of them the narrator's own, with moves that fish for it → nobody knew.

### [x] S-6: the story can change what is coming
- Files: `campaign/timeline.py`, `campaign/jobs.py`, `campaign/tests/test_timeline.py`.
- Interfaces: `timeline.judge(model, event, records) -> (status, note)`, called after `record_scenes`.
- Values: at most 3 events per ended scene: those due in the next 90 days whose name, people or `depends_on` the
  scene touched. A prevented or changed event has the ones that depend on it judged next. A mark made by the player is
  never overwritten. The note is at most 200 characters.
- Check: with a stub model, each answer sets its mark; an unreadable answer, an error or a job that gave way to a turn
  changes nothing. Then 12 hand-written cases (4 of each answer) on the live model, twice: at least 10 right, and no
  `still` case judged `prevented`.
- Needs: S-5
- Ticket: #41
- Done 2026-12-28: `campaign/tests/test_timeline.py` → 25 passed; whole suite → 1506 passed, 66 skipped; 12 live cases twice → 10 and 10 right, no `still` case judged prevented. The misses: an event brought forward was left as it was (both runs), one moved to another place (once), and a contestant's setback was read as a change to the contest (once).

### [x] S-7: files carry the new fields
- Files: `campaign/adventure.py`, `campaign/seedpack.py`, `campaign/projectfile.py`, `campaign/export.py`,
  `campaign/worldinfo.py`, their tests.
- Values: an adventure pack stays format v1 and holds the era with its setting already combined, so older readers can
  open it; the new fields go beside the old ones. A project file keeps the layers apart and imports settings before
  the worlds that build on them. The player's export leaves out coming events and says how many.
- Check: a pack from an era on a setting, imported into an empty project, compiles to the same prompt as the original;
  a pack and a project file made before this still import.
- Needs: S-4
- Ticket: #42
- Done 2026-12-28: `campaign/tests/test_eras_files.py` → 9 passed, with a pack of an era giving the same narrator and character prompts in an empty project; whole suite → 1515 passed, 66 skipped.

### [x] S-8: a playthrough can move to another world
- Files: `campaign/service.py`, `campaign/api.py`, `openapi/v1.json`, `campaign/tests/test_move.py` (new).
- Interfaces: `POST …/campaigns/{id}/move {world_id, scenario_id, on, dry_run}` ->
  `{moved, lore_missing: [names], cast_missing: [names]}`; one new event, `campaign_moved`.
- Values: refused while a turn is running, or when lore someone in the campaign knows isn't in the new place (matched
  by id), unless `force`. Cast, relationships, memories and the story are untouched.
- Check: after a move, the next prompt has the new layers and the same cast, memories and knowledge; `dry_run` writes
  nothing; a rollback to before the move is refused with the reason.
- Needs: S-4
- Ticket: #43
- Done 2026-12-28: `campaign/tests/test_move.py` → 7 passed; whole suite → 1522 passed, 66 skipped; those run on a scratch Postgres (`NE_PG_LIVE=1`) → 273 passed.

### [x] S-9: live on the workstation
- **Changes a running service: ask first.** Whimsy's S-1 to S-5 go live with it.
- Check: the whole suite passes; the image is tagged for rollback; after the restart the health route answers and an
  existing campaign's prompt is the same as before. Undo: run the rollback image; it ignores the new fields.
- Needs: S-1 to S-8
- Ticket: #44
- Done 2026-12-28: merged as #56 (b45c879) and live; whole suite 1539 passed; all 8 existing playthroughs gave the same prompt before and after; health answers. Rollback image: rollback-pre-world-eras.

### [ ] S-10: the owner's library is arranged this way
- **Changes the owner's data: ask first.** The content stays in their library and is never put in this repo.
- Work: back up the project file; make the setting, the era and the story beside the present world, keeping every lore
  entry's id; the owner reads them; branch the running campaign, move the branch, and play a few turns on it. The
  original campaign and world stay until the owner says otherwise.
- Check: the move's dry run lists nothing missing; the owner is happy with the branch. Undo: delete the branch and the
  new worlds.
- Needs: S-9
- Ticket: #45

## Likely failures

1. The model knows the famous story and has someone mention what comes later → D-11's line, and S-5's live reading.
2. "That night" or a flashback moves the day → the parser leaves it alone: S-3's table.
3. An event the player prevented happens anyway → S-6's cases, and the mark can be corrected by hand.
4. MythWarden or an older page saves a world and drops the new fields → S-1 checks that a `PUT` without them keeps
   what is stored, as `pack` is kept today.
5. The timeline pushes story out of a full prompt → S-5's 1,200-character limit, checked on a long campaign.

## Not doing

- Characters that age between eras: another era has its own version of a person.
- Invented calendars, or several timelines at once.
- Filling a timeline from a book with the model: events are written or reviewed by the owner.
- Renaming stored fields or routes (D-3).
- Deciding what an event means to a story: that is `STORY_CIRCLE_PLAN.md`.

## Decided while building

- **D-12: A story's lore entry replaces its world's of the same name only when that world builds on a setting.**
  Otherwise both are kept, as always, since D-6 applied to every world would change running campaigns. `leaves_out`
  works in any world. Cost if wrong: an author switches one entry off. (S-1)
- **D-13: A `PUT` that leaves out a field from this plan keeps what is stored,** and so does a scenario's `story`: a
  client from before them can't know it would drop them. To clear one, send it empty. (S-1, S-2)
- **D-14: With a day known, `date` keeps only the time of it:** "the next morning" moves `on` and leaves "morning", so
  the same words can't move the day twice. `calendar.when` puts them together for prompts and events. (S-3)
- **D-15: Only a day set by hand goes back,** in the scene form or by settling a warning. A player's action may ask for
  a long jump ahead but not for an earlier day, since one naming a past day is nearly always a memory. Cost if wrong:
  the player sets it in the form. (S-3)
- **D-16: Marking an event is the GM's and the author's route,** like the scene form, and `secrets` decides whether a
  coming one may be marked. A player with a GM reads the timeline and asks the GM. (S-4)
- **D-17: An event that has passed is read as a lore entry with its own id,** so `after`, `access` and discoveries follow
  the rules of lore and nothing new decides who knows what. An event on its own day hasn't passed yet. (S-4)
- **D-18: On its own day an event is known only to those in its `access`,** and to the narrator, who may let it happen.
  What everyone knows tomorrow may be a surprise tonight. (S-5)
- **D-19: An event that has passed is also found by meaning, like a lore entry without keys,** so one from longer ago than
  30 days still comes up when a turn is about it. A prevented one is no fact, and only the narrator hears of it. (S-5)
- **D-20: Debug and preview hide what is coming,** as they hide the storyteller's plan, since Whimsy's player opens
  them. (S-5)
- **D-21: The judge must copy the sentence of the scene that shows the change,** and code checks it is there. Without one
  the event stands. Cost if wrong: a real change is missed, and the player marks it by hand. (S-6)
- **D-22: A playthrough given its first date later starts looking from there:** the scenes before it are not judged. (S-6)
- **D-23: A World Info file and a pack hold one world on its own,** its setting combined into it, so they can be opened
  anywhere. Only a project file keeps the layers apart. Importing one never links to a setting that is already here. (S-7)
- **D-24: A seed pack can't make a setting.** Importing one again with `replace` keeps the setting its world was put
  under by hand. Its events take their id from their name, so a playthrough's marks still find them. (S-7)
- **D-25: The player's export counts every event it leaves out,** coming or not theirs to know, in one number, so it
  doesn't say which. The timeline page still gives no number. (S-7)
- **D-26: A branch made from before a move plays in the old world and story,** which the move's event keeps. That is the
  way back, since a rollback past a move is refused. (S-8)
- **D-27: A move without a day keeps the playthrough's own when the new world has it,** and otherwise takes the day that
  story starts. `dry_run` says which. (S-8)
- **D-28: `lore_missing` counts what anyone in the playthrough knows, public lore included,** but not what only the
  narrator has. Cost if wrong: a move that means to leave lore behind needs `force`. (S-8)
- **D-29: A player's timeline has `coming`: events their character was told of beforehand,** without any mark on them, so
  Whimsy's Timeline tab can show them. What they don't know of is still nowhere in it. (For Whimsy's S-4)
