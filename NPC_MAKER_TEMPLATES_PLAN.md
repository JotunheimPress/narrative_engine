# Characters from npc_maker (narrative_engine#30)

Status: approved 2026-12-14; built and checked live 2026-12-14

A project's characters (templates) come from npc_maker instead of narrative_engine's own store, so that
npc_maker is the one place characters and their portraits are made, for Whimsy and Mythwarden both (owner goal,
2026-12-14). Campaigns, chats, adventure packs and everything else that reads or writes a template keep working,
on npc_maker's NPCs. Each project is switched over on its own, when its frontend is ready, so nothing changes for
a project until then.

Pairs with a Whimsy plan, written after this one, that moves its Studio, Create with AI, card import/export and
portraits onto npc_maker. Mythwarden (paused) is already designed as an npc_maker client (its REQUIREMENTS D-2, R-15).

## Today

- `campaign/ports.py:63-81`: `Catalog.templates` is a `Collection[Template]` (`get`, `list`, `save`, `delete`).
  The docstring already says it "becomes npc_maker's template API". `campaign/pg.py:94-101` implements it as rows
  of kind `template` in the generic `records` table, per project; `campaign/files.py` on JSON files for tests.
- `Template` (`campaign/models.py:177-204`) has card fields plus narrative_engine's own (`agency`, `relationships`,
  `people`, `groups`, `secret_ids`, `seed_id`, `lore`, `extra`). `image` is a base64 PNG inline.
- Who writes templates:
  - the generic CRUD routes, `catalog_routes("/templates", …)` in `campaign/api.py:260`;
  - `/imports/template` (`api.py:632`, a card file);
  - a cast member made into a card (`service.py:189`, `create_template`);
  - cast import from a document (`castimport.py:192`);
  - seed packs (`seedpack.py`);
  - adventure pack import (`adventure.py:556`, with the `extra["adventure_pack"]` tag);
  - deleting an import (`packs.py`: `service.delete_template` and untagging).

  `service.delete_template` (`service.py:1531`) also removes the template from casts and drops its chats.
- Who reads them in the background: chat memory (`chat/memory.py:232, 263`), with no request behind it.
- **No auth.** Every project is open (`main.py:311`, `api.py:27`). Whimsy and Mythwarden send no token.
- `campaign/convert.py` turns a card into a `Template`; `adventure.template_out` turns a `Template` into a card
  (`extensions.whimsy`, `extensions.pantheon`).
- **npc_maker** `/api/v1` (`npc_maker/openapi/v1.json`; JotunheimPress/npc_maker N2/N3):
  - **NPCs:** `GET/POST …/npcs`, `GET/PUT …/npcs/{id}` (PUT needs the `revision` it read, else 409 `conflict`),
    `POST …/npcs/{id}/archive|restore`. There is no delete.
  - **Portraits:** `GET/PUT/DELETE …/npcs/{id}/portrait`.
  - **Access:** each call needs a jp-auth access token for the project (about 15 minutes). A role without
    `read_secrets` (tester, viewer) gets cards without secrets. A project jp-auth knows works even if npc_maker
    has never seen it.
  - **Errors:** problem+json. A database outage is a 503 with `Retry-After`.
- jp-parent decided how services call each other (jp-parent#14, `docs/spec-shared-auth.md`): **the caller's token
  is forwarded**; a service key is only for jobs with no user, and API keys aren't built yet (spec D-11).

Must not change: the template routes' shapes, `Template` itself, campaign and chat behaviour, and adventure packs:
export, import, the listing and delete (ADVENTURE_PACKS_PLAN.md), which the owner asked to keep (2026-12-14).

## Decisions

- **D-1: npc_maker holds the characters; narrative_engine keeps a mirror.** The `template` records stay, as a
  copy of the project's NPCs, so background jobs, an expired token and an npc_maker outage still read characters.
  Writes go to npc_maker first, then the mirror. Cost if wrong: a stale read for up to `MIRROR_TTL` after an edit
  made in npc_maker. (Claude)
- **D-2: The caller's token is forwarded** (jp-parent#14). A project route takes `Authorization: Bearer …` and
  hands it to the npc_maker calls of that request, through a context variable. It is never stored, logged or
  sent anywhere else. narrative_engine doesn't verify it (that is #14's job). npc_maker does, so a bad token
  fails there. Cost if wrong: none for security, since npc_maker still checks every call. (Claude)
- **D-3: Ids stay stable.** A template moved from narrative_engine keeps its id, and a `npc_link` record maps it to
  the NPC id, so campaigns, events, chats and casts are never rewritten. An NPC made in npc_maker appears with its
  own id. Cost if wrong: one more lookup per read. (Claude)
- **D-4: The card carries everything.** `Template` ↔ card is lossless: card fields as today, Whimsy's in
  `extensions.whimsy`, and narrative_engine's own fields and `extra` (the adventure pack tag included) in
  `extensions.narrative_engine`. The portrait is npc_maker's (`…/portrait`), and becomes `image` on read. (Claude)
- **D-5: Only a full-access token refreshes the mirror.** The role comes from the token's claims, read without
  verifying, since this only decides whether to refresh. A tester's or viewer's request reads the mirror, so a
  card without secrets never replaces one with them. (Claude)
- **D-6: Delete archives.** npc_maker has no delete, so deleting a template archives its NPC (restorable in
  npc_maker) and removes it from the mirror. `delete_template`'s clean-up of casts and chats is unchanged, and so
  is deleting an adventure pack import (it reports the characters as deleted). (Claude)
- **D-7: A switch per project, off by default.** `templates_source`: `local` (today) or `npc_maker`. A route moves
  a project's characters to npc_maker and turns it on; until then nothing changes for that project. Cost if wrong:
  two paths to keep working, until every project has moved. (Claude)
- **D-8: Changing a character needs a token** once a project uses npc_maker. Without one, a write answers 401
  "sign in to change characters"; reads work from the mirror. (Claude)

## Open questions

- **Q-1 (owner): Move your existing characters into npc_maker?** For example, the 16 of Haldon Legacy in your
  Whimsy project. This plan builds the move either way (S-5); the answer decides whether S-8 runs it on your
  projects or they start empty in npc_maker. Waits: S-8.
- **Q-2 (owner, for the Whimsy plan):** do Whimsy's own Studio and creation screens stay, on npc_maker's API, or
  does Whimsy send people to npc_maker's app? Doesn't block this plan.

## Steps

### [x] S-1: A template and an npc_maker card turn into each other with nothing lost
- Files: `campaign/convert.py` (`card_from_template`, `template_from_npc`), `campaign/tests/test_convert_npc.py`
- Interfaces: `card_from_template(t: Template) -> dict` (a V3 card, no image);
  `template_from_npc(npc: dict, template_id: str, image: Optional[str]) -> Template`.
- Values: narrative_engine's own fields go in `data.extensions.narrative_engine`:
  `{"v": 1, "agency", "relationships", "people", "groups", "secret_ids", "seed_id", "role", "aliases", "extra"}`.
- Check: a round trip of a template with every field set (lore, secrets, relationships, people, the
  `adventure_pack` tag) gives an equal template. Cards from companion, Chub and npc_maker's own export read as
  today. Each mapped field dropped in turn makes the test fail.
- Needs: nothing
- Ticket: #118
- Done 2026-12-14: unittest campaign.tests.test_npc_card → 9 OK; each of the 17 mapped fields, the stored block and the card extras dropped in turn → fails; whole campaign suite 594 OK

### [x] S-2: A client for npc_maker's NPC and portrait routes
- Files: `campaign/npcmaker.py`, `campaign/tests/test_npcmaker.py` (a stub server, never a running npc_maker)
- Interfaces: `NpcMaker(base_url, token)` with `list()` (paged, not archived), `get(id)`, `create(card)`,
  `update(id, card, revision)`, `archive(id)`, `portrait(id) -> Optional[bytes]`, `set_portrait(id, png)`.
- Values: `NPC_MAKER_URL` (default `http://npc_maker:7865`), 10 s per call. Errors map to the ports' errors:
  404 → `NotFound`; 409 `conflict` → `RevisionClash`; 401/403 → `Refused` (with npc_maker's message); 503 and
  connection failures → `StoreUnavailable`.
- Check: each mapping against the stub, and that the token is sent as `Authorization: Bearer` and nowhere else.
- Needs: nothing
- Ticket: #119
- Done 2026-12-14: unittest campaign.tests.test_npcmaker → 13 OK; 9 mutations of the error mapping, the header, the id quoting and the list filter → each fails

### [x] S-3: A request's token reaches the npc_maker calls it makes
- Files: `campaign/api.py` (`tenant()`), `main.py`, `campaign/auth_context.py`, tests in `campaign/tests/test_api.py`
- Interfaces: `caller_token() -> Optional[str]`, set per request from `Authorization`. The role claim is read
  unverified (D-5).
- Check: a route sees the token it was sent, and a request without one sees None. Two requests at once don't see
  each other's token. The token appears in no log line (caplog).
- Needs: nothing
- Ticket: #120
- Done 2026-12-14: unittest campaign.tests.test_auth_context → 12 OK (a thread-pool call and a streamed body see the token; two overlapping requests keep their own; memory jobs see none; nothing logged or printed holds it); 7 mutations → each fails; campaign suite OK

### [x] S-4: A project on npc_maker reads and writes its characters there
- Files: `campaign/npc_templates.py` (`NpcTemplates`, a `Collection[Template]`), `campaign/pg.py`, `campaign/files.py`
- Interfaces: `NpcTemplates(mirror, links, client_factory)`. `npc_link` records `{template_id, npc_id, revision}`.
- Values:
  - `MIRROR_TTL` = 5 s per project. A refresh lists the NPCs and fetches only those whose revision changed.
  - Without a full-access token, nothing is refreshed (D-5).
  - Writes go to npc_maker (`create` or `update` with the stored revision; `set_portrait` when `image` changed),
    then the mirror.
  - `delete` archives the NPC (D-6).
  - A write without a token is refused (D-8).
- Check: against the stub:
  - an edit made in npc_maker shows after the TTL;
  - a tester's read doesn't refresh, and secrets stay in the mirror;
  - with npc_maker down, reads come from the mirror and writes answer 503;
  - a revision clash answers 409;
  - 500 NPCs refresh in under 1 s when none changed.
- Needs: S-1, S-2, S-3
- Ticket: #121
- Done 2026-12-14: unittest campaign.tests.test_npc_templates → 19 OK, through the real `/templates` routes (500 unchanged NPCs refresh with no writes, well under 1 s); 12 mutations of the adapter's guards → each fails; campaign 619 + chat suites OK; `NE_PG_LIVE=1` test_on_pg + test_pg → 231 OK

### [x] S-5: A project can move its characters to npc_maker
- Files: `campaign/api.py`, `campaign/npc_templates.py`, `openapi/v1.json`, tests
- Interfaces: `GET /projects/{id}/templates/source` → `{source, moved, left}`;
  `POST /projects/{id}/templates/move-to-npc-maker?dry_run=` → `{moved: [{template_id, npc_id, name}], failed: […]}`.
  It needs a full-access token, creates each NPC with its portrait, writes the link, and turns the switch on only
  when nothing failed. Run again, it skips what's linked.
- Check: on the stub:
  - a dry run changes nothing;
  - a move keeps every id, and campaigns, chats and casts still resolve;
  - a failure partway leaves the source `local`, and a second run finishes;
  - `test_api.Spec` counts the new routes.
- Needs: S-4
- Ticket: #122
- Done 2026-12-14: unittest campaign.tests.test_npc_move → 8 OK (a campaign started before the move resolves its cast and plays a turn on the moved characters); 6 mutations → each fails; Spec counts 65 paths; openapi regenerated (only the two routes added); campaign and chat suites OK

### [x] S-6: Everything that touches characters works on an npc_maker project
- Files: the writers listed under Today, `campaign/tests/test_on_npcmaker.py`
- Check:
  - the campaign, chat, adventure and packs suites pass again with every tenant on the npc_maker source over the
    stub (the same way `test_on_pg` reruns them on Postgres);
  - adventure packs export, import with tags, list, and delete an import, which archives its characters;
  - a pack exported from a local project imports into an npc_maker one, and the reverse.
- Needs: S-4, S-5
- Ticket: #123
- Done 2026-12-14: unittest campaign.tests.test_on_npcmaker → 516 OK: 21 campaign and chat suites rerun with every project on npc_maker (each test ends checking every character it left is linked to an NPC; with writes skipping npc_maker, 336 fail), plus 5 explicit pack tests (import tagged, export, delete archives, local ↔ npc_maker both ways, a half-done import archives what it made). Whole suites: campaign 1162, chat 392, rhapsode 193 OK; `NE_PG_LIVE=1` on_pg + pg + chat on_pg → 543 OK

### [x] S-7: Docs say how it works
- Files: `CLAUDE.md`, `campaign/ports.py` docstring, `README.md` (`NPC_MAKER_URL`, forwarding a token),
  `openapi/v1.json`
- Check: `.venv/bin/python -m campaign.api > openapi/v1.json` gives no diff; the README names both settings.
- Needs: S-5
- Ticket: #124
- Done 2026-12-14: `.venv/bin/python -m campaign.api > openapi/v1.json` → no diff; README names `NPC_MAKER_URL` and forwarding the token; CLAUDE.md has *Characters from npc_maker* and the setting

### [x] S-8: Live (running services: ask)
- Changes the running `narrative_engine` container. Undo: run the image it ran before (tag `:pre-npc-maker`
  first); every project stays `local` until moved.
- Check, on a scratch project made for it in jp-auth, with the real npc_maker:
  - move its characters;
  - play a campaign turn and a chat turn;
  - export an adventure pack, import it into a second scratch project on npc_maker, then delete that import;
  - see the moved characters in npc_maker's app, `extensions.narrative_engine` intact after an edit there.

  Your own projects move only after Q-1, and once Whimsy sends tokens (the Whimsy plan).
- Needs: S-6, S-7, merged
- Ticket: #125
- Done 2026-12-14: live `narrative_engine` rebuilt from master `676a962` (old image kept as `:pre-npc-maker`); every existing project still `local`. On scratch jp-auth projects (a temporary admin a scratch account, now locked with a random password nobody holds) against the real npc_maker: dry run and move (ids kept, portrait and `extensions.narrative_engine` in npc_maker), a campaign turn (18 s) and a chat turn (9 s) on the moved characters, an edit made through npc_maker's API shown after the TTL with the extension intact, an adventure pack exported from one npc_maker project and imported into another, listed, and its import deleted (its 3 NPCs archived in npc_maker, none left in either), no token reads the mirror and can't write. Scratch projects deleted.

## Likely failures

1. npc_maker reshapes a card on PUT, dropping `extensions.narrative_engine` or Whimsy's fields → the round trip
   fails → S-8's edit in npc_maker's app checks it live; S-1 pins our side.
2. A background chat memory job runs after the request's token expired → it reads the mirror, never npc_maker →
   S-4 test: a read with no token after the TTL returns the mirror.
3. A tester's request refreshes the mirror with secretless cards → the narrator loses secrets → S-4 test (D-5).
4. npc_maker is down while a campaign turn reads its cast → the turn uses the mirror and goes on; a character edit
   answers 503 with `Retry-After` → S-4.
5. An adventure pack import half-done on npc_maker (some NPCs created, then a failure) → the import's undo
   archives what it made, as it deletes today → S-6 test with a failing stub.

## Not doing

- Verifying tokens in narrative_engine (jp-parent#14), or project roles here.
- A service key for jobs with no user (spec D-11); the mirror covers today's background reads.
- Moving player characters (personas), worlds or scenarios to npc_maker.
- Whimsy's and Mythwarden's side: sending tokens and using npc_maker's creation and portrait screens (their own
  plans). Mythwarden stays paused.
- Any change to npc_maker. If S-8 finds one is needed, it becomes an npc_maker issue.

## Decided while building

- **D-9: The module is `campaign/npc_card.py`**, not new functions in `convert.py`, which is about imported
  files. `extensions.narrative_engine` holds the whole template (`{"v": 1, "template": …}`, less id, image and
  times), not only the fields a card lacks. Reading back takes a card field only when it differs from the card
  as npc_maker last returned it (an edit there); everything else comes from the stored template. So npc_maker
  dropping fields it doesn't model (lore visibility and access) loses nothing. Cost if wrong: an edit made in
  npc_maker to a field it does keep, but reshapes, could be missed; S-8 checks a real edit.
- **D-10: npc_maker's list isn't paged, and it carries every card.** So `list()` is one call that returns
  each NPC's card and revision, and S-4's refresh compares revisions on that one answer instead of fetching
  changed NPCs one by one. Portraits are still fetched apart, only for NPCs whose revision or `has_portrait`
  changed. Cost if wrong: a big project's refresh moves every card each `MIRROR_TTL`; S-4's 500-NPC check
  measures it.
- **D-11: npc_maker's 401 and 403 become `Denied`, a `Refused` with `.status`**, so the API can answer 401 or
  403 rather than 400, and code that catches `Refused` still does. An archived NPC's 409 is `NotFound` (D-6).
  Other 5xx answers are `StoreUnavailable`, like a 503. Cost if wrong: none outside this step.
- **D-12: Memory jobs run with no token** (`auth_context.detached`, in `MemoryJobs.spawn` and `spawn_run`). An
  asyncio task copies its context when it is created, so without this a fold started by a turn would carry
  that turn's token and call npc_maker after it expired. The extraction a turn runs after its `done`
  (`service._extract_after`) keeps it: it is the same turn, seconds later. The middleware is pure ASGI, in
  `api.install`, so a streamed reply keeps the token until it ends. The tests are in their own file,
  `campaign/tests/test_auth_context.py`. Cost if wrong: a fold reads the mirror where it could have
  refreshed it, which is D-1's intent.
- **D-13: Writes stay last-write-wins, as local templates are today.** narrative_engine's template routes
  carry no revision, and a PUT reads first, which refreshes the mirror at most every `MIRROR_TTL`. So an edit
  made in npc_maker before that refresh is overwritten by a client that read the template earlier. A 409
  comes only when npc_maker changed it after this project's last refresh, within `MIRROR_TTL`. Cost if wrong:
  an edit in npc_maker's app can be lost to a stale Whimsy screen. A revision on the template routes is for
  the Whimsy plan, if it's needed.
- **D-14: The switch is a `template_source` record, and links are `npc_link` records,** in the same
  `records` table (folders `template_source/`, `npc_links/` in a file project), so no migration. The link keeps
  npc_maker's time as `npc_updated_at`: the stores stamp `updated_at` on every save. A refresh drops from the
  mirror (and unlinks) every linked NPC npc_maker no longer lists, since archived there means deleted here
  (D-6). The client errors map to API answers: `Denied` 401 → 401 `unauthenticated`, 403 → 403 `forbidden`.
- **D-15: npc_maker is called inline, as Postgres is.** The catalog routes are `async def` and call the
  collection directly, so an npc_maker call holds the event loop for up to its 10 s timeout, as a slow
  database does today. Moving the catalog routes to a thread is a separate change. Cost if wrong: a slow
  npc_maker stalls other requests for that long.
- **D-16: The move answers `{dry_run, moved, failed, switched, source}`.** It checks the token with one list
  call before writing anything, so a bad token or npc_maker down moves nothing. A refusal partway (401/403)
  stops the move; other failures are reported per character and the move goes on. A tester's or viewer's
  token is refused before npc_maker is asked. Cost if wrong: none outside this route.
- **D-17: The mirror keeps a template's image as it was saved**, as a local project does; npc_maker gets the
  cleaned picture (`adventure.clean_image`), or no portrait when it isn't a whole PNG or JPEG. Found by the
  seed pack rerun, whose test portrait isn't a whole PNG. Cost if wrong: such an image shows here and not in
  npc_maker, until the NPC next changes there.
- **D-18: From the branch review (2026-12-14).** Fixed:
  - importing campaign files reads the template records themselves;
  - `delete_template` deletes the template first, so a refused or failed delete touches no chat or cast;
  - a write links the NPC as soon as it exists, and the link records whether npc_maker has the portrait,
    so a move whose portrait failed sends it again rather than making a second NPC;
  - WebP portraits go both ways, and an image that isn't a picture leaves npc_maker's alone;
  - a failed refresh waits `MIRROR_TTL` like a good one, and any odd answer (404, 422, not JSON, not a list, a
    row without a card) reads the mirror and deletes nothing;
  - an NPC made in npc_maker carries this project's id.
  Not changed: the role claim is the caller's role in the token's own project (jp-parent#14's tokens are
  per project, and npc_maker 404s a token for another one); the inline calls stay as D-15 says.
- **D-19: `GET …/templates/{id}/npc` gives a template's NPC id (2026-12-14),** `{template_id, npc_id}`, null on a
  local project or for a template not linked yet; any role may read it. Found in Whimsy's live check
  (JotunheimPress/whimsy NPC_MAKER_PLAN.md S-9): Whimsy calls npc_maker itself for portrait jobs, and a moved or
  saved template's NPC has another id, which nothing here returned, so *Generate portrait* failed on every
  moved character. A route of its own rather than a field on the template, so the id never goes out in a PUT
  body, an adventure pack or a project file. Cost if wrong: a client makes one more call per portrait action.
