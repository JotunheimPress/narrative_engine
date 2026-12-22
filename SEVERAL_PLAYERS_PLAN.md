# Several players in one campaign, each seeing only what their character knows

Status: approved 2026-12-22 (owner)

A campaign takes up to eight player characters, who act together in one turn. What each player may see is
their own character's: what that character learned, was told or was there for. narrative_engine enforces it
with the caller's token, so a client bug can't show one player another's secrets. This is what Mythwarden's
S3 table needs (up to 5 players, Mythwarden D-6; X-2 and X-3). Closes #6 and #7, and builds the
narrative_engine part of jp-parent `docs/spec-shared-auth.md` (S-5, S-6).

Whimsy doesn't change. A campaign with one player reads, prompts and answers exactly as today.

Three parts, each shippable on its own: **A** several players (S-1 to S-6), **B** knowledge per character
(S-7, S-8), **C** enforcement (S-9 to S-11). S-12 is the records.

## Today
Read on 2026-12-22 at `484f958`.

- **One player, two assumptions.**
  - `Campaign.player_id` (`campaign/models.py:456`) and `WorldState.player()` (`models.py:642`, the first member
    with role `player`). `service.load` (`campaign/service.py:72-85`) puts that one `PlayerCharacter` in
    `Parts.player`, and every later step reads `p.player`.
  - Parsed narration tags the player's lines with the literal member id `"player"`
    (`campaign/narrator.py:894-924`).
- **Start:** `service.start` (`service.py:145-178`) and `cast.build` (`campaign/cast.py:61-77`) add one player
  member. `CampaignCreate.player_id` (`models.py:727`).
- **A turn:** `TurnRequest.input` (`models.py:734`) has no actor. One `player_action` event with
  `participants=[p.player.id]` (`service.py:963`). The prompt names one `{user}` throughout (`CAMPAIGN_RULES`,
  `narrator.py:143-166`; the closing note, `narrator.py:818-830`), and has one player layer (`about_user`,
  `control_note`, `secrets_note`; `narrator.py:716-739`, `campaign/player.py:34-94`).
- **The guard** (`campaign/guard.py`) protects one persona, with one name, one pronoun and one `control`
  (`guard_candidates` 165-219, `guard_segments` 351-372).
- **State and memory:**
  - `state.apply` (`campaign/state.py:352`) credits discoveries to the one player, and puts them in the
    campaign-wide `discovered_secret_ids`.
  - `met_player` (`cast.py:631-640`) and the relation edit (`cast.py:890-904`) target the one player.
  - `memory.witnessed` (`campaign/memory.py:159-175`) takes the one action before a narration.
  - `jobs.py:251` loads `camp.player_id`.
- **Knowledge:**
  - `CharacterKnowledge.revealed_to_player: bool` (`models.py:476`).
  - `knowledge.player_knows` and `player_view` (`campaign/knowledge.py:43-75`) take one player.
  - `annotation` (`knowledge.py:78`) writes "{user} knows it".
- **Player view:**
  - `GET …/player-view` (`campaign/player_view.py`) and a turn with `view: "player"` (PLAYER_VIEW_PLAN.md) are
    safe for one player who isn't the author.
  - `campaign/access.py` lists what a player may reach, and `campaign/tests/test_secrecy.py` plants markers and
    walks every route.
- **No auth:**
  - `/api/v1` is open. `CampaignDeps.tenant(project_id)` (`campaign/api.py:60`) sees no caller.
  - `campaign/auth_context.py` only carries the caller's token on to npc_maker; it never verifies it.
  - bifrost has the verifier (`bifrost/auth/jwks.py`, `tokens.py`), and jp-auth runs on this machine.
  - Whimsy already sends its user's token (`whimsy/services/ne_client.py:59`). Mythwarden's calls to
    narrative_engine send none.
- **Storage:** the running copy is on Postgres (`campaign/pg.py`, `campaign/db/`, Alembic). Campaigns and states
  are JSON documents, so adding fields to them needs no migration. A new table does.
- **Must not change:**
  - Everything Whimsy calls, for a campaign with one player: requests, answers, segment ids (`"player"`), and
    the prompt, byte for byte (likely failure 1).
  - `chat/` (1:1 chats have their own `player_id`).
  - Adventure and seed pack formats.

## Decisions
- **D-1: Knowledge is per character, and #7 is in this plan, enforcement included.** (user, 2026-12-22)
- **D-2: A turn carries a list of actions, `[{player_id, text}]`.** A round sends everyone's actions in one
  turn, and free-flowing play sends one. The narrator answers them together. `input` stays as it is, as one
  action by the only player. (user, 2026-12-22)
- **D-3: `Campaign.player_ids: List[str]`, with `player_id` kept as the first.**
  - An old campaign loads with `player_ids = [player_id]`, and one-player clients read `player_id` as before.
  - Cost if wrong: a field to drop later. (Claude)
- **D-4: At most 8 players per campaign (`PLAYERS_MAX = 8`).** Above Mythwarden's 5, so it never binds there.
  Each player's layer gets a share of the prompt's player budget, so the limit keeps every layer useful.
  (Claude)
- **D-5: In a campaign with several players, segments carry the player's member id, not `"player"`.** A
  campaign with one player keeps `"player"`, so Whimsy sees no change. Two forms cost a line in each reader,
  `segment_player(seg, state)`. (Claude)
- **D-6: Each action is its own `player_action` event, with `actor` (the member id) in its payload.**
  - The turn's events are the actions in the order given, then the narration.
  - Old events read their actor from `participants[0]`.
  - Memory, recall, Write for me, recap and the prompt's history name each action's actor: "Ana: I open
    the door."
  - A campaign with one player writes the history line exactly as today, with no name (D-17). (Claude)
- **D-7: The narrator writes for no player character.**
  - The rules and closing note name them all: "A human plays each of Ana and Bo … never write what Ana or Bo
    say".
  - The guard runs once for each player character, with that character's `control`, name and pronouns.
  - Only the acting players' own action text counts as "retelling the action" (`_user_acts`).
  - When two player characters share a pronoun, a sentence that opens with it is a candidate for both
    (likely failure 3). (Claude)
- **D-8: One player layer per player character, sharing today's player budget (`SHARES["player"]`).**
  - The acting players' layers come first, then the others, and each is cut to its share.
  - Each layer's secrets stay narrator-only, as today. (Claude)
- **D-9: Discoveries and revelations go to characters, not the campaign.**
  - A discovery adds a `CharacterKnowledge` row for each player character present at the turn, and nobody
    else. Characters elsewhere learn it only when told (Mythwarden R-35).
  - `discovered_secret_ids` stays, as "someone found this out", for the narrator's bookkeeping. It no longer
    makes anything visible to a player.
  - `revealed_to_player: bool` becomes `revealed_to: List[str]`, of player member ids.
  - An old state loads with its discoveries and `True` flags given to its one player. The rows are written
    when the state is next saved.
  - Cost if wrong: a party that expects shared discoveries sees them only for those present. The GM can
    tell the others (S-7's cast action). (Claude)
- **D-10: The inventory stays the party's, one list.** In one scene it's visible at the table. A split party
  (Mythwarden S4) may want it per character, and that's listed under "Not doing". (Claude)
- **D-11: A player sees the events their character witnessed (`memory.witnessed`), from the turn they joined.**
  The same rule the NPCs' memory already uses. (Claude)
- **D-12: The viewer is named before auth is on, and resolved from the caller after.**
  - Until S-10 is enforced, the player routes take `player_id` (a query value, or a body field on `play_turn`,
    `assist`, `write` and `recap`).
  - Once enforced, a player's caller resolves to their own character (S-10), and naming another one is refused
    (403).
  - A campaign with one player defaults to it, so Whimsy sends nothing new. (Claude)
- **D-13: Enforcement is jp-parent shared auth S-5 and S-6 as approved there.**
  - A caller is required, and every route has a rule from `campaign/access.py`.
  - A campaign's GM and players live in a `campaign_members` table here (jp-parent D-1). Invitations stay in
    Mythwarden (Mythwarden S1B D-4): its GM's call adds a member.
  - It is off until `NE_REQUIRE_CALLER=1` is set, so turning it on is one step (S-11) that waits for both
    clients to send tokens. (Claude, from jp-parent's approved spec)
- **D-14: Players join and leave during a campaign.**
  - `POST /campaigns/{id}/players {player_id}` adds a present player member.
  - `DELETE /campaigns/{id}/players/{player_id}` marks the member `status: "left"`. Their history and what they
    knew stay.
  - The first player can't be removed, since they are `player_id` (D-3). (Claude)
- **D-15: Scenario seeds "toward the player" go to the first player.** Others start as strangers to the NPCs.
  An opening's `{{user}}` becomes every player's name, joined with "and". (Claude)
- **D-16: A turn's `to` may not name a player character.** Nobody's AI voices them, as today for the one
  player. (Claude)
- **D-17: The one-player prompt is held byte for byte against `master`.** A golden test compiles fixture
  campaigns on both and compares. Every prompt change is behind "several players". (Claude)

## Open questions
- **Q-1 (owner, when Mythwarden's S3 plan is written):** Mythwarden must send each user's token to
  narrative_engine, which it doesn't today. S-11 waits for that, and so does Mythwarden's use of the per-player
  views. That work is Mythwarden's, in its own plan.
  *Note 2026-12-22:* Mythwarden has no jp-auth tokens to send yet. Its sign-in is built-in development accounts
  (`auth.py`), and the owner deferred real sign-in until before UAT (2026-12-07). So Q-1 waits for that
  Mythwarden work: sign-in through jp-auth, accounts in its project, its invitations as narrative_engine
  members, and tokens sent on every call. The owner chose (2026-12-22) to merge S-1 to S-10 with the check off
  meanwhile; S-11's second half and S-12 follow on a new branch.
- **Q-2 (Claude, for S-11):** which jp-auth address and JWKS path the running copy should use
  (`NE_AUTH_JWKS_URL`). Read from the running jp-auth at S-11; no new service. S-9 needed none: tests use keys
  made for the run.

## Steps

### Part A: several players

### [x] S-1: A campaign holds several player characters
- Files: `campaign/models.py`, `campaign/service.py` (`start`, `load`, `delete_player`), `campaign/cast.py`
  (`build`, `fill_relations`), `campaign/start.py`, `campaign/api.py`, `campaign/files.py`, `campaign/pg.py`,
  `openapi/v1.json`, a new `campaign/tests/test_players.py`
- Interfaces:
  - `Campaign.player_ids: List[str]`.
  - `CampaignCreate.player_ids: List[str] = []`, used when `player_id` is empty.
  - `WorldState.players() -> List[CastMember]`, active ones in campaign order. `WorldState.player()` stays, as
    the first.
  - `WorldState.player_member(player_id) -> Optional[CastMember]`.
  - `Parts.players: Dict[str, PlayerCharacter]`, with `Parts.player` as the first.
  - `POST …/campaigns/{id}/players` and `DELETE …/campaigns/{id}/players/{player_id}` (D-14), operation ids
    `add_campaign_player` and `remove_campaign_player`, both `NOT_PLAYER`.
  - The `campaign_created` event's payload gains `player_ids`.
- Values:
  - `PLAYERS_MAX = 8`.
  - Refused with 400: "a campaign has at most 8 players", "{name} already plays in this campaign", "the
    first player can't leave".
  - `delete_player` refuses a player in any campaign's `player_ids`.
- Check:
  - `test_players.py`: create with three players, add one, remove one, refusals, and an old campaign
    document without `player_ids` loads as `[player_id]`.
  - The full suite passes.
- Needs: nothing
- Ticket: #22
- Done 2026-12-22: `unittest campaign.tests.test_players` → 7 passed; whole suite 1,528 passed in 6 parts (46 skipped, as before).

### [x] S-2: A turn takes the players' actions
- Files: `campaign/models.py` (`TurnRequest`), `campaign/service.py` (`scene_for`, `commit`, `done_body`),
  `campaign/narrator.py` (history), `campaign/recall.py`, `campaign/assist.py`, `campaign/memory.py`
  (`witnessed`)
- Interfaces:
  - `TurnRequest.actions: List[TurnAction]`, where `TurnAction = {player_id: str, text: str}`.
  - `input` and `actions` together are refused.
  - `player_action` event payload `{text, actor}` (D-6).
  - `event_actor(ev, state) -> str`.
- Values:
  - Each action's text is capped at today's `PLAYER_INPUT_CHARS`.
  - Refused with 400:
    - "{name} isn't in the scene" (not present);
    - "{name} has already acted this turn" (a duplicate);
    - "{id} doesn't play in this campaign".
  - A `(( note ))` is read from the last action only.
- Check:
  - Tests for a turn with two actions: two events, then the narration.
  - Memory witnessed by each NPC present includes both.
  - Recall and recap label each action with its actor.
  - `input` on a one-player campaign stores exactly today's event.
- Needs: S-1
- Ticket: #23
- Done 2026-12-22: `unittest campaign.tests.test_players` → 20 passed (two actions stored then the narration, the next history naming each actor, memory, recall and recap, refusals, a draft approved, Another take, a one-player `input` turn's event unchanged); whole suite 1,541 passed in 6 parts.

### [x] S-3: The narrator is told about every player character
- Files: `campaign/narrator.py` (rules, closing note, player layers, `_ties`, `names_of`, history),
  `campaign/player.py`, `campaign/service.py` (opening macros)
- Interfaces:
  - `compile_turn` reads `scene.players` (all of them) and `scene.actors` (who acted this turn).
  - `CampaignScene.player` stays the first.
- Values:
  - The closing note with several players: "[Continue the story from the actions above: Ana's and Bo's. Write
    what happens and what the others say and do, tagging each speaker. Leave the words, choices and feelings
    of Ana, Bo and Cy to their players.]"
  - "{name} waits." for a player who didn't act.
  - The layer heading is "{NAME} (PLAYED BY A HUMAN)".
- Check:
  - The golden test (D-17): every fixture with one player compiles to the same bytes as `master` (fixtures
    saved from `master` into `campaign/tests/fixtures/prompts/`).
  - A three-player fixture names all three in the rules, has three layers within the player budget, and
    keeps each one's secrets narrator-only.
- Needs: S-2
- Ticket: #24
- Done 2026-12-22: `test_prompt_golden` → 16 one-player prompts (8 scenes, narrator and core AI) byte for byte as saved from `master` (`campaign/tests/fixtures/prompts/one_player.json`, made by `campaign/tests/prompt_cases.py`); `test_players` → 24 passed, with the three-player rules, closing note, layers in the player budget and secrets; whole suite 1,546 passed in 6 parts.

### [x] S-4: The guard and the parser keep every player character the players'
- Files: `campaign/narrator.py` (`parse_segments`, `_carry_speakers`, `without_held`, `_held_speech` and the
  other `state.player()` exclusions), `campaign/guard.py`, `campaign/service.py` (`_gm_segments`, the GM draft
  guard), `campaign/cast.py` (`add_ephemeral`'s name refusal, `kin_matches`)
- Interfaces:
  - `guard_segments(model, segments, personas: List[PlayerCharacter], …, actions: Dict[str, str])`.
  - The one-persona form stays as a wrapper.
  - `segment_player(seg, state) -> str` (D-5).
- Values: a sentence opening with a pronoun two player characters share is a candidate for both (D-7).
- Check:
  - Tests: a narration that writes Bo's words while Ana acts loses those words.
  - With `control.dialogue` on for Bo, Bo's narrated speech stays.
  - "She nods." after Ana and Bo (both "she") is judged.
  - A tag "[Bo]" in a three-player campaign carries Bo's member id.
  - The existing guard and parsing tests pass unchanged.
- Needs: S-3
- Ticket: #25
- Done 2026-12-22: `test_players` → 29 passed (a `[Bo]` tag carries Bo's id, Bo's words go while Ana acts, Bo's control keeps her lines, a shared "she" judged for both, one player's action excuses only their own sentences); `test_prompt_golden` unchanged; whole suite 1,551 passed in 6 parts.

### [x] S-5: The story's state and memory follow each player character
- Files: `campaign/state.py` (`apply`, `found_out`, `told`, the prompts' player lines), `campaign/cast.py`
  (`met_player`, relation edit), `campaign/memory.py`, `campaign/jobs.py`, `campaign/service.py`
  (`met_player` calls, participants)
- Interfaces:
  - `met_player(state, member_id, player_member_id, …)`.
  - The cast action `relation` takes `toward: player_id`, with the first player by default.
  - The memory job loads every player in `player_ids`.
- Values: a note an NPC keeps about a player names that player.
- Check:
  - Tests: an NPC meets Ana but not Bo.
  - A relation edge toward Bo.
  - A memory rebuild with two players.
  - A memory job with a removed player still runs.
- Needs: S-2
- Ticket: #26
- Done 2026-12-22: `test_players` → 29 passed, each once (the counts given for S-2 to S-4 included tests run twice through subclassing; fixed with `PlayersBase`): an NPC meets Ana and Cy but not Bo who is away, a relation toward Bo, a departed player stays away at a scene change, a fold and a memory rebuild with two players name each one, a memory job with a removed and deleted player still folds; whole suite 1,551 passed in 6 parts.

### [x] S-6: Branch, export and cast import with several players
- Files: `campaign/service.py` (`branch`), `campaign/models.py` (`BranchRequest`), `campaign/export.py`,
  `campaign/castimport.py`
- Interfaces:
  - `BranchRequest.players: Dict[str, str]` (old to new). `player_id` stays, for the first.
  - The export's `persona` stays as the first, with `personas: [{id, name}]` beside it.
  - Cast import remaps every player member.
- Check:
  - Tests: branch a three-player campaign, replacing one player.
  - Export lists three personas.
  - A one-player export is byte-identical to today's.
- Needs: S-1
- Ticket: #27
- Done 2026-12-22: `test_players` → 32 passed: a three-player branch with Bo replaced by a copy (who acts as Bo's member, leaves and comes back as it), the export's three personas and their import as three player characters, and a one-player export's campaign section with exactly today's keys; whole suite passed in 8 parts (1,019 tests, and 550 in the npc_maker reruns).

### Part B: knowledge per character (#7)

### [x] S-7: Knowledge belongs to characters
- Files: `campaign/models.py` (`CharacterKnowledge`), `campaign/knowledge.py`, `campaign/state.py`
  (discoveries, D-9), `campaign/service.py` (load: old flags; a cast action to tell a player character a fact),
  `campaign/narrator.py` (the notes' annotations)
- Interfaces:
  - `CharacterKnowledge.revealed_to: List[str]`, replacing `revealed_to_player`. The old flag is read on load.
  - `knowledge.knows(entry, state, viewer: CastMember, templates)` replaces `player_knows`, which stays as a
    wrapper for the first player.
  - `knowledge.view_for(state, viewer)`.
  - The cast action `tell {fact_id, player_id}` (the GM's).
- Values:
  - The annotation with several players: "Ana knows it. Bo and Cy do not." With one player, exactly today's
    words.
- Check:
  - Tests: a secret found out while only Ana is present is Ana's, not Bo's.
  - Telling Bo makes it his.
  - An old state with `discovered_secret_ids` and `revealed_to_player` gives them to its one player.
  - The annotation golden lines for one player are unchanged.
- Needs: S-5
- Ticket: #28
- Done 2026-12-22: `test_players` → 35 passed: a secret found out while Wren and Ana are there is theirs and not Bo's, with the narrator's note "Wren and Ana know it. Bo does not."; the GM tells Bo; an old state with `discovered_secret_ids` and `revealed_to_player` reads as before and upgrades to rows for its one player; `test_prompt_golden` (the one-player notes' lines among them) unchanged; whole suite passed in 8 parts. `test_state_memory`'s discovery row now has `revealed_to: []` in place of the flag (D-39).

### [x] S-8: Every player route answers for one character
- Files: `campaign/player_view.py`, `campaign/service.py` (`player_view`, `player_done`, assist, write,
  recap), `campaign/api.py`, `campaign/access.py`, `campaign/tests/test_secrecy.py`, `openapi/v1.json`
- Interfaces:
  - `player_id` on `campaign_player_view` (query), and on `play_turn`, `assist_player`, `write_for_me` and
    `recap_campaign` (body) (D-12).
  - Each `PLAYER` entry in `access.py` names `player_id` among its `args`.
  - `player_view.view(…, viewer)`:
    - `cast` shows the other player characters present;
    - `me` is the viewer;
    - `knows` and `events` are the viewer's (D-11).
- Values:
  - Missing `player_id` with several players: 400 "say which player's view".
  - An id not in the campaign: 404.
- Check:
  - `test_secrecy.py` gains a two-player walk. A marker known only to Ana (her secret, a fact she found out,
    an event she alone witnessed, her own `control`) never appears in any answer for Bo, on every `PLAYER`
    route. Ana's appear in hers.
  - The one-player walk passes unchanged.
- Needs: S-7
- Ticket: #29
- Done 2026-12-22: `test_secrecy` → 9 passed: the one-player walk unchanged; a two-player walk (`TwoPlayers`) where a fact only Ana was told, a turn only she saw and her secret never reach Bo on any player route, Ana's view has her two, her own `control` refuses her Write for me while Bo's works, and a missing or unknown `player_id` is 400 or 404; whole suite passed in 8 parts.

### Part C: enforcement (jp-parent shared auth S-5, S-6)

### [x] S-9: narrative_engine requires a caller
- Files: `campaign/auth_context.py` (verify, through bifrost's `JwksCache`), `campaign/api.py` (`tenant` takes
  the caller), `campaign/access.py` (a rule per route: `catalog-read`, `catalog-change`, `create`, `gm`,
  `player`, `public`), `main.py`, `requirements.txt` (bifrost with `[server]`'s verifier only), a new
  `campaign/tests/test_auth.py`
- Interfaces:
  - `Caller {account_id, project_id, project_role}` from a verified token.
  - `NE_REQUIRE_CALLER` (default `0`) and `NE_AUTH_JWKS_URL`.
  - With `0`, nothing changes.
  - With `1`, a route without a valid caller answers 401 problem+json.
- Values: the project roles and their routes are jp-parent's table (`docs/spec-shared-auth.md`, "Routes").
- Check:
  - `test_auth.py` with locally minted keys walks every served route, as the route walk does.
  - A no-role, a wrong-project and an expired token are tried on each; each is refused or allowed as the
    table says.
  - The whole suite passes with `NE_REQUIRE_CALLER=0`, and again with `1` and minted tokens.
- Needs: S-8
- Ticket: #30
- Done 2026-12-22: `test_auth` → 7 passed: all 92 served routes tried with no token, a Basic header, an opaque token, an expired one, one signed with an unpublished key, one for another project, one with no project, one with no role (401 or 404 as the contract says) and with each project role (let through or 404 as `access.ROLES_FOR` says); keys that can't be fetched are 503. The whole suite passed with `NE_REQUIRE_CALLER=0`, and again with `1` and minted tokens (5 tests about npc_maker refusing a missing or tester token skipped in that run, D-48). The image build with bifrost is checked at S-11.

### [x] S-10: Campaign members decide who is GM and who plays whom
- Files: `campaign/db/migrations/versions/0005_campaign_members.py`, `campaign/db/__init__.py`, `campaign/pg.py`,
  `campaign/files.py`, `campaign/service.py`, `campaign/api.py`
- Interfaces:
  - The table `campaign_members (project_id, campaign_id, account_id, role 'gm'|'player', player_id)`, with
    primary key `(project_id, campaign_id, account_id)`.
  - The file store keeps the same rows in `members.json`.
  - The creator becomes GM.
  - `GET` and `PUT …/campaigns/{id}/members/{account_id}`, and `DELETE` (GM only).
  - A player caller's `player_id` is their membership's (D-12).
- Values:
  - A player naming another `player_id`: 403 "that isn't your character".
  - A removed member's next request: 403, even with a token that is still valid.
- Check:
  - jp-parent's role table, cell by cell, in `test_auth.py`.
  - Removal takes effect at once.
  - The Alembic upgrade and downgrade run on a scratch database.
  - Existing campaigns get their creator, the project owner, as GM when the migration runs.
- Needs: S-9
- Ticket: #31
- Done 2026-12-22: `test_auth` → 20 passed; its `Members` class checks jp-parent's table cell by cell for a real campaign (GM, two players, owner, editor and viewer who aren't members, a removed player, a GM-less campaign). The removed player's still-valid token is refused at once (403). The store contract passed on files and on Postgres (`NE_PG_LIVE=1 test_pg` → 34 OK, with 0004 → 0005 and back down on a scratch database). `test_on_pg` passed (218), and the whole suite passed with the check off and on. Existing campaigns are the project owners' at runtime, not through rows the migration writes (D-49). The code is in `campaign/members.py`, not `service.py`.
- Changes data when deployed: the migration runs on the running Postgres at S-11, not before.

### [ ] S-11: Turn it on here (changes running services and data: ask first)
- What:
  1. Tag the running image as a rollback, and back up the `narrative_engine` schema.
  2. Rebuild with the migration.
  3. Set `NE_REQUIRE_CALLER=1` only once Whimsy and Mythwarden both send tokens (Q-1).
  4. Check Whimsy's two campaigns and Mythwarden's health.
- Undo: `NE_REQUIRE_CALLER=0` and rebuild. For the migration, downgrade and restore the backup.
- Check:
  - Sign in as a GM and as two players through jp-auth.
  - Each player's view shows only their character's.
  - Remove one and they are refused at once.
  - One real turn with two actions uses the GPU, so it needs the owner's OK.
- Needs: S-10, Q-1
- Ticket: #32
- Partly done 2026-12-22, with the owner's yes, check still off:
  - `stack db backup jotunheim` → `postgres/backups/jotunheim-20261222-095412.dump` (every narrative_engine table
    listed in it);
  - rollback image `localhost/narrative_engine:rollback-pre-members`;
  - `./run-podman.sh --rebuild` from `feature/several-players`, with bifrost from `../bifrost`: healthy, schema at
    0005, `campaign_members` empty, row counts unchanged (9 campaigns, 302 events, 146 records, 4 chats);
  - all 9 campaigns answer 200, Whimsy's two among them; Whimsy and Mythwarden are healthy, and Mythwarden sees
    narrative_engine.
  Turning the check on (part 3) and the sign-in checks wait for Q-1. The tick waits too.

### [ ] S-12: Records
- `README.md`, `openapi/v1.json`.
- jp-parent `docs/spec-shared-auth.md`: tick S-5 and S-6, and lift the "a second player is refused" note.
- Mythwarden `REQUIREMENTS.md` X-2 and X-3.
- Close #6 and #7.
- Needs: S-11
- Ticket: #33

## Likely failures
1. A change for several players alters the one-player prompt or answers, and Whimsy's narration shifts
   unnoticed → the golden prompt test (D-17, S-3), and S-2's and S-6's byte-identical checks for one player.
2. Old campaigns in the running Postgres (no `player_ids`, `revealed_to_player`, events without `actor`) →
   S-1, S-2 and S-7 each load an old document saved from `master` in their tests. S-11 backs up first.
3. Two player characters with the same pronoun: the guard misses "she" for one of them, or cuts an NPC's
   line → S-4's test for shared pronouns. Judged lines are kept when unsure, as today.
4. A memory job or late extraction runs with no caller once auth is on, and is refused → background work
   runs `detached` and reads the store directly, not through a route. S-9's suite run with
   `NE_REQUIRE_CALLER=1` includes the memory job tests.
5. jp-auth is slow or down when auth is on → the JWKS is cached (bifrost `JwksCache`). With no keys at all,
   routes answer 503 rather than letting callers through. That's tested in S-9.

## Not doing
- Inventory per character (D-10).
- Several scenes at once (#9), the live feed (#8) and the generation queue (#11): Mythwarden S3 and S4 use
  those separately.
- Pack and seed formats with several personas: a pack still has at most one persona.
- Whispers in scene (Mythwarden R-56, X-15).
- Mythwarden's own side: sending tokens, the table UI and rounds (its S3 plan).

## Decided while building
- **D-18: a one-player campaign's answers gain `player_ids: [player_id]`.** It is a field of `Campaign`, so every
  answer that carries the campaign has it. It's additive: Whimsy reads campaigns as plain JSON, and none of its
  models refuses an unknown key. The `campaign_created` payload gains `player_ids` only with several players. Cost
  if wrong: one key Whimsy ignores. (Claude)
- **D-19: joining and leaving are `cast_changed` events (`action` `join` or `leave`), not new event types.** Every
  reader of the log already knows `cast_changed`, so memory, export and the player view need nothing new. (Claude)
- **D-20: the stores' own `campaign_created` (`files.py:321`, `pg.py:176`) is left alone.** It's written only when a
  caller gives no events, and `service.start` always gives its own. (Claude)
- **D-21: until S-3, a turn with actions reads them as one text, "Ana: I open the door.\nBo: I keep watch."**
  (`service.action_lines`). It's the action the prompt, scene limits, the addressed voice and the extraction already
  read, so they work with several players before each learns more in S-3 to S-5. A one-player campaign sending
  one action reads its text alone. (Claude)
- **D-22: actions work with drafts, Another take and `to`.** Mythwarden's Approve mode plays every turn as a draft,
  so a table needs them there. The draft keeps the actions in `Generated.actions`, and Another take with no new
  action replays them. (Claude)
- **D-23: a (( note )) is read from the last action only; one in another action stays its text.** (Claude)
- **D-24: `preview_turn` doesn't take `actions` yet.** It's the GM's debug view; S-3 adds them there with the
  prompt changes. (Claude)
- **D-25: with several players, the rules are their own text (`narrator.SEVERAL_RULES`), not `CAMPAIGN_RULES` with
  names put in.** "Never write what Ana, Bo and Cy says" reads wrong, and the one-player text must not move
  (D-17). A core AI's rules are `CORE_RULES` with "Humans play …" and "Ana, Bo or Cy". Cost: two texts to keep in
  step when the rules change. (Claude)
- **D-26: until S-5, an NPC's notes show as "Remembers:" with several players.** They are about "the player" today,
  and S-5 makes them say which. (Claude)
- **D-27: a core AI's player layers carry no secrets, as with one player** (`_player_layers(secrets=False)`). (Claude)
- **D-28: a player character's tagged paragraph stays only when their `control` allows both actions and words,
  as with one player.** The step's check said `control.dialogue`; the guard's rule has always needed both, and
  one rule for one and several players is simpler to explain. (Claude)
- **D-29: "[Mum]" matches a relative of any player character** (`cast.kin_matches`); two players' mothers make
  it ambiguous, and nobody new is made. (Claude)
- **D-30: who has met whom (`cast.met_player`) still follows the first player until S-5**, which owns the state
  per player character. (Claude)
- **D-31: the memory works from the cast, not the catalog.** Transcript labels, the summary's and notes' "who"
  ("Wren, Bo and Cy") come from the active player members, so the job needs no other player records and a
  deleted one can't stop it. (Claude)
- **D-32: the relation the memory job works out is still toward the first player only.** The GM sets the others
  with `relation` and `toward`. Cost: a second player's standing isn't suggested by the engine; a later change
  can loop `relations_due` over each player. (Claude)
- **D-33: a scene change brings every active player character along and leaves one who left away.** The party
  moves together until Mythwarden S4 splits it. (Claude)
- **D-34: a branch's copy plays the original's member; `Campaign.played_by` (member id -> player id) records it.**
  The first player already worked this way (`state.player()`). Renaming the member would mean rewriting the
  branch's copied events. Inside the engine a player character's id is its member's (`Parts.pcs()`); the API
  takes player ids and maps them (`service.member_of`). Cost: two ids for one character in a branch. (Claude)
- **D-35: a cast import makes a player character for every player member after the first**, named as in the
  file, and only the active ones play. (Claude)
- **D-36: `WorldState.knowledge_version` says which reading a state needs.** 0 (every state before #7):
  `discovered_secret_ids` and `revealed_to_player` belong to the first player, read so wherever the state is
  read. `knowledge.upgrade` (in `service.load`) writes them as rows and sets 1, saved with the next commit; a
  turn always composes on a loaded state, so a discovery never lands on a 0. Cost: one more field. (Claude)
- **D-37: the GM tells a player character a fact as the cast action `tell` on that character's member**
  (`POST …/cast/{member_id}` with `fact_id`), rather than `{fact_id, player_id}`: the cast route already names
  the member. (Claude)
- **D-38: with several players, the extraction's new facts are those not every player character here knows**,
  and any of them who knows a fact can tell an NPC. (Claude)
- **D-39: a discovery's row carries no reveal flag**: it is the finder's own row, which they always see. The
  test that read the old flag now reads `revealed_to: []`. (Claude)
- **D-40: `recap_campaign` takes `player_id` as a query value**, since it is a GET. (Claude)
- **D-41: with several players, a turn's `input` with `player_id` is that player's action**, and with
  `view: "player"` an action for another character is refused (400 now; S-10 makes it 403). (Claude)
- **D-42: what a player saw (`player_view.seen_events`)**: from their last join, the turns they were present or
  spoke in (`memory.witnessed`, `named=False`) and their own actions; other story events from their join on. A
  player who joined late doesn't see the opening. Cost: a GM who wants a late joiner to read the opening tells
  them. (Claude)
- **D-43: `access.PLAYER`'s `args` name `player_id: access.VIEWER`**, filled by the secrecy walk with its viewer and
  left out for one player. (Claude)
- **D-44 (replaced by S-10: the rules now go by members): until S-10, the `gm` and `player` rules let through the project roles that may make campaigns**
  (owner, editor, tester). jp-parent's table gives campaign views only to the campaign's GM and players, which
  S-10 adds; S-11 turns the check on only after S-10, so this rule is never live. (Claude)
- **D-45: Whimsy's chats (`chat_*`, pairings, chat settings) have a rule of their own, `chat`: owner, editor or
  tester.** jp-parent's table has no row for them; a chat is the project's own user's. (Claude)
- **D-46: the check is a router dependency reading the route's operation id**; a route with no rule is refused
  (404), never let through. Problem types are the contract's names under narrative_engine's prefix. (Claude)
- **D-47: only `/api/v1/projects/…` is checked.** The older routes in `main.py` and `/api/sessions` stay open;
  stopping them is jp-parent S-5's "headless" part, not this plan's. Cost: until then, a client on the LAN can
  still reach those routes, which don't touch campaigns. (Claude)
- **D-48: with the check on, five tests about npc_maker refusing a missing or tester token are skipped**:
  narrative_engine refuses first, which `test_auth` covers. (Claude)
- **D-49: a campaign with no GM is its project owners' to run; migration 0005 only makes the table.** Campaigns
  don't record who made them, and the migration can't read jp-auth's accounts, so it can't write "the creator,
  the project owner" as S-10's check put it. The check `members.whose` gives the same result when the request
  arrives: an `owner` token opens a GM-less campaign as GM, until a GM is named. This covers every campaign made
  before members, or while the check was off. Cost: the project's owners, not one person, hold such campaigns
  until one of them names a GM. (Claude)
- **D-50: `list_campaigns` has its own rule, `campaigns`: any caller in the project, project role or none, and
  it lists only the campaigns the caller is in.** A player has no project role (jp-parent D-2) and still needs
  to find their campaigns; nobody else's names are shown (D-3). (Claude)
- **D-51: a branch, and a campaign from a cast import, has its maker as its only member (GM).** The players
  aren't copied: a branch may swap who plays whom (S-6). The GM adds them again. (Claude)
- **D-52: removing a member keeps their row with `removed_at`**, so their next request gets 403 "you're no longer
  in this campaign" (S-10's value) instead of 404. A player character that leaves takes their player with it.
  The last GM can't be removed or made a player ("a campaign keeps a GM"). (Claude)
- **D-53: a player's routes enforce `access.PLAYER`'s args**: `view: "player"` and no `secrets`, or 403 "a player
  plays in the player's view"; a `player_id` or an action for another character is 403 "that isn't your
  character"; with none named, their own is used. (Claude)
- **D-54: members don't travel.** Exports, project files and imports carry no members, because accounts belong
  to one install. (Claude)
