# The character you speak to answers

Status: approved 2026-12-18 (owner)

In a group, every character speaks up on every turn, so the player can't hold a conversation with one of them. After this plan, when the player's action names one character in the scene, that character's own writer answers the turn, and nobody else speaks. Turns that name nobody, or several people, stay with the narrator as today.

## Today
- **Who writes a turn** is decided in `service.turn_voice` (`campaign/service.py:340`). It returns the scene's core AI, or None for the narrator. A core AI exists only when the GM makes a side character one (`cast.core_ai`); there is at most one.
- **The single-character writer** is `narrator.compile_core` (`campaign/narrator.py:1200`). It takes any cast member: their own template, only what they know, the turns they witnessed, and `CORE_RULES` ("You write only {name}"). Its reply cap is `CORE_MAX_TOKENS` (350).
- **After the reply,** `narrator.keep_voice` (`campaign/narrator.py:917`) and `guard.guard_segments` already take a `voice` member. The narration event stores `provenance.voice` (the member id), and the turn's `done` body carries `voice` (their name).
- **A retake** replays the turn's voice through `service._replay_voice` (`campaign/service.py:436`), which looks only at the core AI.
- **`mode`** on a turn is `""`, `"narrate"` or `"core"` (`service.MODES`). `"narrate"` always gives the narrator.
- **What was measured (2026-12-18, the owner's Great Hall scene, GPU, nothing stored):**
  - Today: Harry, Hermione and Ron all speak in 11 of 12 turns, also when only one is addressed.
  - Telling the model who takes part, fewer notes about the others, a calmer history, and another chat format: no real change (7 or 8 of 8 turns).
  - Cutting lines after writing (#169) lost conversation and was reverted (#170).
  - The single-character rules on an addressed turn: only that character spoke in 4 of 4 turns, at 110–229 words. That prompt was put together by hand, not by `compile_core`.
- **Must not change:** a scene with a core AI, turns in `"narrate"` or `"core"` mode, held members (#34), and what is stored for turns already taken.

## Decisions
- **D-1: The addressed character is the one cast member the action names.** They must be in the scene, not the player, not held, and have a template. A possessive doesn't count ("Ron's plate"). Names are matched with `cast.named_in`, on the action without its `(( note ))`. If this is wrong, a turn goes to one character when the player wanted the table; `"narrate"` mode and a retake are the ways out. (Claude)
- **D-2: Only when nothing else decides the voice.** The rule applies with mode `""`, no core AI in the scene, an action that isn't empty, and no call for someone outside the scene (`service.calls_in`). A turn whose direction moves the scene or time also stays with the narrator, since one character can't move it. (Claude)
- **D-3: They answer without becoming the core AI.** No tier change and no cast event: the choice lasts one turn. The turn is stored like a core AI's turn, with `provenance.voice`. Costs: they get no "since you last spoke" notes, which only a core AI has. (Claude)
- **D-4: A campaign option turns it off.** `CampaignOptions.addressed_voice`, default true, so existing campaigns get the behaviour. Whimsy needs no change for the default; a switch in its settings screen is its own ticket. (Claude; the owner may want it off by default)
- **D-5: A retake keeps the voice.** `_replay_voice` returns the member who answered, core AI or not, if they are still in the scene; otherwise the narrator. (Claude)
- **D-6: Open turns are not changed here.** A question to the whole table, or a plain action, stays as busy as today. A director step for those is a later plan, if this one holds up. (Claude)

## Open questions
- None.

## Steps
### [x] S-1: A turn that names one character is theirs
- Done 2026-12-18: campaign 1289 tests OK (46 skipped), chat OK, rhapsode OK; spec regenerated and matching; 12 mutations of the rule each failed a test.
- Files: `campaign/service.py`, `campaign/cast.py`, `campaign/models.py`, `campaign/tests/test_narrator.py`, `campaign/tests/test_cast.py`, `openapi/v1.json`, `CLAUDE.md`
- Interfaces:
  - `cast.addressed(state, text) -> Optional[CastMember]`: the D-1 rule.
  - `service.turn_voice(state, mode, player_input, direction="", options=None)`: the core AI as today, else `cast.addressed` under D-2.
  - `CampaignOptions.addressed_voice: bool = True`, and `CampaignOptionsRequest.addressed_voice: Optional[bool]`.
  - `service._replay_voice` as in D-5.
- Check: the campaign suite passes with new tests for each line of D-1 and D-2 (one named, two named, a possessive, held, away, no template, a core AI present, each mode, the option off, a call for someone outside, a scene-moving direction) and for D-5. Each condition is mutated and a test fails. `python -m campaign.api` matches `openapi/v1.json` after it is regenerated.
- Needs: nothing
- Ticket: #172

### [x] S-2: The rule picks the right turns on the owner's campaign
- Done 2026-12-18: of 34 stored actions, 10 go to one character (McGonagall 3, Hermione 5, Ron 1, Morrow 1) and 24 stay with the narrator. The owner read the first list (11) and asked for the "spoken to" rule (D-9), which sent turn 112 back to the narrator.
- Files: none in the repo (a throwaway script)
- Check: for every stored player action in the Haldon campaign, the script prints who would answer under S-1, using the state as it is now. No model call. The owner reads the list. A turn that goes to one character when it was meant for the table is a fault in D-1, to be fixed before S-3.
- Needs: S-1
- Ticket: #173

### [x] S-3: Measured through the real prompt (GPU: ask first)
- Done 2026-12-18: 20 turns (5 actions, 4 runs) through `compile_core` on the branch. Only the addressed character spoke in 19; none had a line for the player or a turn marker; 44–240 words, about 21 s a turn. The miss: a Ron turn at the 350-token cap, where Harry got one line and a sentence about the raven was tagged as Ron's. The owner read five turns and approved.
- Files: none in the repo (a throwaway script on the branch's code; the campaign is read, never written)
- Values: 5 addressed actions on the owner's current scene, 4 runs each. They include one to the raven and one long question.
- Check:
  - Only the addressed character speaks in at least 18 of the 20 turns.
  - No turn has a line written for the player.
  - Nothing after `keep_voice` is tagged for the wrong character. The hand-made prompt gave Ron a line about Harry at the 350-token cap.
  - The owner reads at least 5 of the turns in full before S-4.
- Needs: S-1, S-2
- Ticket: #174

### [ ] S-4: Live on the workstation (changes the running service: ask first)
- Check: a rollback image is tagged, then `./run-podman.sh --rebuild`. Health answers. In Whimsy, one turn addressed to one character and one open turn, in a scratch campaign: the first has one speaker and `voice` set, the second is the narrator's.
- Undo: tag the rollback image as `latest` and run `./run-podman.sh`.
- Needs: S-3 and the owner's yes
- Ticket: #175

## Likely failures
1. The action names one character in passing ("I pass Hermione the salt and ask the table…") → the table is silent but for her → S-2's list shows how often; D-1 is tightened if it does.
2. The character has a thin template (the raven has one line) → the writer has little to go on → S-3 includes a turn to the raven.
3. The reply hits the cap mid-thought, or carries a line about someone else under the character's tag → `keep_voice` and `drop_unfinished` tidy it → S-3's third check.
4. A retake after the character left the scene → the narrator answers, no error → S-1's D-5 test.
5. The model writes the player's reply after the character's (#171) → cut by `cut_next_turn` → covered by #171's tests; S-3's second check confirms it.

## Not doing
- Open turns (D-6).
- A switch in Whimsy's settings screen (D-4).
- "Since you last spoke" notes for a character who isn't the core AI (D-3).
- A scene that has a core AI: they still answer, as today, whoever is named.

## Decided while building
- **D-10: What the code review changed (2026-12-18).** (Claude)
  - **When the narrator keeps the turn** replaces D-2's and D-7's test. It is the narrator's when the player's own character goes somewhere (`own_move`), someone is to come in, or the turn has a button or a `(( note ))`. A move word alone ("did you go to the library?") or someone away being named no longer sends it to the narrator.
  - **The turn stays in the moment.** `service.for_voice` clears `expects_time` and `may_move` on the turn's limits, so a question with "tomorrow" in it doesn't ask the character's writer for a time heading. It also sets `one_voice`, so nobody fades from the scene for turns they couldn't be written in.
  - **Another take** is the same character's, unless it comes with a new action or `mode: "narrate"`: then the voice is chosen again. This is the way out D-1 promised.
  - **Reading the action:** speech in quotation marks, "Hey Mara", "Mara can you…", "Mr. Vell" and a name before a contraction ("I ask Mara what's wrong") now count. An action to two people ("Morrow, … *I smile at Hermione*") stays the narrator's.
- **D-9: Spoken to, not only named (owner, 2026-12-18).** S-2 showed "She and Hermione think alike" going to Hermione. A character now counts only when their name is called out ("Miss Granger, …", "I'm good, Ron... thanks") or is in something the player's character does ("I turn to Harry", an `*action*`): `cast.spoken_to`. This replaces D-1's "names". If wrong: a turn that only mentions someone in a sentence starting with "I" still goes to them ("I pass Hermione the salt and ask the table").
- **D-8: A retake needs no "still in the scene" check.** D-5 sent a retake to the narrator if the character had left. A retake is only allowed while the turn is the last thing that happened, and it is rewritten from the state before it, where the character was in the scene. So the check could never fail and isn't written. (Claude)
- **D-7: Words about time don't send a turn to the narrator.** D-2 kept turns that move time with the narrator. `TurnLimits.expects_time` is also set by words like "tomorrow" or "after classes", so "Tomorrow after classes, then?" to Hermione would have gone to the narrator. Only what may move the scene counts (`may_move`, which the Time skip and Change of scene buttons set), or someone being brought in. If wrong: a character answers "we wait until dusk" and time doesn't move until the next turn. (Claude)
