# Saying who a turn is to

Status: approved 2026-12-18 (owner)

The player picks who their turn is to: one character in the scene, everyone, or "work it out"
(today's rule). A turn to one character is written by that character alone, also when the action
doesn't name them. Today the service can only guess from names in the action, so "*I meet her gaze* Indeed." goes to the whole table. Whimsy's side (the picker) is in its own
`TURN_TO_PLAN.md` (JotunheimPress/whimsy).

## Today
- `TurnRequest` (`campaign/models.py:734`) has `mode`: `""`, `"narrate"` or `"core"`.
- `service.turn_voice` (`campaign/service.py:340`) picks the writer: the core AI, the one character
  `cast.addressed` finds in the action (`ADDRESSED_VOICE_PLAN.md`), or the narrator.
- `service.for_voice` keeps a turn written by one character in the moment: no time heading, nobody
  fades (`TurnLimits.one_voice`).
- Another take keeps the take's voice unless it has a new action or `mode: "narrate"`.
- `service.preview` and the turn route (`campaign/api.py:393`, `:414`–`:427`) pass `mode` through.
- Must not change: a request without the new field behaves exactly as today.

## Decisions
- **D-1: One new field, `TurnRequest.to`.** `""` works it out as today; `"all"` is the narrator
  writing everyone; a cast member's id is that member alone. The service keeps no memory of it: the
  client sends it on each turn. Wrong: a client that wants the service to remember has to store it
  itself. (owner: the picker and "everyone" as an option; Claude: the field)
- **D-2: Who may be picked.** A member who is in the scene, active, not the player, not held for
  the GM, with a template. Anyone else is refused before the stream with a 400 that names them
  ("Ron isn't in the scene"), so the client can reset its picker. No silent fall-back to the
  narrator: the player would get the whole table without knowing why. (Claude)
- **D-3: A picked member comes before the core AI and before the `addressed_voice` option.** The
  player said who it is to. `to` is only for `mode: ""`; with `"narrate"` or `"core"` it is refused
  as a contradiction. (Claude)
- **D-4: The narrator still takes a turn to one member when that member can't carry it out:** the
  player's own character goes somewhere (`limits.own_move`, `move_button`), or someone is called in
  (`calls_in`, `someone_arrives`, `newcomers`). The `done` event's `voice` is `""` then, so a client
  can show it. A button or a `(( note ))` no longer sends it to the narrator when `to` names a
  member: the note is for them. Wrong: a picked character sometimes doesn't answer; the alternative
  is a scene that can't move while the picker is set. (Claude)
- **D-5: Another take follows `to` when it is sent.** A retake with `to` picks the writer again by
  D-1 to D-4; without it, as today. (Claude)
- **D-6: `provenance.to`** records what was asked, beside `provenance.voice`, so a wrong turn can
  be told apart from a wrong pick. (Claude)

## Open questions
None.

## Steps
### [x] S-1: A turn can say who it is to
- Done 2026-12-18: campaign suite 1299 tests OK (46 skipped), chat and rhapsode OK, spec regenerated; 19 mutations of the rule and the routes each failed a test.
- Files: `campaign/models.py`, `campaign/service.py`, `campaign/api.py`, `openapi/v1.json`,
  `CLAUDE.md`, new `campaign/tests/test_turn_to.py`.
- Interfaces:
  - `TurnRequest.to: str = ""`; the preview route takes the same body, so it gets it too.
  - `turn_voice(state, mode, player_input="", limits=None, templates=None, to="")`.
  - `service.preview(..., to="")`, `service.generate(..., to="")`.
  - `Generated`/provenance: `to`.
- Values: `"all"` is the only word; anything else is read as a member id. Refusals: "<name> isn't
  in the scene", "<name> is held for the GM", "<name> has no template to write from", "nobody in
  this campaign has that id", "`to` goes with an action, not with narrate or core".
- Check: `.venv/bin/python -m unittest discover -s campaign/tests -t .` passes, with tests for:
  each value of `to`; each refusal; a member picked while a core AI is present; `addressed_voice`
  off; D-4's three narrator cases; a retake with and without `to`; `for_voice` applied (no time
  heading, nobody fades over 8 turns); a request without `to` unchanged. Each condition is broken
  in turn and a test fails. `python -m campaign.api` matches `openapi/v1.json`.
- Needs: nothing.
- Ticket: #177

### [x] S-2: The owner's two missed turns go to Hermione (no model call)
- Done 2026-12-18: both actions give Hermione's prompt with `to` her id, and the narrator's with `all` and with no `to`.
- Files: none in the repo.
- Check: on the owner's campaign through the live code's `service.preview` in a throwaway
  container, read-only: two replies to Hermione that don't name her with `to` Hermione's id give Hermione's prompt; with `to: "all"`
  and with no `to` they give the narrator's.
- Needs: S-1.
- Ticket: #178

### [x] S-3: Live on the workstation (changes a running service: ask first)
- Done 2026-12-19: rebuilt from `9e3f4e0` (rollback image `rollback-pre-turn-to`); health answers; the live preview route gives Hermione's prompt for the picked action and the narrator's with `all` and with no `to`. Real turns through Whimsy's picker on a scratch campaign: a picked character answered alone, also when the action named someone else; Everyone then Another take gave both.
- What: tag `localhost/narrative_engine:rollback-pre-turn-to`, then `./run-podman.sh --rebuild`.
- Undo: tag the rollback image as `latest` and `./run-podman.sh`.
- Check: `/api/v1/health` answers; the live preview route gives the same results as S-2.
- Needs: S-1, S-2, the PR merged.
- Ticket: #179

## Likely failures
1. The picked member left the scene since the client drew its picker → 400 naming them, nothing
   written → S-1's refusal tests.
2. A long one-to-one talk empties the room → nobody fades on a `one_voice` turn → S-1 (8 turns).
3. The picker is set and the player walks off → the narrator writes the move → S-1 (D-4).
4. An older client sends no `to` → unchanged → S-1.
5. The character's writer gives someone else a line (1 of 20 when measured) → kept, as for a core
   AI; not fixed here.

## Not doing
- Picking two or three characters (each would need their own writer in turn).
- The service remembering the choice between turns.
- Making the narrator's open turns less repetitive.

## Decided while building
- **D-7: The Change of scene button isn't its own case in D-4.** It always sets `own_move`, so naming `move_button` too was a condition no test could tell apart. (Claude)
- **D-8: From the code review.** (Claude)
  - A retake's pick is judged on the scene the take is written from, not today's.
  - The core AI, picked, answers as it would with no pick (it writes a move itself); only calling someone
    in sends its turn to the narrator.
  - A note that asks for time to pass ("(( skip to the next morning ))") sends a picked turn to the
    narrator, as a move does (`TurnLimits.note_time`). Time words in the action itself still don't:
    "Tomorrow after classes, then?" has to stay a question.
  - In the player's view a refused pick says only "that character can't answer just now".
  - The route waits for the last turn's late changes before it checks a pick.
