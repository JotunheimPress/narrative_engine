# Secrets some characters share

Status: approved 2026-12-29 (owner)

Some characters share a secret, and nobody else in the story may know it, say it or hint at it. After this
plan, a secret can be recorded with who knows it and what they say instead. Someone who doesn't know it is
written without ever being shown it, someone who does keeps to the cover story in front of others, and a reply
that still hints is caught before the player sees it. Only the player can let the secret out. Smaller faults
found in the same review follow in Part B. Whimsy's side (writing a secret down) is in its own
`SHARED_SECRETS_PLAN.md` (JotunheimPress/whimsy).

## Today
Found by reading a 22-turn campaign (2026-12-29). The player's character and his daughter share the truth
about where she came from, and agreed a cover story. When his father was called, he hinted at a truth nobody
had told him ("how much truth do you want me to know?"), and the daughter hinted at it to him ("our... story").

- **Who knows a fact** comes from `campaign/knowledge.py`, but only for a recorded `LoreEntry`. This secret was
  never recorded: it was plain text in a character's description, the player character's `abilities`, the
  scenario's description and the story summary.
- **One prompt, every voice.** `narrator.compile_turn` writes all characters in an open turn, with the premise,
  the summary and every present character's sheet in it. The rule "someone who doesn't know a thing can't
  mention or hint at it" is there, and didn't hold.
- **A character's own prompt leaks too.** `narrator.compile_core` leaves out the premise and the summary, but
  `_roster_line` gives the first sentence of everyone else's description, and `_player_layers` gives the
  player character's whole sheet. Built from the campaign's data without a model call, the father's own prompt
  held both halves of the secret.
- **Knowing isn't guarding.** `knowledge._say_rule` stops people who don't know from showing they do. Nothing
  tells those who know not to hint in front of others. In `compile_core`, a known entry that isn't in the
  character's own `secret_ids` is listed with no word that it is a secret.
- **Text is shown as it is written.** `service.generate` streams each token. A later check can only take text
  back (`retry`) after the player has read it.
- **Must not change:** a campaign with no shared secret (its prompts stay byte for byte the same), the player
  view's guarantees (`test_secrecy.py`), and drafts for a GM.

## Decisions
- **D-1: A shared secret is a `LoreEntry` with `guarded: true` and `cover: str`.** `content` is the truth,
  `access` who knows it, `cover` what they say instead (may be empty), `keys` the words that give it away.
  Worlds, scenarios and templates can all hold one already, and who knows it uses the existing records.
  `visibility` is `restricted`, so an older reader keeps it hidden too. (Claude)
- **D-2: It is always in force,** whether or not its keys come up, and never cut by `LORE_MAX`. (Claude)
- **D-3: A guarded turn is one where someone in the scene doesn't know a guarded secret** that somebody else
  in the scene, or the player's character, knows. Someone reached by Trump, telephone or the like counts as in
  the scene. All other turns work as today. (Claude)
- **D-4: On a guarded turn each character is written alone,** by `compile_core`. A turn to one character is
  theirs only. An open turn goes to at most 3: whoever is spoken to first, then who has been quiet longest.
  Each sees what was written before them in the turn. The narrator writes only when the turn needs it: a move,
  time passing, an arrival, or somebody with no template. Costs: more model calls, so slower. (user: separate
  writing; Claude: the order and the limit)
- **D-5: The secret is taken out of what a writer who doesn't know it is given.** Every sentence or summary
  line that holds one of the secret's `keys` is dropped from sheets, roster lines, premise, summary, memories,
  ties, recalled moments and setup. The narrator on a guarded turn counts as not knowing. This is plain text
  matching, so it is certain for the words listed and blind to others: D-7 is the second net. Turns the
  character saw themselves are never cut. (Claude)
- **D-6: A character who knows it is told to guard it,** in the closing note beside the newest message: who here
  doesn't know, the cover story as the only version to give, and no hints, loaded pauses or remarks about
  having a story or a secret. Not in the system part, where the distance lost it. (user: the behaviour)
- **D-7: Each character's part is checked before it is shown.** One short model call reads the part, the secret
  and who may not know it, and answers whether it states or hints at it, quoting the sentence. A hint gets one
  rewrite that is told what was wrong; if that hints too, the sentence is cut; if nothing is left, that
  character says nothing. A check that fails or can't be read counts as a hint. (user: the check; Claude: the
  steps)
- **D-8: On a guarded turn text arrives a character at a time,** after its check, not token by token. The
  stream sends a new `writing` event with the name of who is being written. Other turns stream as today.
  Cost: the first words come later; S-6 measures it. (Claude)
- **D-9: Only the player lets it out.** A character who doesn't know learns it when the player uses "tell", or
  when the player's own action plainly states it (the D-7 call asked of the action; unsure is no). What a
  character says never counts, so a slip can't make it known. `told` proposals for guarded entries are
  refused. (user)
- **D-10: The checks read the rules, not the option `guard`,** which is about writing the player's character
  and can be off. (Claude)

## Open questions
None.

## Steps

### Part A: shared secrets

### [x] S-1: A secret can be recorded as shared, with its cover story
- Files: `campaign/models.py`, `campaign/knowledge.py`, `campaign/service.py` (`_tell`), `campaign/hub_out.py`,
  `campaign/adventure.py`, `openapi/v1.json`, `CLAUDE.md`, new `campaign/tests/test_shared_secrets.py`
- Interfaces:
  - `LoreEntry.guarded: bool = False`, `LoreEntry.cover: str = ""` (600 characters).
  - `knowledge.guarded_from(entries, state, templates, player, present) -> List[Guarded]`, with
    `Guarded(entry, knows: List[str], unaware: List[str])`: the D-3 rule.
  - `tell` takes any cast member for a guarded entry, not only a player character.
- Values: `guarded` forces `visibility` to `restricted`. Files made before this load unchanged.
- Check: the campaign suite passes with new tests for D-1 to D-3; a guarded entry and its cover are in none of
  the player routes `test_secrecy.py` reads unless the player's character knows it.
- Needs: nothing
- Ticket: #68
- Done 2026-12-29: `campaign.tests.test_shared_secrets` → 16 passed; `test_secrecy` with a guarded entry and its cover among
  the markers → passed; the whole suite → 2335 passed; `NE_PG_LIVE=1` → 626 passed. 16 deliberate breakages, all caught.

### [x] S-2: A writer who doesn't know it is never shown it
- Files: `campaign/narrator.py`, `campaign/knowledge.py`, `campaign/memory.py`, tests
- Interfaces: `knowledge.without(text, guarded) -> str`, applied to every layer in D-5.
- Check: a fixture campaign has the marker word in every place D-5 names. The prompt of a character who doesn't
  know holds it nowhere; the prompt of one who does, does. Taking the filter off any one place fails a test. With no
  guarded entry, `test_prompt_golden.py` is unchanged.
- Needs: S-1
- Ticket: #69
- Done 2026-12-29: `campaign.tests.test_guarded_turns` → 38 passed (S-2 to S-5 together); `test_prompt_golden` unchanged. With the live
  campaign's data and the secret added in memory only, the father's prompt holds neither half of it; what is left is a
  line he said himself.

### [x] S-3: Those who know it guard it
- Files: `campaign/narrator.py` (`compile_core`), tests
- Values: the closing note, with one line per secret: "{unaware} must not learn this, or suspect there is anything to
  learn: {content} Asked about it, {name} gives only this version, as plain fact: {cover} No hints, no loaded
  pauses, no mention of a secret or a story they agreed on." With no cover: "{name} turns the talk elsewhere,
  naturally."
- Check: tests for the note's presence, its place right before the newest message's closing note, and its absence once
  everyone present knows.
- Needs: S-1
- Ticket: #70
- Done 2026-12-29: `campaign.tests.test_guarded_turns` → 38 passed (S-2 to S-5 together).

### [x] S-4: On a guarded turn each character is written alone and checked first
- Files: `campaign/service.py` (`generate`), new `campaign/secrets_check.py`, `campaign/api.py`,
  `openapi/v1.json`, tests
- Interfaces: `secrets_check.hints(model, text, guarded, speaker) -> Optional[str]` (the sentence, or None);
  the stream event `writing` `{"name": str}`; provenance `guarded: [entry ids]`, `voices: [member ids]`,
  `hints: [{"member", "sentence", "outcome": "rewritten" | "cut"}]`.
- Check: with a stand-in model: the writers and their order; no token of an unchecked part is ever sent; a rewrite,
  a cut and an unreadable answer; stop halfway stores nothing; another take, and a GM's draft, go the same way.
  Player routes never carry `hints` or `guarded`.
- Needs: S-2, S-3
- Ticket: #71
- Done 2026-12-29: `campaign.tests.test_guarded_turns` → 38 passed (S-2 to S-5 together); `test_secrecy` with every turn guarded → passed; the
  whole suite → 2381 passed; `NE_PG_LIVE=1` → 629 passed. 33 deliberate breakages of S-2 to S-5, all caught. Not tried
  with the model: that is S-6.

### [x] S-5: Only the player lets it out
- Files: `campaign/state.py`, `campaign/service.py`, tests
- Check: a character's slip changes nobody's knowledge; the player's plain statement does; a vague one doesn't; after it,
  the same scene is no longer guarded for that character.
- Needs: S-1, S-4
- Ticket: #72
- Done 2026-12-29: `campaign.tests.test_guarded_turns` → 38 passed (S-2 to S-5 together).

### [x] S-6: Measured on the scene that failed (uses the GPU: ask first)
- What: the scene copied to a scratch campaign, never the player's own, with the secret recorded. Four player
  actions with the father present, 10 runs each, on the old code and the new.
- Check: a person reads all 80 replies, marked without saying which code wrote them. New code: no reply states the
  secret, at most 1 of 40 hints at it, and the cover story is never contradicted. Report the time to the first words
  and to the end for both, and how often the check was wrong either way. If it misses, stop and report.
- Needs: S-1 to S-5
- Ticket: #73
- Run 2026-12-29, **missed, so not ticked**: 40 replies each. Given away in front of the father: new 9 of 40 (1 states it, 8
  hint), old 9 of 40. The cover contradicted: new 2, old 0. Median first words 30 s against 4 s, end 58 s against 25 s.
  All 9 came from the daughter's writer, who knows the secret (in 2 it wrote the father's lines for him); the father's own
  writer, who isn't shown it, gave away nothing. The check passed all 9 as "NONE", one of them a plain statement. It
  stepped in on 16 of 40, by the marker's reading about 6 of them for nothing. 77 replies were marked blind; the last 3
  (old) were not. Waits for Q-S6.
- Run again 2026-12-29 after S-12, **missed narrowly, so not ticked**: 40 replies, new code only, so not marked blind. Stated 0,
  hinted 2 (limit 1), the cover contradicted 2, one of them slight (limit 0). Median first words 5 s, end 37 s (34 s when
  nothing was written again, 55 s when something was). Waits for Q-S6b.
- Third run 2026-12-29 with D-29 to D-31, **missed by the same measure, so not ticked**: 40 replies, new code only, not blind.
  Stated 0, hinted 2 (limit 1): "before she ever truly existed", "just... a story to me"; the cover contradicted 1, slightly
  ("She was... is?", limit 0). No trace of the secret was found in the daughter's 40 prompts, so these look like chance
  wording. First words 5 s, end 37 s (medians). "Dad" was answered first by him in 10 of 10. In 3 replies the daughter's writer
  gave the father lines: in 2 a verb list was shadowed by another of the same name (fixed after the run); the third has no name
  by the line. In 2 the father made up facts about her mother.
- Done 2026-12-29: the pass mark was not met; the owner accepted the third run as it is (Q-S6c) and approved merging and going live.
- Q-S6b, four fixes and one more run: yes (the owner, 2026-12-29). See D-29 to D-31. "You are real" turned out to come from the
  daughter's memories, not from an earlier turn, so D-29 covers those too.
- Q-S6, whether those who know the secret should be written without it too: yes, and Fortuna where it fits (the owner,
  2026-12-29). See S-12 and D-24 to D-28; this step is run again after it.

### [x] S-12: Nobody who writes a guarded turn is shown the secret, and Fortuna decides
- Files: `campaign/secrets_check.py` (rewritten), `campaign/narrator.py`, `campaign/service.py`, `campaign/knowledge.py`, tests
- Check: `campaign.tests.test_guarded_turns`; the whole suite and Postgres; `test_prompt_golden` unchanged; then S-6 again,
  40 replies on the new code, by the same measure.
- Needs: S-6's first run
- Done 2026-12-29 (S-6 accepted by the owner, short of its mark); at its first build: `test_guarded_turns` → 48 passed; the whole suite → 2389 passed before the
  last two tests were added; `NE_PG_LIVE=1` → 629 passed; the deliberate breakages all caught, two only after those tests.
  With D-29 to D-31: `test_guarded_turns` → 55 passed; the whole suite → 2398 passed; `NE_PG_LIVE=1` → 629 passed; breakages all caught.

### [x] S-7: Live, and the player's campaign put right (changes a running service and data: ask first)
- What: tag a rollback image, back up the database, rebuild. Then, with the owner's yes: record the secret and its cover
  in the campaign's scenario; take the plain statements of it out of the daughter's description, the player
  character's abilities and the scenario's description; rewind to just before the father is introduced.
- Undo: the rollback image; the backup; the rewind keeps a checkpoint.
- Values: the rewind also undoes a tie set by hand on 2026-12-29 (the father's relation to the player's
  character), so set it again after.
- Check: the father's prompt, built from live data without a model call, holds neither half of the secret.
- Needs: S-6, Whimsy's S-1 merged
- Ticket: #74
- Done 2026-12-30: live since 2026-12-29 19:18 (#88; rollback image `localhost/narrative_engine:before-shared-secrets`,
  database backup taken before). The secret and its cover are in the scenario, known to the daughter and the player
  character through `access`; three descriptions edited; rewound (D-32); the tie set again. Check: prompts built from
  live data with a stand-in model, on a read-only connection → the father's holds neither half of the secret nor
  the cover, the daughter's has the cover, and no undone turn is in either. Same result with the daughter's old
  sheet and her new one, which the engine copies from npc_maker at the owner's next visit. No turn played yet.
### Part B: the other faults from the same review
Each is its own change, after Part A, and none waits for another.

### [x] S-8: Characters who are or look under 18 are never written romantically or sexually
- Files: new `campaign/minors.py`, `campaign/narrator.py`, `chat/prompt.py`, `campaign/assist.py`, tests in both
- Values: read from the sheet's age, description and look ("12 years old", "appears 12", "tween", "child"). Looking
  under 18 counts, whatever age is claimed. The rule is in every prompt such a character is in, comes last, and
  no option, note, style or sheet turns it off. Sheet lines that say otherwise about them are left out.
- Check: tests for ages in words and digits, "looks 12 but is centuries old", an adult described as "childlike"
  or "has a child" (not matched), and the rule in campaign, single-character and one-to-one chat prompts.
- Needs: nothing
- Ticket: #75
- Done 2026-12-29: `campaign.tests.test_minors` and `chat.tests.test_minors` → 21 passed; the whole suite → 2319 passed;
  `NE_PG_LIVE=1` on a scratch Postgres → 626 passed. 16 deliberate breakages, all caught (one only after its test was
  made stricter). On the 62 different live sheets: the 7 characters under 18 found, no adult. Not tried
  with the model then. Live since 2026-12-29 13:45 (#79); rollback image `localhost/narrative_engine:before-minors`.

### [x] S-9: "Father" and "Dad" reach the right character
- Files: `campaign/cast.py` (`addressed`, `_to`), tests
- Values: a word for a relative, called out, means the one present member whose tie to the player's character
  says so. Someone being introduced ("your granddaughter, Mira") isn't spoken to.
- Check: "Father. Allow me to introduce you to your granddaughter, Mira." goes to the father; two present relatives
  who fit the same word go to neither; the stored actions of the 2026-12-18 test pick as they did.
- Needs: nothing
- Ticket: #76
- Done 2027-01-01: the sentence goes to the father, and two relatives who fit go to neither. The memory job replaces a
  seeded "father" with a sentence, so those are read too (`cast._told_kin`). The campaign of the 2026-12-18 test is no longer
  stored; on the 44 player actions that are, read only, 3 picks changed, all to the father, and the other 41 are as before.
  Live since 2027-01-01 (#91); rollback image `localhost/narrative_engine:before-father-and-arrivals`.

### [x] S-10: Being talked about isn't arriving
- Files: `campaign/state.py`, tests
- Values: an arrival needs the member to speak or act in the turn, or the existing short question to find them
  there. Being named isn't enough.
- Check: "Aunt Fiona will sense your power" brings nobody in; a call answered by Trump, and someone walking in, still do.
- Needs: nothing
- Ticket: #77
- Done 2027-01-01: someone listed as arrived who doesn't speak is asked about with the short question (`state.ask_here`), and
  stays away unless the answer is here. If the question fails, the narration naming them is enough. A GM's draft shows them
  as a refused arrival. Tried only with a stand-in model. With S-9: the whole suite → 2412 tests pass (1 skipped), 21
  deliberate breakages all caught. Live since 2027-01-01 (#91).

### [x] S-11: A question that was answered isn't asked again (uses the GPU: ask first)
- Files: `campaign/scene_habits.py`, `campaign/narrator.py`, tests
- Values: a character's questions and set phrases from their last 6 turns go in the closing note as already used,
  and a turn that asks for advice is told to give some.
- Check: unit tests; then the scene's last action ("I wanted your counsel on this"), 10 runs before and after: advice given
  in at least 9, and the repeated question in at most 1.
- Needs: S-6 (same scratch campaign)
- Ticket: #78
- Done 2027-01-01: the failed turn replayed from its checkpoint, the character who was asked written alone, 10 replies each.
  Advice given: old code 0 of 10; new 8 of 10 (missed; marked without the key); 10 of 10 after the advice note was reworded,
  and 10 of 10 again on the code as merged (neither blind). An earlier question put again: 0 in every run, the old one too, so
  that half is shown only by unit tests. Median 22.5 s a reply on the old code, 22.7 s as merged. The advice note comes after
  the world's writing style, which there says to answer questions with questions. The replies were written without the rest of
  a guarded turn. 2422 tests pass, 20 deliberate breakages all caught. Not live yet.
## Likely failures
1. The secret is told in words not in its `keys` → the filter misses it, the check should catch it → S-6 counts it.
2. The check flags an innocent line, and characters go flat or silent → S-6 counts wrong flags; the cut is one sentence.
3. A turn takes too long, with three writers and three checks on one GPU → S-6 measures it; the limit of 3 is the lever.
4. The summary is written from turns where it was discussed, and carries it back in → S-2 filters it when read → S-2's marker.
5. The player's own message hints at it in front of others → allowed: it is theirs to do; characters may react to
   what they heard → S-5's vague case.

## Not doing
- Finding secrets in sheets by itself: the player says what is secret.
- Secrets between two characters that the player doesn't know. Those stay as they are today.
- One-to-one chats: only one character is there.
- Checking sheets for S-8 when they are written in npc_maker: worth its own ticket there.

## Decided while building
- **D-11: The chat's relationship is part of S-8** (`chat/bond.py`, `chat/service.py`; not in its file list). With a
  minor in a one-to-one chat there is no attraction and nothing physical, so the romantic stages and milestones are
  never reached, whatever the project's `intimacy` switch or a scenario's preset says. Cost if wrong: an adult read as
  a minor has their stored attraction set to 0 by the next reply.
- **D-12: Asking for it is refused, and a reply that turns sexual is stopped and not stored** (`minors.crosses`). A rule
  in a prompt is only a request to the model. It is a list of plain words: it misses what is only implied, and it also
  stops a sexual scene between adults while a minor is in view or named.
- **D-13: A sentence that could be read either way counts as under 18.** Cost if wrong: an adult loses a romance
  until their sheet is reworded.
- **D-14: What plans the story (`campaign/story.py`) gets the rule too.** Recaps, summaries and the reading of changes
  don't: they only retell what was already written.
- **D-15: The secret and its cover go through every file format** (SillyTavern World Info, cards and seed packs too, not
  only the hub and adventure files S-1 named). Otherwise a secret taken through one would come back unguarded.
- **D-16: `guarded_from` also takes `players`,** every player character when there are several: each is judged alone.
- **D-17: `hints` gives sentence numbers, not one sentence,** as the guard's judge does: several can be cut, and an answer
  that names no line of the part can't be read, so the whole part counts as a hint.
- **D-18: A character's own prompt never holds a secret they don't know, on any turn,** not only a guarded one.
- **D-19: On a guarded turn the narrator doesn't see the secret's sentences in earlier turns either.** It was there for all
  of them, and D-5 only spares the turns a character saw themselves. Cost: a private talk about it reads with gaps.
- **D-20: Someone away counts as in the scene when the turn calls, greets or reaches them** ("I trump Gérard"). Only named,
  they don't; the narrator's text is then held back until it is known they didn't come in, and written again as a guarded
  turn if they did. Cost: those turns don't stream. Nearby counts as in the scene.
- **D-21: When the scene moves or time passes, only the narrator and whoever was spoken to write,** since who comes along
  isn't known yet. Characters not written that turn are not taken to have gone quiet.
- **D-22: On a guarded turn another character's line in someone's part goes only if it was tagged as theirs.** Read from
  the words, '"Evening," she says to Old Tom' was taken for Old Tom's, and lost.
- **D-23: Everyone present who didn't know learns it when the player plainly tells it,** and may answer in that same turn.
  `writing` events go where `text` does, so not to a player's view that has no live text.
- **D-24: On a guarded turn those who know the secret are written without it too,** and given the cover as what is true
  (user). Replaces D-6, which now holds only when the player has just raised the secret with them unheard (a whisper).
  Cost: they can't think of the truth in such a scene.
- **D-25: Earlier turns and summary lines about the secret are left out of a guarded turn,** when somebody here who doesn't
  know it wasn't there for them; the player's action goes with the turn it led to. Fortuna picks them, each once per run of
  the engine; one with the secret's `keys` goes in any case. Cost: planning the cover together seems forgotten meanwhile.
- **D-26: Text streams by the sentence** (replaces D-8). Not sent, and not kept: a sentence with one of the `keys` from
  somebody who knows or from the narrator, unless the cover or the player's open words hold it too; and what a lone writer
  has somebody else say.
- **D-27: Fortuna judges, not the text model** (user: where it fits). Measured on this campaign: whether the player told it, 18
  of 18 right; which earlier turns are about it, every planning turn found and no ordinary one; whether a whole part gives it
  away, 8 of 18 found and 2 of 34 wrongly. The last is a net after the part is shown: a hit is written again once and
  replaces it. Asked sentence by sentence it flagged all 30 clean replies and took 8 s a part, so it isn't used so. Replaces D-7.
- **D-28: Without Fortuna the `keys` alone decide,** and the text model answers whether the player told it. The secret isn't in
  any prompt then either, so a miss costs less than cutting good text would.
- **D-29: What is part of it goes with it.** One earlier turn, or summary line, between two that are left out goes too, unless
  everybody was there for it; so does a memory more than half of whose turns are left out, and a recalled piece of one. To
  know, Fortuna is also asked about the newest 40 turns the summary covers, once each (12 s at most, on the first guarded turn
  after a restart). Cost: a tender moment in the middle of the planning seems forgotten meanwhile.
- **D-30: Without a name in it, Fortuna says whom the player speaks to** ("dad"). They are written first, and the others are
  told it wasn't said to them. Measured on 44 lines, 32 of them to one person: at 0.85 or more, 18 of 18 right; below that the
  order stays as D-4 has it. Showing it the line before made it worse, so it isn't shown.
- **D-31: The net of D-27 is gone.** Of the 9 drafts it sent back a person found a hint in 1, and it cost about 20 s each time.
- Not covered by S-8: a sheet that gives only a school year or a birth date isn't recognised, and text the player or GM edits
  into a stored turn isn't checked.
- **D-32: The rewind goes to just before the first slip, not to before the father is introduced, and S-7 doesn't wait
  for Whimsy's S-1.** The introduction holds nothing of the secret, so the player keeps it. Cost if wrong: one more
  rewind. Until Whimsy's S-1 is in, saving this scenario in Whimsy might drop `guarded` and `cover`. (user)
