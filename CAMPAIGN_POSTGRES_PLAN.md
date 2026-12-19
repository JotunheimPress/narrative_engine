# Campaigns on Postgres

Status: approved 2026-12-01

Campaigns, worlds, scenarios, templates and players move from JSON files to the shared PostgreSQL, behind the
interfaces in `campaign/ports.py` (issue #27; jp-parent #10, #21; Mythwarden D-14, D-17). Nothing above those
interfaces changes, and neither does `/api/v1`. Comes before campaign members (jp-parent
`docs/spec-shared-auth.md`, S-6).

## Today
`campaign/files.py` is the only implementation. `main.py:309` opens it per project. Methods are synchronous
and called from async code (`campaign/service.py`). `state.json` is the commit point, a lock per folder keeps
one writer, and `_cut_uncommitted` cleans up after a crash. Every store test is in `campaign/tests/test_core.py`
and builds `FileCampaignStore` itself. The container mounts `data/campaign` since #28.

Not touched: `rhapsode/` and its SQLite, the story modes, characters (npc_maker's, later).

## Decisions
- **D-1: Records are stored whole, in `json` columns, with a few plain columns to find them by.** Not `jsonb`:
  it reorders keys, and **cast order matters** (`WorldState.present`), and it refuses `\u0000`, which imports
  can contain. Cost: no indexes inside a record; nothing needs one. (Claude)
- **D-2: A commit is one transaction** that locks the campaign's row, checks the revision, and writes events,
  state and checkpoint. `_cut_uncommitted` has no counterpart. (Claude)
- **D-3: Repeating a commit that already succeeded returns its result.** A connection can drop after the
  database committed. If the campaign is one revision on and that revision's event ids are exactly ours, it
  was ours. (Claude)
- **D-4: The store stays synchronous,** with 3 s to connect and 5 s for a statement. Only the commit at the end
  of a turn (`service.py:324`) runs in a thread, retried for up to 10 s, so a short outage doesn't lose a turn
  someone has already read. Cost: a slow database stalls other requests for up to 5 s; making the ports async
  is a later change. (Claude)
- **D-5: psycopg 3, SQLAlchemy Core and Alembic** (#10 chose the last two). (Claude)
- **D-6: The service migrates its own schema at startup,** under an advisory lock, and refuses a database newer
  than it knows. (Claude)
- **D-7: Files stay as the test store and the import source.** The server uses only the database. (user)
- **D-8: The server refuses to start while there are file campaigns that were never imported,** and says the
  command. Otherwise an upgrade would look like every campaign had vanished. (Claude)
- **D-9: No foreign keys from campaigns to worlds, scenarios or players,** as today: `service.py` handles
  missing ones. Events and checkpoints do belong to their campaign and go with it. (Claude)
- **D-10: Project ids are plain text,** owned by auth. Every query names the project. (Claude)

## Open questions
- ~~Q-1: is the database required to run narrative_engine?~~ Answered 2026-12-01 (user): yes. One path to test.
  Cost: it no longer starts on an installation without `stack install postgres`.

## Schema (`narrative_engine` in database `jotunheim`)

| Table | Key | Columns |
|---|---|---|
| `records` | `project_id, kind, id` | `doc json`; kind is template, player, world or scenario |
| `campaigns` | `project_id, id` | `revision int`, `updated_at text`, `doc json` (Campaign), `state json` (WorldState) |
| `events` | `project_id, campaign_id, seq` | `revision int`, `id text`, `doc json`; index on `campaign_id, revision` |
| `checkpoints` | `project_id, campaign_id, revision` | `pinned bool`, `label text`, `state json` |
| `imports` | `id` | `source text`, `at timestamptz`, `counts json` |

An event's `id` isn't unique: a branch copies events with their ids. The newest 30 checkpoints stay, plus pinned
ones, as today.

## Steps

### [x] S-1: The store tests run on either store
- Files: `campaign/tests/test_core.py` split into what any store must do (`store_contract.py`) and what is
  about files (torn lines, cut tails, backups)
- Check: 124 tests still run and pass, on files only
- Needs: nothing
- Done 2026-12-01: `unittest discover -s campaign/tests` → 124 passed.

### [x] S-2: Schema and migrations
- Files: `campaign/db/` (tables, Alembic), `requirements.txt`
- Interfaces: `open_engine(url)`, `migrate(engine)`
- Check: on a scratch Postgres 18: from empty; twice; two at once; a newer version is refused
- Needs: nothing
- Done 2026-12-01: `Migrations` in `test_pg.py` passes, with four at once; the migrations also match the tables in code.

### [x] S-3: `PgCatalog` and `PgCampaignStore`
- Files: `campaign/pg.py`
- Interfaces: `open_pg_tenant(engine, project_id, user_id) -> Tenant`
- Check: the contract tests pass on Postgres with `NE_PG_LIVE=1`. Also: 20 commits at once on one revision → one
  wins; killing the server during commits → every revision whole, none half; a repeated commit (D-3) → one
  revision; cast order and a `\u0000` survive; another project's ids find nothing
- Needs: S-1, S-2
- Done 2026-12-01: `NE_PG_LIVE=1 … test_pg` → 23 passed, five runs in a row. Without it: 124 pass, 23 skipped.

### [x] S-4: Import from files
- Files: `campaign/importfiles.py`: `python -m campaign.importfiles ROOT [--dry-run]`
- Values: all or nothing in one transaction; each project's campaigns with events, checkpoints and pins; reads
  everything back and compares before committing; an id already there with other content stops it; the files
  are never changed
- Check: Lantern Harbor played on files, imported, then its export and view compared: equal. Damaged
  `events.jsonl` → refused with the campaign's name. Second import → nothing to do
- Needs: S-3
- Done 2026-12-01: `test_importfiles.Import` → 6 passed: Lantern-Harbor-style campaigns with rollback and branch compare equal in every read, view and export; damage refused whole and named; second import does nothing. In the built image: import, then nothing to do.

### [x] S-5: The server uses it
- Files: `main.py`, `campaign/api.py` (503 `store-unavailable`), `campaign/service.py:324` (D-4),
  `run-podman.sh`, `compose.yaml`, `openapi/v1.json`, `CLAUDE.md`, `README.md`
- Values: `run-podman.sh` passes `postgres/clients/narrative_engine.env`, or stops and says
  `stack db add narrative_engine --in jotunheim`
- Check: API and acceptance tests pass on Postgres. Database stopped before a turn's commit and started within
  10 s → the turn is stored once; not started → an `error` event, nothing stored. Server started first →
  503, then recovers. D-8 refuses
- Needs: S-4, Q-1
- Done 2026-12-01: `NE_PG_LIVE=1` → `test_pg`, `test_importfiles`, `test_on_pg` (the API, acceptance, cast, narrator and import suites again on Postgres): 112 passed; without it 160 pass. In a scratch container on a scratch network: refused before the import with the command, 200 after, 503 with Postgres stopped, 200 again by itself. 14 of 16 breakages caught at first, the 2 missed now have tests; `if unread` is a second check behind the gap check. `openapi/v1.json` unchanged.

### [x] S-6: Set up on this machine (changes the database: ask first)
- `stack db add narrative_engine --in jotunheim`, build and start the container, play one scripted turn with a
  fake model. No GPU.
- Undo: stop the container; `stack db drop narrative_engine` (backs up first)
- Check: the campaign is still there after `stack restart` of it and of Postgres; `stack db backup`, restore to a
  new database, and it opens there
- Needs: S-5
- Done 2026-12-02: login added; container built and started on this branch; the example world imported and one scripted turn played (fake model, inside the container) → revision 2. Same after `stack restart narrative_engine` and `stack restart postgres`. `stack db backup jotunheim`, restored as a new database: the campaign opened there with the app's login, the turn's relationship note included. The check project and the restored copy were deleted afterwards.

## What this settles for jp-parent #21
Connection settings, schema owner and migrations, project isolation, two writers and transactions, backup and
dev setup, **for narrative_engine**. Still open there: character tables, vectors, the `generations` log.

## Likely failures
1. Someone upgrades and sees no campaigns → refused at startup with the import command → S-5
2. A world with a very large lorebook → a 10 MB record saves and loads → S-3
3. `stack db rotate` while running → 503 until restarted, and the log says why → S-5
4. Two containers start together on an empty database → one migrates, the other waits → S-2
5. An old database restored under newer code → migrated at startup; newer under older → refused → S-2

## Not doing
Async ports · row-level security · foreign keys to the catalog · moving `rhapsode/` · campaign members
(the next piece) · several player characters (#19)

## Decided while building

- **D-11: `StoreUnavailable` is not a `CampaignError`,** because the API turns those into "refused", which would
  blame the player's request for an outage. (Claude)
- **D-12: The live tests start their own Postgres in podman** (`NE_PG_LIVE=1`) rather than take a URL, so they can
  kill and stop it and can never be pointed at real data. (Claude)
- **D-13: A record from an older schema is migrated when read and written back at its next change,** not at once:
  reading stays reading. Nothing has a second schema yet. (Claude)
- **D-14: The seed-pack command writes to the database** (`--root` keeps files, for tests); left on files, a pack would
  land where the server no longer looks and then block its start. (Claude)
- **D-15: `run-podman.sh` checks for files never imported before it removes the running container,** and stops,
  naming `--import-campaigns`. That runs the import in a one-off container, with the old one stopped. (Claude)
- **D-16: A campaign whose creation crashed before its state was written is skipped, and reported;** a crashed
  commit's leftovers and a `campaign.json` one revision behind are not damage. Anything else odd stops the import. (Claude)
- **D-17: Import remembers each item it brought in,** so a second run never brings back what was deleted or changed
  since. (Claude)
- **D-18: Files found only after the database came up** (it was down at start) make campaigns answer 503 and log
  why, since the server is already running. (Claude)
