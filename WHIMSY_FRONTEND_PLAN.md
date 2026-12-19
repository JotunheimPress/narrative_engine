# What Whimsy needs from narrative_engine

Status: approved 2026-12-10

Whimsy is becoming a frontend over narrative_engine (JotunheimPress/whimsy `WHIMSY_SERVICES_PLAN.md`, its S-1,
issue JotunheimPress/whimsy#11). Its services map (`docs/SERVICES_MAP.md` there) found what narrative_engine
doesn't serve yet that Whimsy's page shows today. This plan adds those: a health route, a context window
per project, Write for me streamed in campaigns, a persona "in use", fuller chat list rows, and a player
delete that leaves nothing behind. MythWarden's behaviour doesn't change.

## Today

- **Context window:** one for the whole app, `main._context_tokens()` (`main.py:267`): the Rhapsode
  setting (`kobold_settings.max_context_length`, 0 = Auto) capped by the backend's
  (`KoboldClient.context_limit`, `services/kobold.py:91`). Campaign and chat routes get it through
  `CampaignDeps.context_tokens()` (`campaign/api.py:62`), which takes no project.
- **Health:** none under `/api/v1`. Rhapsode's `GET /api/kobold/status` (`main.py:404`,
  `KoboldClient.check_status`) says whether KoboldCPP answers and its model; the container's
  `HEALTHCHECK` probes it. MythWarden probes `GET /api/v1/projects/mythwarden-health/campaigns`.
- **Write for me in a campaign:** `POST …/campaigns/{id}/assist` `kind: write` (`campaign/api.py:314`,
  `service.assist`, `campaign/service.py:1274`) answers one JSON `{kind, text}`, retrying once when the
  model echoes its rules. Chats stream theirs (`POST …/chats/{id}/draft`, `chat/api.py:174`: `text`
  `{delta}` events, then a final `{text}`).
- **Deleting a player character:** `DELETE …/players/{id}` is a plain delete (`campaign/api.py:228`, no
  service function). Its chats and pairings stay, pointing at nothing; a campaign of theirs then fails
  to load ("this campaign's player character was deleted", `campaign/service.py:74`). Deleting a template
  drops its chats and pairings (`service.delete_template`, `ChatStore.drop_template`).
- **Which player a new chat uses:** the one named, else the project's only one, else 409 `no-player`
  (`chat/service.py:194`). Whimsy marks one persona "Use" and new chats take it.
- **Chat list:** `GET …/chats` rows are `service.summary` (`chat/service.py:54`): id, title, template,
  player, scenario, `updated_at`, a message count. The stores load whole chats for it.
- **Chat settings:** `ChatSettings` (`chat/models.py:184`), one record per project, `GET`/`PATCH
  …/chat-settings`; it travels in the project file (D-30 of WHIMSY_CHAT_PLAN.md).
- **The export route's description** (`GET …/export`) still says "campaigns with their history", which
  D-30 reversed.

Must not change: MythWarden's calls (the JSON `assist`, campaign turns, the catalog routes' shapes);
Rhapsode's own routes.

## Decisions

- **D-1: One plan for all six, each its own step.** They are small and independent; Whimsy's S-2 to S-10
  wait on them. (Claude)
- **D-2: The context window per project lives in chat settings** as `context_limit` (0 = the app's;
  else 4096–131072), and campaigns read it too. A project setting record of its own would be a second
  settings route for one field. Effective window = the app's window, and the project's if it is lower:
  it can only lower, never raise past the backend. Applied where routes call `deps.context_tokens()`,
  through one helper `context_for(tenant)`, so memory jobs a route starts get it too. Cost if wrong: the
  field is in an oddly named record; moving it later is a migration of one key. (Claude)
- **D-3: `GET /api/v1/health` is app-wide, not per project,** and answers without a project: `{ok, store:
  {up}, model: {online, model, context}}`. 200 while the store is up (the model being down still lets
  reads work, so `ok` is false but the status is 200); 503 when the store is down. The store check is
  `select 1` on the campaign database, timed out at 2 s; the model part is `check_status` plus
  `context_limit`. Cached 5 s, like MythWarden's probe, so a page and a healthcheck polling together cost
  one call. (Claude)
- **D-4: Streamed Write for me is a new route, `POST …/campaigns/{id}/write`,** not a change to `assist`,
  whose JSON answer MythWarden uses. Same refusals as `assist` `write`, answered as problems before the
  stream starts. Events: `text` `{delta}`, then `done` `{text}` (the tidied text, which the client puts in
  place of what it streamed); an echo of the rules gives `retry` (client clears the box) and one second
  try, then `error`. Not `…/draft`: campaign "drafts" are the GM's. (Claude)
- **D-5: Deleting a player character takes their chats and pairings, and refuses while a campaign uses
  them,** listing the campaigns, as a world with scenarios is refused. A campaign can't be played without
  its player, so deleting the player would leave it broken; the player deletes the campaigns first. It
  also clears `default_player_id` (D-6) and any scenario's suggested player
  (`Scenario.player_id`) that names them. Cost if wrong: one more step for the player before a delete. (Claude)
- **D-6: The persona "in use" is `default_player_id` in chat settings,** used by `POST …/chats` when no
  player is named, before the "only one" rule. It must name a player of the project (else 400); a deleted
  player clears it (D-5). It travels in the project file with the rest of chat settings. (Claude)
- **D-7: Chat list rows gain `last` (the newest message's role and its first 200 characters) and the list
  takes `?template_id=`.** Rows are already built from whole chats, so no new store method; the filter is
  applied before paging. (Claude)

## Open questions

None.

## Steps

### [x] S-1: A health route
- Files: `campaign/api.py` (`CampaignDeps.health`, the route), `main.py` (wiring), `campaign/tests/test_api.py`,
  `openapi/v1.json`.
- Interfaces: `GET /api/v1/health` → `{ok: bool, store: {up: bool}, model: {online: bool, model: str,
  context: int|null}}`; `CampaignDeps.health: Callable[[], Awaitable[dict]]`, default "unknown".
- Values: D-3.
- Check: tests with fakes: store up and model up → 200 `ok` true; model down → 200 `ok` false; store
  down → 503; a second call within 5 s makes no new probe. Spec regenerated; path count +1.
- Needs: nothing.
- Ticket: #101
- Done 2026-12-10: test_api.Health 5, test_health 5 (main._health, a hung store or model is down), Stores.up on a scratch Postgres; 10 mutants caught; campaign 549, chat 377, rhapsode 193 OK; spec 59 paths.

### [x] S-2: A context window per project
- Files: `chat/models.py` (`ChatSettings.context_limit`, its patch), `campaign/api.py` and `chat/api.py`
  (`context_for`), tests in `chat/tests/` and `campaign/tests/`, `openapi/v1.json`.
- Interfaces: `ChatSettings.context_limit: int = 0`, `0` or `4096 ≤ n ≤ 131072` (else 422);
  `async def context_for(deps, tenant) -> int`.
- Values: D-2.
- Check: a project at 4096 with the app at 8192 gets 4096 in a chat turn, a campaign turn, preview,
  narrate and a memory rebuild (fake model records it); 0 and 16384 both give 8192; 3000 is a 422. The
  project file carries it (existing round-trip test extended).
- Needs: nothing.
- Ticket: #102
- Done 2026-12-10: chat test_api.ContextWindow 4 (preview, debug, campaign turn, rebuild, chat turn, narrate, sweep all get 4096; 0 and 16384 give 8192; another project keeps 8192), project file carries it and refuses 3000; 10 mutants caught; campaign 549, chat 381, rhapsode 193; NE_PG_LIVE=1 campaign 695, chat 685.

### [x] S-3: Write for me streamed in campaigns
- Files: `campaign/service.py` (`write_stream`), `campaign/api.py`, `campaign/tests/test_assist.py`, `openapi/v1.json`.
- Interfaces: `POST …/campaigns/{campaign_id}/write` body `{input}` → SSE per D-4.
- Values: max 200 tokens and the tidy rules of `assist` `write`; one retry.
- Check: a fake model streaming pieces gives `text` events then `done` with the tidied text; an echo
  then a good answer gives `retry` then `done`; two echoes give `error`; control off and a turn in
  progress are 409s before any event. The JSON `assist` tests pass unchanged.
- Needs: nothing.
- Ticket: #103
- Done 2026-12-10: test_assist 3 new (pieces then the tidied text; echo → retry → done, two echoes → error, a blank try counts; control off, a turn being written and 404 refused before the stream, no model call); JSON assist tests unchanged; 10 mutants caught; campaign 552, chat 381, rhapsode 193; spec 60 paths.

### [x] S-4: Deleting a player character leaves nothing behind
- Files: `chat/ports.py`, `chat/files.py`, `chat/pg.py` (`drop_player`), `campaign/service.py`
  (`delete_player`), `campaign/api.py`, `chat/tests/store_contract.py`, `campaign/tests/test_api.py`.
- Interfaces: `ChatStore.drop_player(player_id) -> int` (chats, pairings and their recall rows, as
  `drop_template`); `DELETE …/players/{id}` → 409 `in-use` with the campaigns' names while one uses them.
- Values: D-5.
- Check: store contract on files and Postgres (`NE_PG_LIVE=1`): chats, pairings and recall rows of that
  player go, others stay; API: a used player is refused and kept, an unused one deletes its chats and
  clears `default_player_id` and a scenario's `player_id`.
- Needs: S-5 (for clearing `default_player_id`).
- Ticket: #104
- Done 2026-12-10: store contract `drop_player` on files and Postgres (chats, pairings, recall; a player whose id ends the same is untouched); chat test_api.DeletePlayer 2 (chats, pairings, default and a scenario's player cleared, others kept; a player in a campaign refused and kept until the campaign goes); 12 mutants caught; campaign 552, chat 389, rhapsode 193; NE_PG_LIVE=1 campaign 701, chat 699.

### [x] S-5: The persona in use
- Files: `chat/models.py` (`ChatSettings.default_player_id`), `chat/service.py` (`_player`,
  `set_settings` check), tests, `openapi/v1.json`.
- Interfaces: `ChatSettings.default_player_id: str = ""`; `PATCH …/chat-settings` checks it names a
  player (400 otherwise; `""` clears).
- Values: D-6. Order in `_player`: named → `default_player_id` → the only one → 409 `no-player`.
- Check: with two players and the default set, a chat with no player named uses it; cleared, it's a 409;
  an unknown id is a 400; the project file carries it, and an import whose default names no player there
  drops it.
- Needs: nothing.
- Ticket: #105
- Done 2026-12-10: chat test_api.PlayerInUse 3 (used when none named, named wins, cleared → 409, unknown → 400, a player gone falls back), project file carries it and drops one naming no player there; 6 mutants caught; campaign 552, chat 385, rhapsode 193; NE_PG_LIVE=1 campaign 701, chat 693.

### [x] S-6: Chat list rows for Whimsy's list and rail
- Files: `chat/service.py` (`summary`), `chat/api.py` (`template_id`), `chat/tests/`, `openapi/v1.json`.
- Interfaces: each row gains `last: {role, text} | null`; `GET …/chats?template_id=`.
- Values: D-7; `system` notes are skipped when picking the last message.
- Check: rows show the last message, cut to 200 characters; a chat holding only its greeting shows it;
  the filter returns only that template's chats and pages over them.
- Needs: nothing.
- Ticket: #106
- Done 2026-12-10: chat test_api.ChatList 2 (newest non-note message cut to 200, null with none; `template_id` filters and pages); 6 mutants caught; campaign 552, chat 391, rhapsode 193; NE_PG_LIVE=1 chat 703.

### [x] S-7: The export route says what it exports
- Files: `campaign/api.py` (the docstring), `openapi/v1.json`.
- Values: "The project as one file for a clean start elsewhere: templates, player characters, worlds,
  scenarios, chat settings and each pairing's default relationship. No campaigns, chats or memories
  (D-30 of WHIMSY_CHAT_PLAN.md; history moves by backup and restore, #99)."
- Check: the spec drift test passes after regenerating.
- Needs: nothing.
- Ticket: #107
- Done 2026-12-10: export says a clean start and v2, import says pairings keep their own and v1 campaigns are left out; spec regenerated, no "with their history" left; campaign 552 OK.

### [x] S-8: Live (running service: ask)
- What: rebuild and restart the `narrative_engine` container from the merged branch; MythWarden's checks.
- Check: `curl :7866/api/v1/health` answers with the store up and KoboldCPP's model; MythWarden's
  `checks/play.mjs all` passes. To undo: run the image tagged before the rebuild.
- Needs: S-1 to S-7 merged. **Ask before the rebuild.**
- Ticket: #108
- Done 2026-12-10: image rebuilt from master dfd5423 and the container restarted with `run-podman.sh`; `curl :7866/api/v1/health` → 200, store up, `koboldcpp/cydonia-24b-v4.3-absolute-heresy-q4_k_m`, context 32768; MythWarden `checks/play.mjs all` → PASS, 86 ok; no errors in the logs. Rollback image: `narrative_engine:pre-frontend-f2a7450`.

## Likely failures

1. **The health route becomes a probe that hammers the database** (ai-stack and Whimsy polling every few
   seconds) → the 5 s cache → S-1's "second call within 5 s" check.
2. **A memory job started by a route budgets with the app's window, not the project's** → `context_for`
   is used for jobs too → S-2's memory rebuild check.
3. **The stream's `done` text differs from what was streamed** (tidying) and the client keeps the
   streamed one → `done` carries the text to keep, documented in the route → S-3's tidied check.
4. **A project file from before S-5 holds a `default_player_id` of a player not imported** → the import
   drops it → S-5's last check.
5. **Postgres and file stores disagree on `drop_player`** → the store contract runs on both → S-4.

## Not doing

- The container's `HEALTHCHECK` stays on `/api/kobold/status`; moving it to `/api/v1/health` is a
  container change for later.
- Typed chat presets (the scenario's `extra.preset` stays as parity D-28 made it); adventure export from
  a campaign; continue-mode packs; per-item copy between projects; token checks (jp-parent#14). Whimsy's
  plan settles these on its side or drops them.
- Chat scene buttons as a list from the engine: Whimsy builds them, as today.

## Decided while building

- **D-8: Write for me's refusals are 400 `refused`, not 409** (S-3's check said 409s). Every refusal of this
  kind in the API is 400 `refused`, including the JSON `assist` one for the same cases, so a client handles
  both routes the same way. Cost if wrong: none for Whimsy, which reads the problem's `detail`.
- **D-9: A player character in a campaign is refused with 400 `refused`, not 409 `in-use`** (S-4's
  interface said 409). D-5 asks for the world's refusal, and that is 400 `refused` with the names in
  `detail`; a new problem type for one route wasn't worth it. Cost if wrong: as D-8.

