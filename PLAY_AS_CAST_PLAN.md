# Playing as one of the cast

Status: approved 2026-12-28 (owner)

A player character can be made from a template, and in a campaign they play, that template isn't also in the cast. So
someone can play Corwin in a world whose cast has Corwin, and there is one of him. The others know him as they did.

Asked for by the owner on 2026-12-28, for Whimsy's `CLEAR_START_PLAN.md` S-5. This plan uses
narrative_engine's own names: its "world" is what Whimsy's screens call an Era.

## Today

- `cast.build` (`campaign/cast.py`) adds the player, then every template in the world's and the scenario's cast. Nothing links a
  player character to a template, so the same person is there twice.
- `Scenario.leaves_out` can drop a template, but for everyone who plays that scenario, and not without a scenario.
- Others' seeded relationships reach the player only when the player's `seed_id` is the target's. Lore names its knowers by
  template id (`knowledge.knowers`: `access`, and a template's `secret_ids`).
- `service.load` reads the world's cast again on every turn, so leaving someone out at the start alone isn't enough.

## Decisions

- **D-1: `PlayerCharacter.template_id` says which template they were made from; "" is none.** The rule follows from it wherever a
  world is composed, so nothing new is stored in a campaign and no old one changes. Cost: changing it later changes the
  campaigns that player is in. (Claude)
- **D-2: The template is only left out where its player plays.** The world, the scenario and the template don't change. (Claude)
- **D-3: The player takes the template's place in what others hold:** relationships toward it are toward the player, and what
  it knew at the start, the player knows. (Claude)

## Open questions

None.

## Steps

### [x] S-1: A campaign has one of whoever the player was made from
- Files: `campaign/models.py`, `campaign/layers.py`, `campaign/service.py` (`start`, `load`, `move`, `add_player`), `campaign/cast.py`,
  `campaign/knowledge.py`, `campaign/api.py` (`newer=("template_id",)` on players), `openapi/`, their tests.
- Interfaces: `PlayerCharacter.template_id: str = ""` in the API, exports and imports. `layers.without_played(world, players) -> World`
  drops their templates from the cast, and is used by `start`, `load` and `move`; `start` also drops them from the scenario's
  `members` and `cast`, and from `core_ai`. A relationship or an `access` that names the template means the player.
- A `template_id` that no longer exists, or isn't in this world, changes nothing. Two players made from one template:
  the second is refused with "someone already plays them".
- A player who joins a campaign where the template is already in the cast is refused with "they are already in this story".
- Check: the whole suite; new tests for a start, a later turn, a branch, a move, a fact only that template knew, a relationship toward
  it, a scenario that starts with it present, and an old player character without the field behaving as before.
- Needs: nothing
- Ticket: #59
- Done 2026-12-28: `unittest` → campaign 1,554 run, OK, 20 of them new (14 skipped), the Postgres ones again on a scratch Postgres 271 OK, chat 392 OK (19 skipped), rhapsode 199 OK

### [x] S-2: Live
- Rebuild and restart narrative_engine. **This changes a running service: ask first.** Undo: tag the image before as
  `narrative_engine:pre-play-as-cast`, and run that one.
- Check: healthy, existing campaigns open, and a test player made from a template appears once.
- Needs: S-1
- Ticket: #60
- Done 2026-12-28: healthy, same settings and mounts; all 8 campaigns of 7 projects open (read only); in a scratch project, since
  deleted, a player made from Corwin's template is the one Corwin in the cast. What runs is the image from before (b45c879) with only
  this plan's files on top, as `narrative_engine:play-as-cast`: the content hub, on `master` since, waits for its own go-live
  (jp-parent `docs/spec-content-hub.md` S-10). A rebuild from `master` has both. No turn with the real model yet.

## Likely failures

1. An import maps template ids to new ones → `template_id` is mapped with them → S-1
2. The template is deleted while its player is in a campaign → the campaign still opens → S-1
3. Whimsy sends a player without the field → the stored value is kept (`newer`) → S-1

## Not doing

- Turning a cast member of a running campaign into the player's character.
- Keeping the player character in step with later edits to the template.

## Decided while building

- **D-4: The player's member carries the template's id, in the `template_id` a member always had.** It is worked out again on
  every load from the player character, like their name. So what the template knew, and lore that names it, reach the player by the
  rules that were there already. A campaign keeps it after a move to a world without them. Cost if wrong: D-1's "nothing
  new is stored" holds for the format, not for this value. (Claude)
- **D-5: The template's names are the player's too.** Playing Corwin as "Carl", a line about Corwin means Carl, and nobody
  called Corwin is made up beside him. Cost: a persona who isn't meant to be him under another name shouldn't be made from him. (Claude)
- **D-6: People only the template names are still in the story,** and whoever it names has met the player, without a feeling made
  up for them. (Claude)
- **D-7: Someone already in a campaign's cast stays there when its player is later made from them.** Nothing is removed from a
  story that is under way. (Claude)
