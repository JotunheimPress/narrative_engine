# The storyteller: story circles in campaigns

Status: approved 2026-12-27 (owner)

The narrator gets a sense of where the story is and what it needs next, using Dan Harmon's story circle: You, Need,
Go, Search, Find, Take, Return, Change. One circle carries the main story, and smaller ones make episodes inside it.
A beat puts pressure on the scene; it never decides what a player does.

Two apps use it, asked for by the owner on 2026-12-27:

| | Whimsy (first, the proof of concept) | MythWarden (after it) |
|---|---|---|
| Main story | the player character's circle, planned by the engine | written by the GM |
| Smaller circles | episodes, started by the engine | multipart quests, generated for the players on the GM's request |
| Who moves it | the engine, from what happened in play | the GM: starts, edits, advances, holds, ends |
| What a player sees | nothing ahead; a beat shows once the story has told it | what the GM reveals |

Whimsy's screens: JotunheimPress/whimsy `STORY_CIRCLE_PLAN.md`. Dates and events: `WORLD_ERAS_PLAN.md`.

## Today

- `rhapsode/` plans a circle for a quest giver in the older story sessions: the beat table (`beats.py`), a planner that
  checks and repairs its answer (`planner.py`), and a state machine that advances and replans (`arc.py`). Campaigns
  don't use it, and its live database is empty.
- Its beats are quests with game verbs (kill, fetch, escort) and advance only when a quest is reported finished. Its
  arcs live in SQLite, by session, so a campaign's rollback or branch would not touch them.
- A campaign's narrator (`campaign/narrator.py`, `compile_turn`) gets the world, scene, lore and memory, and nothing
  about the story's shape. A character answering alone has a separate prompt (`compile_core`).
- `campaign/jobs.py` runs memory work after a turn, on one model at a time, and gives way to the next turn.
- `service.view` returns the whole state, and `service.debug` the prompt's layers. Whimsy uses both.
- GMs already have roles, a debug view, narration of their own, and drafts they approve (`campaign/members.py`,
  `campaign/access.py`).
- Must not change: `rhapsode/` and its routes, and the prompts of a campaign with no story turned on, byte for byte.

## Decisions

- **D-1: One storyteller serves both apps; Whimsy proves it first.** (user)
- **D-2: In Whimsy the main circle is the player character's,** hidden, and revealed by the story itself. (user)
- **D-3: In MythWarden the GM defines the main story,** can have multipart quests generated as circles, and controls
  when each starts and what it says. (user)
- **D-4: Era events are material for beats.** The event belongs to the era; the beat is what it means in this story.
  (Claude, from the owner's "consider those narrative beats")
- **D-5: Code owns progress.** The model writes beats and says whether one has landed; code checks its evidence and
  moves at most one beat at a time, in order. This is rhapsode's rule, kept. (Claude)
- **D-6: Circles live in the campaign's state,** so rollback and branch carry them. It is a new module,
  `campaign/story.py`, with rhapsode's approach but not its quests or store: verbs, catalogs and fixed relationship
  changes don't suit open play. Cost if wrong: two planners to keep, about 300 lines. (Claude)
- **D-7: A beat is pressure on the world, never an outcome or a player's choice.** The narrator may bring a cost, an
  offer, an arrival or a deadline. If the player goes elsewhere, the rest is replanned around it. (Claude)
- **D-8: The player gives the want; the engine finds the need.** Asking a player for their character's need would
  reveal the end of the circle. A campaign's author may write one, and otherwise the planner does. (Claude)
- **D-9: Three modes: `off`, `hidden`, `gm`.** Existing campaigns are `off`. In `gm`, nothing starts, advances or
  reaches the narrator unless the GM has approved it. (Claude)
- **D-10: Hidden means hidden.** What is planned leaves the engine only on routes a GM may call, or for a project's
  author who asks with `secrets=true`. Views, debug, exports and errors hold only what is revealed. A character's own
  prompt never holds the circle. (Claude)
- **D-11: A quest's task is words, not game verbs,** since a GM judges it. A game client that needs verbs and targets
  keeps using rhapsode. (Claude)

## Open questions

- **Q-1:** In MythWarden, may the storyteller suggest that a beat has landed, for the GM to confirm, or does the GM
  mark every beat? The owner's. S-9 builds the suggestion and leaves it off by default.

## Steps

### [x] S-1: a campaign can hold story circles
- Files: `campaign/models.py`, `campaign/story.py` (new), `openapi/v1.json`, `campaign/tests/test_story.py` (new).
- Interfaces: `WorldState.circles: List[StoryCircle]`; `CampaignOptions.story: "off"|"hidden"|"gm"`;
  `Scenario.story: {want, need, question}`.
  `StoryCircle {id, kind: "main"|"episode"|"quest", title, owner: member id or "party", players: [member id], want,
  need, beats: [StoryBeat] * 8, current, status: "proposed"|"active"|"held"|"complete"|"faded", parent, opened_seq, by}`.
  `StoryBeat {n, intent, status: "ahead"|"now"|"landed", told, evidence_seq, on, event_id, revealed}`.
  `story.BEATS`: name and job for each beat, and its patience (S-3).
- Values: one main circle; at most 2 active episodes and 8 active quests. An unknown mode reads as `off`.
- Check: `.venv/bin/python -m pytest -q campaign/tests/test_story.py`: beat names and order equal `rhapsode.beats`'; an
  old state loads with no circles; rollback and branch keep the circles of their revision.
- Needs: nothing.
- Ticket: #46
- Done 2026-12-27: campaign/tests/test_story.py → 6 passed; whole suite → 1406 passed, 66 skipped (live Postgres tests off)

### [x] S-2: the storyteller plans a main circle
- Files: `campaign/story.py`, `campaign/jobs.py`, `campaign/service.py`, `campaign/tests/test_story.py`.
- Interfaces: `story.plan(model, scene, circle) -> [intent] * 8`; `story.replan(model, scene, circle, reason)`, which
  keeps landed beats.
- Values: planned in the background after the first turn, from the premise, the player character, the want, the need,
  the people and the story so far; a campaign already under way starts at the beat its story has reached. An intent is
  one sentence, at most 40 words. It may not use a name the campaign doesn't have, or say what the player's character
  decides, says or feels. Two repairs, then the beat's plain job from the table is used.
- Check: with a stub, each rule is enforced and a failed plan still leaves a usable circle. Then 10 plans on the live
  model from two invented campaigns, read by hand: at least 8 give a want and a need that pull against each other.
- Needs: S-1
- Ticket: #47
- Done 2026-12-27: suite 1452 passed, 66 skipped (live Postgres, off); 10 live plans read by hand, 9 with a want and need that pull against each other. Lines that wrote "you", or "When <name> returns", got through that run and are refused since.

### [x] S-3: a beat puts pressure on the scene
- Files: `campaign/narrator.py`, `campaign/story.py`, `campaign/tests/test_story.py`.
- Interfaces: a `story` layer in `compile_turn`; `story.pressure(circle, turns) -> "ease"|"press"|"turn"`.
- Values: the layer holds the present beat only, never later ones, within 700 characters: the main beat, and the
  episode whose people are in the scene. `ease` lets the scene breathe. `press` brings the beat closer through the
  world. `turn` asks for one concrete complication now. A main beat moves to `press` after 15 of the player's turns
  and to `turn` after 30; an episode's after 4 and 8. After a `turn`, 5 turns of `ease`. Not used on a turn with the
  player's own direction, or in a chat with one character answering.
- Check: tests for each threshold; no circle text in `compile_core`; the layer is the first dropped when a prompt is
  full; with `off`, prompts equal `master`'s.
- Needs: S-2
- Ticket: #48
- Done 2026-12-27: tests in `campaign/tests/test_story.py`, in the same suite run.

### [x] S-4: beats land, and the plan bends to the player
- Files: `campaign/story.py`, `campaign/jobs.py`, `campaign/tests/test_story.py`.
- Interfaces: `story.judge(model, circle, turns) -> {answer: "not_yet"|"landed"|"diverged", quote, told}`; an event
  `story_beat` with ids only.
- Values: judged every 6 of the player's turns and when a scene ends, after the memory work. `landed` needs a quote of
  at least 5 words found in those turns; without one it counts as `not_yet`. One beat a time. `told` is one line in
  the story's own words. `diverged` twice running replans the beats still ahead.
- Check: with a stub: a made-up quote moves nothing; a job that gave way to a turn changes nothing; a turn that lands
  meanwhile isn't overwritten. Then 16 hand-written cases on the live model, twice: at least 13 right, and at most 1
  false `landed`.
- Needs: S-3
- Ticket: #49
- Done 2026-12-27: stub tests in `campaign/tests/test_story.py`; the 16 cases on the live model twice → 15 and 15 right, 0 false landed.

### [x] S-5: episodes grow out of play
- Files: `campaign/story.py`, `campaign/jobs.py`, `campaign/tests/test_story.py`.
- Interfaces: `story.seeds(scene) -> [{kind: "goal"|"thread"|"event", owner, text}]`; `story.open_episode`.
- Values: when none is active and 6 turns have passed since the last, one may open, from a side character's goal, a
  loose thread in the last 3 scene records, or an event due within 14 days. Its owner is a character with their own
  want and need; the player does the going, as in rhapsode. The same owner isn't used twice running. One untouched for
  12 turns fades, and its consequence is a line for the narrator. A finished episode is evidence for the main beat.
- Check: tests for each source, the limits and fading. Then 60 live turns on a throwaway campaign: at least one
  episode completes, and none opens on top of another.
- Needs: S-4
- Ticket: #50
- Done 2026-12-28: tests in `campaign/tests/test_story.py`; 60 live turns → one episode complete (turns 7 to 39), a second opened at turn 46, none on top of another.

### [x] S-6: era events become beats
- Files: `campaign/story.py`, `campaign/timeline.py`, `campaign/tests/test_story.py`.
- Values: planning sees up to 5 coming events and may tie one to a beat ahead (`event_id`), writing what it means for
  this circle's owner. That beat isn't pressed for before the event's day. The date wins: an event that comes before
  its beat is ready still happens, and the beats ahead are replanned. A changed or prevented event is untied, and
  replanned.
- Check: tests for each of those; an event's text never reaches a character who may not know it.
- Needs: S-5, `WORLD_ERAS_PLAN.md` S-6
- Ticket: #51
- Done 2026-12-28: campaign/tests/test_story.py → 72 passed (16 for era events), whole suite → 1539 passed, 66 skipped. Live, 4 plans with three events ahead: 3 built a beat on one, none out of order or on another day; planned again after a cancellation: 2 of 2 let it go (a third had no answer: the text engine was down).

### [x] S-7: the story reveals its circle, and nothing else does
- Files: `campaign/story.py`, `campaign/service.py`, `campaign/player_view.py`, `campaign/export.py`,
  `campaign/adventure.py`, `campaign/projectfile.py`, `campaign/api.py`, `campaign/access.py`, `openapi/v1.json`, their
  tests.
- Interfaces: `GET …/campaigns/{id}/story?secrets=false` -> `{told: [{circle, title, text, on, seq}], complete:
  [circle]}`.
- Values: in `hidden`, a landed beat is revealed at once, as its `told` line with no beat name or number, because
  "Take" would say what comes next. A finished circle is shown whole, with its beats named, its want and its need. An
  episode's title shows from its second landed beat. Adventure packs carry `Scenario.story` without the need, and say
  that one was left out.
- Check: `campaign/tests/test_secrecy.py` puts a marker in every hidden field and finds it in no view, debug answer,
  export or error a player can get.
- Needs: S-4
- Ticket: #52
- Done 2026-12-27: the marker tests (`test_secrecy.py`, `test_story.py`, `test_api.py`), in the same suite run; Whimsy also looked for one in a browser.

### [ ] S-8: tried in play, then live for Whimsy
- **Changes a running service: ask first.** Whimsy's S-1 and S-2 go live with it.
- Work: `eval/campaign/story.py` plays 40 turns with the story `off` and 40 with it `hidden`, on an invented campaign,
  from the same first scene and with each player's moves written for their own story (D-26). The owner reads both without
  being told which is which, then plays on a branch of a real playthrough.
- Check: the owner prefers `hidden`; the player's character is written for no more often than with `off`; the reply's
  first word comes no more than 1 s later. Undo: set the option to `off`, or run the rollback image.
- Needs: S-5, S-7 (S-6 may follow later)
- Ticket: #53
- 2026-12-28: live with #56, off for existing playthroughs. Still to do: the owner plays with it on.

### [ ] S-9: a GM runs the circles
- Files: `campaign/api.py`, `campaign/service.py`, `campaign/story.py`, `campaign/access.py`, `openapi/v1.json`,
  `campaign/tests/test_story_gm.py` (new).
- Interfaces, all the GM's: `GET`, `POST …/campaigns/{id}/circles`; `PUT`, `DELETE …/circles/{cid}`;
  `POST …/circles/{cid}/{generate|replan|start|hold|land|back|end|reveal}`.
- Values: a generated circle is `proposed` until started. `generate` fills only empty beats, or those named. Every
  text can be edited; a beat the GM edited is never rewritten unless they name it. `land` may skip the evidence. The
  GM can set the pressure by hand. A suggestion that a beat has landed is an option, off by default (Q-1).
- Check: tests for each action and for a player calling each (403); in `gm` mode a campaign left alone for 40 stubbed
  turns changes no circle.
- Needs: S-7
- Ticket: #54

### [ ] S-10: a GM generates multipart quests
- Files: `campaign/story.py`, `campaign/tests/test_story_gm.py`.
- Interfaces: `POST …/circles/generate {kind: "quest", owner, players, about, parent}`; `StoryBeat.parts:
  [{task, outcome: ""|"done"|"failed"|"dropped"}]`.
- Values: made for the party or for some of its players. A beat has 1 part, and Search 2 to 4, of which 2 must be done.
  A failed part still moves the quest on, and the next beats answer for it, as in rhapsode. A quest may serve a beat of
  the main story (`parent`).
- Check: tests for parts, failure and players who can't see another's quest. Then 10 quests on the live model, read by
  hand: at least 8 could be run as they are.
- Needs: S-9
- Ticket: #55

MythWarden's screens get their own plan in its repo once S-8 is judged. S-9 and S-10 wait for that too, so that they
are built on what the proof of concept taught.

## Likely failures

1. The narrator states the beat ("you feel that something must change") → S-3's wording, and S-8's reading.
2. Every scene becomes a crisis → the `ease` after each `turn` (S-3), and S-8's side-by-side.
3. The model says a beat landed when it didn't → the quote check and S-4's cases.
4. The extra call is always pushed aside by a fast player → it is counted with the memory work's `MAX_YIELDS`; S-4
   checks that it runs within 12 turns of steady play.
5. A long campaign has no room for the layer → S-3 drops it first, and the turn still works.

## Not doing

- Changing or removing `rhapsode/`.
- Circles for every character at once, or stories that go on where no player is.
- Teaching the engine other story models: the table is Harmon's.
- MythWarden's screens.

## Decided while building

- **D-12: What the player says their character wants is a campaign option, `story_want`,** beside `story`, since it
  belongs to one playthrough and not to the scenario. A branch keeps both. Cost if wrong: moving one field. (S-1)
- **D-13: The plan is left out of views and debug from S-1,** not S-7, so no build in between can leak it. (S-1)
- **D-14: The storyteller works before the memory fold** in the same background job, so a long fold can't starve it.
  Cost if wrong: the fold waits for one more call. (S-2)
- **D-15: Episodes are checked every 3 turns and may land two beats, each on its own quote;** their patience is 2 and 4
  turns with 2 of ease, not 4 and 8, so a small story fits in a few scenes. (S-4, S-5)
- **D-16: A check and an episode's opening never share a job,** which keeps a turn's job to one long call. (S-5)
- **D-17: A campaign already 12 turns in starts at beat 4 at the latest,** and the beats before that are the model's own
  reading, so they are never shown. (S-2, S-7)
- **D-18: The story layer is dropped whole** when it is over 5% of the prompt's budget. (S-3)
- **D-19: With several players, each reads only the lines from turns they were in.** (S-7)
- **D-20: Code refuses more of what a plan may not say:** a need that only names the mystery or repeats the prompt's
  example, and a line where the player's character acts, also as "they" after their name. Cost if wrong: a retry. (S-2)
- **D-21: A beat that was pushed and still didn't happen is planned again from where the story is,** as if it had
  diverged. In 40 live turns an episode waited 24 turns for something the story had left behind. A check follows each
  push, and reads about six turns, not three. Cost if wrong: a longer job, and a hidden plan rewritten. (S-4, S-5)
- **D-22: The main story's first beat may be the opening itself,** which was told before there was a plan. (S-4)
- **D-23: A turn with a push is the narrator's,** even when the player speaks to one character, whose own prompt never
  has the story. A character the player picked, and a core AI, still answer, and the push stays owed. Its line comes
  last in the prompt and names the beat. Pushed beats that happened in that very turn, on the live model: 2 of 6
  before, 12 of 12 after. Cost if wrong: now and then a character is voiced by the narrator. (S-3)
- **D-24: An episode's first beat may be found in the 6 turns before it,** since it says how things already are. (S-5)
- **D-25: An episode takes about 50 turns, and something is brought on every fifth turn at the most.** The owner's,
  2026-12-28: S-5's check gets 60 turns, not 40, since a faster pace leaves the player less room. (S-5)
- **D-26: S-8's two plays each have their own moves.** The owner's, 2026-12-28: moves written for one story name people
  and things the other never had. It is judged on how each reads, not turn by turn. (S-8)
- **D-27: A new playthrough starts with the storyteller on, and it can be switched off or on at any time.** The owner's,
  2026-12-28: after reading both plays they couldn't choose, and asked for one style with a switch to the other. This
  replaces "the owner prefers `hidden`" in S-8's check. On by default is Claude's pick; existing playthroughs stay
  `off`. Over the same 40 turns the first word came after 8.9 s (median) with it and 8.0 s without, and the player's
  character was written for, and tidied, once against never. (S-8)
- **D-28: Code keeps a plan to the calendar.** A line that moves an event's day, puts events out of the order of their
  days, or has a prevented one happen goes back to the model. A beat that gives a coming event away is tied to it even
  when the plan doesn't say so. A name the story already uses isn't enough: the line must share two words of what
  happens too. Cost if wrong: a retry, or a beat that mentions a known event ("the inspection passes") and may be
  pressed for before its day. (S-6)
- **D-29: The story doesn't wait for a day for ever.** After the turns in which a beat would have been brought on (30),
  one whose event is still ahead is planned again as something that comes before it. On the day, a beat is pressed for at
  once and brought on after 2 turns. (S-6)
