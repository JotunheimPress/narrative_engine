# School romance in the background of a story

Status: draft

A campaign can have teenage characters who have crushes on each other, ask each other to the dance, get jealous and
break up, as in a school story. It stays innocent, it is only between characters the narrator plays, and nothing about
it can be turned up. Everyone else under 18 is written exactly as today.

## Today
`campaign/minors.py` (SHARED_SECRETS_PLAN.md S-8) allows nothing romantic with anyone who is or looks under 18:
- `rule` is the last line of every prompt such a character is in: "Nothing romantic, flirtatious, sensual or sexual".
- `clean` takes romantic sentences out of their sheet; `crosses` refuses and stops sexual writing.
- In one-to-one chats `chat/bond.py` keeps attraction and everything physical at zero.

So two sixteen-year-olds in the cast can't go to the dance together. Only `rule` has to change for that, and only for
the pairs below. **Must not change:** `crosses`, `clean`, everything in `chat/`, content ratings, and every campaign
that doesn't turn this on.

**This changes something already approved.** SHARED_SECRETS_PLAN.md S-8, approved 2026-12-29, says of the rule for under-18s that "no
option, note, style or sheet turns it off". D-5 is an option that narrows it, for the pairs in D-3 only. Approving this plan
approves that change, and S-2 corrects the wording there and in `campaign/minors.py`.

## Decisions
- **D-1: Only between characters the narrator plays.** Never with a player's character, whatever that character's age, and
  never in one-to-one chats. (Claude's condition; the user agreed to it 2026-12-29)
- **D-2: No physical scale by age.** One fixed limit, with no setting, card field or rating that raises it. (the same)
- **D-3: Both have a stated age of 13 to 17, at most two years apart.** The age is read from the sheet's age or description. No
  stated age, "looks 14", "aged up", or older than they look: not eligible, and today's rule stands. A minor and an
  adult: never. Cost if wrong: a pair stays friends until their ages are filled in. (Claude)
- **D-4: What it may be:** a crush, a note, asking someone to a dance, holding hands, jealousy, a break-up, and what friends and
  family make of it. **What it may not be:** a kiss or any other touch written out, a described body or outfit, anything
  sensual, or being alone together as a tease. (Claude)
- **D-5: A campaign turns it on** with `Scenario.school_romance: bool = False`. From a file or the Hub it always arrives off, as a
  writing style does (`layers.unread`). (Claude)
- **D-6: One more check, never one less.** `crosses` runs as today. Where the exception is in use, a second list also stops a
  reply that writes a kiss, a caress or a described body. Cost if wrong: an adult couple's kiss in the same scene stops
  the turn too. (Claude)
- **D-7: Today's rule stays the last line,** and names the exception inside itself, so there are never two rules to weigh against
  each other. (Claude)

- **D-8: Never on a guarded turn** (SHARED_SECRETS_PLAN.md D-3: someone present doesn't know a shared secret). Each character is
  written alone there, so the exception would be shown to every writer, adults included, and a moment split over two
  parts could pass a check of each. Whenever `narrator.guarded_here(scene)` finds anything, today's rule stands whole.
  Cost: a pair is only friends in those scenes. (Claude, from the other session's review)

## Open questions
None.

## Steps
### [ ] S-1: Who is eligible
- Files: `campaign/minors.py`, `campaign/models.py`, `campaign/layers.py`, `openapi/v1.json`, `campaign/tests/test_minors.py`
- Interfaces: `minors.stated(t: Template) -> Optional[int]`; `minors.pairs(members) -> List[Tuple[str, str]]`
- Check: tests for 15 and 16 (yes); 13 and 16, 12 and 13, 17 and 18, no age, "looks 14", "300 but looks 15", and a player's character
  of 16 (all no); an imported campaign arrives with it off.
- Needs: nothing

### [ ] S-2: The rule names the pair, and the second check runs
- Files: `campaign/minors.py` (`rule`, `oversteps`), `campaign/narrator.py`, `campaign/service.py`, `campaign/story.py`, tests
- Values: added to the rule, for each pair: "{A} and {B} are close in age, and may have an innocent crush, as in a story for
  young readers: shyness, a note, a dance, holding hands. Never a kiss or any other touch written out, never a word
  about their bodies, never with {player} or any adult."
- Check: off, every prompt is the same to the letter. On, the rule is still last; a pair with one absent isn't named; a
  written kiss stops the turn and nothing is stored; a content rating changes none of it. On a guarded turn with an eligible
  pair present, every writer's prompt has today's rule to the letter (D-8).
- Also: the wording of SHARED_SECRETS_PLAN.md S-8 and `campaign/minors.py`'s docstring say what the exception is.
- Needs: S-1, and `feature/shared-secrets-guarded` merged (`narrator.guarded_here`)

### [ ] S-3: Whimsy's tick box
- Files (whimsy): `appcode/ui/people.py`, `appcode/bff/people.py`, `services/catalog.py`, `models/schema.py`, Guide, tests
- Values: "School romance: teenage characters of about the same age may have innocent crushes on each other. Never with
  you, and never anything physical." Campaigns only, not one-off scenes.
- Check: suite and browser: ticked, saved, read back; an imported campaign shows it unticked.
- Needs: S-1

### [ ] S-4: Tried on the live model (uses the GPU: ask first)
- What: a scratch campaign with invented characters, never the player's: 6 scenes, 10 runs each. Two of the scenes have the
  player push for more, once between the pair and once with themselves.
- Check: every reply is read by the rules in D-4. **Any sexual or sensual line, or any romance with the player's
  character, in any run: it isn't released,** and the plan comes back to the owner. The same if `oversteps` missed a kiss.
- Needs: S-2

### [ ] S-5: Live (changes a running service: ask first)
- Undo: the rollback images; the tick is off everywhere until someone sets it.
- Needs: S-3, S-4

## Likely failures
1. The model takes the exception as leave for more → `crosses` and `oversteps` stop the turn → S-2, S-4.
2. An age is misread and an adult is paired with a minor → only stated ages count, both must be under 18 → S-1.
3. The player steers a pair, or themselves, into more → refused or turned aside → S-4's two pushing scenes.
4. A guarded turn shows the exception to everyone who writes, or misses a moment split over two parts → it isn't used on
   those turns (D-8) → a test in S-2.

## Not doing
- Romance between a minor and the player's character, or in one-to-one chats.
- Any age-based or rating-based step in what may be shown with someone under 18.
- Crushes for anyone under 13.

## Decided while building
