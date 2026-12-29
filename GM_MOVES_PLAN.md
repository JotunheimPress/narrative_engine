# The GM picks what happens next, before it is written

Status: approved 2026-12-29 (owner)

In Approve mode the GM sees a reply only once it is written, and a wrong one costs a whole rewrite. After this
plan the engine can first offer three one-line next moves, with the bad ones marked and why. The GM picks one, and
the draft is written from it. This is a prototype: S-3 decides whether it is worth a screen. MythWarden's side is in
its own `GM_MOVES_PLAN.md` (JotunheimPress/mythwarden).

## Today
- A draft is `service.draft_turn` (`campaign/service.py`): narration, guard and extraction, then stored for the GM.
  Every check comes after the prose.
- A turn already takes a private `direction`, of which the prompt reads 400 characters. With one, the narrator
  writes the turn (never a character alone) and the storyteller's push is left out (`service.scene_for`).
- `assist` with `suggest` offers the *player* three moves from the player's view. It is not this, and stays as it is.
- Fortuna answers yes/no questions with a probability (`chat/fortuna.py`). Campaign turns on `master` don't use it.
- **Must not change:** turns and drafts that don't use moves (`test_prompt_golden` stays the same), and what a player
  can see (`test_secrecy.py`).

## Decisions
- **D-1: A picked move is the draft turn's `direction`.** No second way to write a turn. S-3 measures whether the
  narrator follows it. Cost if wrong: one closing line of its own in the prompt. (Claude)
- **D-2: Three moves from one model call,** on the narrator's own compiled prompt with only the closing note
  replaced, so KoboldCPP can reuse the prompt it has read. (user: three; Claude: how)
- **D-3: A move is what the world or its people do,** never what the player's character does, says or feels. (Claude)
- **D-4: Rules refuse, Fortuna advises.** A move a rule refuses can't be picked. One Fortuna doubts is marked, but the
  GM may still pick it: its judgement here is unproven, and the GM knows the story. (Claude)
- **D-5: Without Fortuna the rules alone decide,** and the answer says `checked: false`. The 24B model isn't asked
  instead: it would double the wait. (Claude)
- **D-6: Moves aren't stored, but the choice is.** An approved draft keeps what was offered, what was marked and what
  was picked in its provenance, for tuning now and perhaps for training later. (Claude)

## Open questions
None.

## Steps

### [x] S-1: The engine offers three moves, and rules refuse the bad ones
- Files: new `campaign/moves.py`, `campaign/service.py`, `campaign/models.py`, `campaign/api.py`, `campaign/access.py`
  (GM only), `openapi/v1.json`, new `campaign/tests/test_moves.py`
- Interfaces: `POST …/campaigns/{id}/moves` `{input, direction}` (operation `offer_moves`) →
  `{moves: [{id, text, refused, doubt}], checked, revision}`. `refused` and `doubt` are the reason, or "".
- Values: 3 moves, at most 160 characters each, 200 tokens for the call, 60 s at most. Refused by rule: it names an NPC
  the GM holds; its subject is the player's character; it crosses `minors.crosses` with a minor in the scene; it
  repeats another move. Like `assist`, it makes a memory job step aside. Refused as a whole while a turn is being
  written or a draft is open. Fewer than three usable lines are returned as they are; none is an error that says to
  try again.
- Check: `.venv/bin/python -m unittest campaign.tests.test_moves campaign.tests.test_secrecy`: each rule, no event or
  revision made, a player's token refused, a model that answers with prose or nothing.
- Needs: nothing
- Ticket: #83
- Done 2026-12-29: `test_moves` → 12 passed, also with `NE_REQUIRE_CALLER=1`; the whole suite → 2337 ran, one stale route count
  put right and run again; 9 deliberate breakages, all caught. Not tried with the model: that is S-3.

### [x] S-2: Fortuna marks doubtful moves, and the choice is kept
- Files: `campaign/moves.py`, `campaign/service.py`, `campaign/models.py`, `openapi/v1.json`, `campaign/tests/test_moves.py`
- Interfaces: `TurnRequest.plan: {offered: [move], picked: id}`, only with `draft`; kept on `Draft.plan`, and on approval in
  the narration's `provenance.plan`.
- Values: per move, "does this decide something for the player's character?" (doubt from 0.3, the chat guard's
  threshold), and for each hidden fact in this turn's lore, at most 3, "does someone act on this who doesn't know it?"
  (doubt from 0.6, to be set from S-3). Who knows it comes from `knowledge.knowers`. 6 s for all of it, then D-5.
- Check: `test_moves` with a stand-in Fortuna: above and below each threshold, Fortuna off, slow and broken;
  `test_drafts` and `test_secrecy` pass with a marker in `plan`; the whole suite passes.
- Needs: S-1
- Ticket: #84
- Done 2026-12-29: `test_moves` → 19 passed; `test_secrecy` with a marker in a waiting and an approved plan → passed; the whole
  suite → 2344 passed; drafts and moves on Postgres → 34 passed; 10 deliberate breakages, all caught.

### [ ] S-3: Measured: is it worth a screen? (uses the GPU: ask first)
- Files: new `eval/campaign/moves.py`, `eval/campaign/moves_cases.json`
- What: 12 written situations on the example worlds, in a throwaway store. For each: the three moves, then one draft
  from the first unmarked move and one with no move. The owner reads them, the two drafts not labelled.
- Check, all of: in at least 10 of 12, two or more moves are worth picking; at least 10 of 12 drafts do what their move
  said; at most 3 of 36 moves are marked wrongly; the moves take at most 15 s (median); the draft with a move is liked
  as much or better in at least 8 of 12. **If it misses, stop and report: MythWarden's part isn't built.**
- Needs: S-2
- Ticket: #85

### [ ] S-4: A move can't let out a shared secret
- Files: `campaign/moves.py`, `campaign/tests/test_moves.py`
- What: a picked move goes to every writer, so on a guarded turn it could show the secret to one who isn't meant to see
  it. A move that holds a guarded secret's words (`knowledge.holds`) is refused by rule.
- Check: `test_moves`: refused on a guarded turn, untouched on any other.
- Needs: S-1, and `feature/shared-secrets-guarded` merged (`SHARED_SECRETS_PLAN.md`)
- Ticket: #86

### [ ] S-5: Live (changes a running service: ask first)
- What: tag the running image as a rollback, then `./run-podman.sh --rebuild` from a clean `master`. No migration. To
  undo: start the tagged image.
- Check: health is ok, an ordinary Whimsy turn and an ordinary MythWarden draft still work, and `POST …/moves` answers.
- Needs: S-3 passed, S-4
- Ticket: #87

## Likely failures
1. The three moves are one idea said three ways → the prompt asks for a different person or cause in each → S-3's reading.
2. KoboldCPP doesn't reuse the prompt, so the wait doubles → S-3 reports the time of the moves and the draft apart.
3. Fortuna queues behind another app → 6 s, then `checked: false` → S-2.
4. The campaign moves on between offer and pick → the draft is written from the state as it is now; the move is only a
   direction → S-1.

## Not doing
- Whimsy: it would delay the first words of every turn.
- Simulating a move's consequences several turns on, a learned ranker, or JEPA.
- Several players' actions in one turn (`actions`): one action, as MythWarden sends today.

## Decided while building

- **D-7: A move that crosses the line about minors isn't shown at all,** not shown as refused: nobody needs to read it.
  Cost if wrong: the GM sees two moves and not why. (Claude, S-1)
- **D-8: When the storyteller wants something to happen this turn, the question says so.** A picked move is a direction,
  and a turn with one leaves the storyteller's push out, so the moves carry it instead. (Claude, S-1)
- **D-9: No usable line is asked for once more,** then it is an error. (Claude, S-1)
- **D-10: The kept plan also has `own`, the line a GM wrote instead,** beside `offered` and `picked`: a move written by hand
  says the three weren't good enough, which is worth knowing. (Claude, S-2)
