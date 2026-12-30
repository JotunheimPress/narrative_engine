# Rhapsode — Project Context

The product name is **Rhapsode**, tagline *The Narrative Engine* (formerly *AI Story Maker* —
renamed 2026-08-27). The project directory, image and container are unchanged: `ai_story_maker`,
`localhost/ai-story-maker`, `ai-story-maker`. The stack command is the repo name, `stack ai-story-maker`
(from `frontend.json`; the old `stack story` was dropped 2026-11-07).

## What this is

A self-hosted AI story/RPG/chat application built with FastAPI + uvicorn.
It runs as a Podman container and talks to two other containers on the same
machine: Oracle, the stack's text service (KoboldCPP behind it today), and ComfyUI for image generation.

The app has no external dependencies — everything runs locally.

## Running the project

```bash
# Start the container (already built)
./run-podman.sh

# Or rebuild after code changes
./run-podman.sh --rebuild

# Open in browser
http://localhost:7860

# Follow logs
podman logs -f ai-story-maker
```

The container is named `ai-story-maker` and joins the `ai-net`
Podman network so it can reach the other containers by name.

## Container topology

| Container      | Network        | Address                          | Role                  |
|----------------|----------------|----------------------------------|-----------------------|
| ai-story-maker | ai-net | `0.0.0.0:7860`                  | This app              |
| oracle         | ai-net | `oracle:5001` (`koboldcpp:5001` reaches it too) | Text: Oracle's API, KoboldCPP behind it |
| comfyui        | host           | `host.containers.internal:8188`  | Image generation      |

KoboldCPP currently runs: `Qwen3.8-9B-distill-heretic_nvfp4_q8_0`

ComfyUI has 9 checkpoints available (see Settings tab in the UI).

## File structure

```
ai_story_maker/
├── main.py                  # FastAPI app, all routes
├── run.py                   # Dev launcher (uvicorn --reload)
├── run-podman.sh            # Production container launcher
├── Containerfile            # Podman/Docker image definition (python:3.12-slim)
├── compose.yaml             # Podman Compose alternative to run-podman.sh
├── requirements.txt
│
├── models/
│   └── schema.py            # All Pydantic models (app-level)
│
├── rhapsode/                # Narrative engine — see "Narrative engine" below
│   ├── beats.py             # THE BEAT TABLE (story circle) + verb set
│   ├── models.py            # Engine contracts: Catalog, Dossier, Arc, Quest
│   ├── llm.py               # KoboldCPP native-API client (grammar + seed)
│   ├── planner.py           # Stage A: dossier -> eight-beat skeleton
│   ├── scoping.py           # Catalog subsetting (10-30 IDs per beat)
│   ├── grammar.py           # GBNF generation from beat + scoped catalog
│   ├── expander.py          # Stage B: beat -> quest, with repair + fallback
│   ├── validator.py         # Stage C: semantic checks GBNF cannot make
│   ├── arc.py               # State machine: advancement, divergence, replan
│   ├── store.py             # SQLite persistence (data/rhapsode/rhapsode.db)
│   ├── adapters.py          # Scenario -> WorldCatalog / Character -> Dossier
│   ├── cards.py             # {{user}} / {{char}} substitution
│   ├── worldgen.py          # Invent a world's places, powers, beasts, things
│   ├── api.py               # FastAPI router, mounted by main.py
│   ├── prompts/             # Versioned prompt templates ({{name}} placeholders)
│   │   ├── plan.v2.md       # v1 kept: quests record which version made them
│   │   ├── expand.v2.md
│   │   ├── replan.v2.md
│   │   ├── worldgen.v1.md
│   │   └── repair.v1.md
│   ├── fallbacks/
│   │   └── templates.py     # One hand-written quest per beat (never stall)
│   ├── tests/               # unittest; no model needed
│   └── harness/
│       ├── fake_catalog.json
│       ├── fake_dossiers.json
│       ├── walk.py          # CLI: walk an arc 1→8 and print every quest
│       ├── plan_batch.py    # CLI: generate N skeletons and read them
│       ├── arc_batch.py     # CLI: generate whole arcs and read them
│       └── play.py          # CLI: play one arc end to end, through the store
│
├── services/
│   ├── kobold.py            # KoboldCPP async HTTP client
│   ├── comfyui.py           # ComfyUI workflow client + STYLE_PRESETS
│   ├── pantheon.py          # Pantheon import/update: card/persona/preset -> Character
│   └── prompt_builder.py    # Mode-specific prompt construction
│
├── templates/
│   └── index.html           # Single-page app shell (Jinja2)
│
├── static/
│   ├── css/style.css        # Dark theme, all UI styles
│   └── js/app.js            # All frontend logic (vanilla JS, no framework)
│
└── data/                    # Mounted as volumes — persists outside container
    ├── sessions/            # Saved story sessions (JSON per session)
    ├── scenarios/           # Scenario presets (JSON per scenario)
    ├── characters/          # Character library (JSON per character)
    └── pantheon/            # Pantheon's library for one user — read-only mount, not ours
```

## Memory: Muninn

The shared memory package (`../muninn`, repo `JotunheimPress/muninn`, public under MIT) that Pantheon also
uses. What Rhapsode takes from it:

- **The prompt fits the window** (`muninn.context`). `build_messages(…, context_tokens,
  reserve, trimmed)` drops the oldest history turns until the prompt plus the reply fits; the
  system turn (world, characters, STORY SO FAR, relationships) is never touched, the newest turn
  always stays, and a trim is logged `[context] dropped N`. History used to be capped by message
  count only (`MAX_HISTORY_MESSAGES`, still applied), and KoboldCPP cuts an over-long prompt from
  the front with no error. The window is `KoboldSettings.max_context_length` (**0 = Auto**, the
  engine's `context` from Oracle's `GET /oracle/v1/capabilities`, via `KoboldClient.context_limit()`),
  never above the engine's. The reserve counts the client's 3 continuation rounds
  (`KoboldClient.CONTINUE_ROUNDS`).
- **The summary folds in context-sized passes** (`muninn.fold`). A backlog no longer goes to the
  model as one transcript that could push the instructions off the front; each pass folds into the
  summary the last one produced, and `last_summarized_index` records exactly the passes that landed.
  The memory job passes the same window.
- **The summary is cleaned before it is stored**: reasoning and stray template tags
  (`muninn.text.strip_reasoning`, in `KoboldClient.generate_answer`), the closing `Where things
  stand:` line kept through the 400-token cap (`muninn.summary`), and non-memory lines dropped
  (`muninn.checks`; first-person notes kept in first-person stories).
- **The relationship engine and models are Muninn's** (`from muninn import relationship as R`;
  `Relationship` / `RelationshipPreset` re-exported by `models/schema.py`). The math is identical
  to the copy it replaced; the descriptor now names concrete acts and the first refused one (the
  old `willing up to "none"` was a null instruction), in the NPC's own pronouns:
  `Character.pronouns`, blank = they/them (`prompt_builder.npc_pronouns`), editable in the
  character editor and filled by the Pantheon import. The emotion vocabulary is `muninn.emotion`;
  `services/emotions.classify` stays here.

- **Boundary note** (`prompt_builder.boundary_block`): each gated on-scene NPC's physical limit,
  restated as a system turn AFTER the closing user turn (never trimmed), naming concrete acts
  and saying once that refusing is a valid beat. Pantheon found the limit in the system turn alone
  was ignored by small models. Gated (`BOUNDARY_MODE = "gated"`) so a reminder about kissing
  doesn't trail every battle: an NPC gets it only when intimacy has begun (rung ≥ 1), attraction
  is ≥ `BOUNDARY_ATTRACTION` (40), or the player's message reaches for physical intimacy
  (`_INTIMATE`). Measured with `eval/story_memory --check boundary` (priming vs refusal).
- **Milestones** (`muninn.relationship.MILESTONES`): the first crossing of a stage or physical
  rung during `generate` adds a notice to `done.milestones` (shown as a 💞 system line) and
  queues a one-time beat in `StorySession.pending_milestones[npc_id]`, added to that NPC's
  relationship line the next time they are on scene and then consumed; the id lands in
  `Relationship.milestones` so it never fires twice. Quest `rel.*` deltas are picked up on the
  next turn the NPC is on scene. Tests: `rhapsode/tests/test_boundary_milestones.py`.

- **Per-NPC emotion reads** (`services/emotions.read_npcs`): after a reply, each NPC the reply is
  about gets their own read of how they feel toward the player (`classify(…, toward=(npc,
  player))`), at most `MAX_READS` (3) per turn in order of first mention, and only those NPCs
  move. One read of the whole reply used to move every on-scene NPC the same way, so an ally and
  a villain couldn't diverge, and NPCs named a few turns back moved too. "About" = named in the
  reply as a whole word, titles skipped ("Gareth" finds "Sir Gareth", "Al" doesn't match
  "also"); in chat mode the chat character always; in a one-NPC scene that NPC. Off-list answers
  map to the nearest label (`muninn.emotion.normalize`: "contempt" -> disgust) instead of
  becoming neutral. Tests: `rhapsode/tests/test_npc_reads.py`. Known miss: a one-line reaction
  behind a long speech by someone else can read neutral (eval `--check npc`).

- **NPC memory** (`muninn.episodic`, `StorySession.npc_memory[npc_id]`, session-scoped like
  relationships): what each NPC remembers about the player, in two layers. **Moments**, recorded
  by `generate` with no model call when a per-NPC read moves the relationship sharply
  (`MOMENT_MIN`) or a milestone fires: the player's line and the reply's line about that NPC,
  the "why" behind the numbers (strongest 6 kept). **Notes**, extracted by the memory job
  (`memory.remember_npcs`) from each stretch the summary folds, for up to 3 NPCs named in it:
  what the player did to or for them, promises, things learned. **Each NPC's extraction sees only
  the turns they witnessed** (`memory.witnessed`: turns that name them or that they speak, plus
  the player turn just before each): told "only what they saw", the model still gave an NPC who
  had left the scene what was said after, every run. Cleaned by `muninn.checks`, deduped, capped
  at 8. The job writes back only notes and turns only
  moments, so neither can overwrite the other. Each on-scene NPC's relationship line carries up
  to 3 notes and the latest moment (`episodic.render`, ≤ 480 characters). Clearing the story
  clears it. Tests: `rhapsode/tests/test_npc_memory.py`; eval `--check npcmem`.

- **Scene presence** (`services/scene.py`, behind `prompt_builder.active_npc_ids`): which NPCs'
  relationship text, memory and boundary notes go into the prompt. Over the last `WINDOW` (6)
  messages, plus the reply when there is one: names as whole words (`muninn.names`: titles
  skipped, "the captain" for Captain Imra); an NPC is present when their latest mention comes
  after any sentence naming them leaving ("Pell leaves to scout", "Varkas is long gone"); "left"
  only counts with what follows it or right after the name, so "points left" isn't an exit. With
  several NPCs and none named, nobody is present; the fallback is only the single NPC of a
  one-NPC scenario or the chat character. Stateless, computed from the messages each time.
  Tests: `rhapsode/tests/test_scene.py`; eval `--check presence` (16 cases plus 8 held-out).
- **DRY sampler** (`KoboldSettings.dry_*`, sent by `main._dry_params` with replies, Events and
  Write for me): penalises extending any word sequence already in the context. With `rep_pen`
  alone, when the player repeated an action the narrator copied its earlier reply near word for
  word (eval `--check repetition`). On by default (multiplier 0.8, as in Pantheon); 0 turns it
  off. Tests: `rhapsode/tests/test_dry.py`.
- **Quest ledger bridge** (`services/quests.py`): the engine's ledger lives in SQLite and the
  narrator never saw it, so a finished quest survived only if the summary happened to keep it.
  The engine now calls `EngineDeps.on_outcome(session, arc, quest, entry)` once per recorded
  outcome (`main._quest_outcome`), which copies it into `StorySession.quest_log` (a
  `QuestRecord` per quest, idempotent) and into the questgiver's NPC memory as a note with
  origin `"quest"` (only extracted `"auto"` notes are evicted first). The system turn carries a
  `QUEST LOG` after STORY SO FAR: newest 8 outcomes, oldest dropped to fit 900 characters.
  Tests: `rhapsode/tests/test_quest_bridge.py`; eval `--check ledger` checks every mode.

Plan:
`../companion/MEMORY_CORE_PLAN.md`. The eval is `eval/story_memory/` (results stay local,
git-ignored); its prompt-size check builds prompts the way `generate` does.

Builds need the checkout next to this one: `run-podman.sh` and `compose.yaml` pass
`--build-context muninn-src=../muninn` (and `bifrost-src=../bifrost`, the auth package); `MUNINN_REF` and
`BIFROST_REF` in the Containerfile record the tested commits. Host tests:
`uv pip install --python .venv/bin/python -r requirements.txt -e ../muninn -e ../bifrost`.

## Architecture

**Backend** — FastAPI with async/await throughout. No database; sessions and
scenarios are plain JSON files in `data/`. In-memory dict caches loaded
sessions. All generation is streaming SSE from the `/api/generate` endpoint.

**Frontend** — Vanilla JS single-page app. No build step, no framework.
State lives in a single `state` object. Uses `fetch` with a `ReadableStream`
reader to consume the SSE stream token-by-token for live text display.

**Text generation flow:**
1. JS POSTs to `/api/generate` with `{session_id, input_text, action_type}`
2. FastAPI loads the session, builds a mode-specific prompt via `prompt_builder.py`
3. Streams Oracle's `/v1/chat/completions` (`KoboldClient.chat_generate_stream`) back to the browser
4. On completion, appends the message, saves the session and sends `done`
5. **Then** the rolling summary (`memory.summarize`, a model call) runs in a background job,
   `main._memory_job` — one per session at a time, on a private snapshot. It writes
   `memory.summary` / `last_summarized_index` to the live session only if the session still
   exists, its memory didn't move and the folded turns are unchanged; otherwise it drops the
   result and a later turn redoes it. Before 2026-10-29 the summary ran before the save, so the
   reply stayed "busy" after its text was shown, and a stream cut in that window (closed tab,
   aborted fetch) lost a reply the player had already read. Same change as Pantheon's
   `_memory_job`. Tests: `rhapsode/tests/test_generate_memory.py`, each guard mutation-checked.
   **A new generation cancels a running job** (`_yield_memory_jobs`, called by `/api/generate`,
   `/api/event` and `/api/draft`): KoboldCPP does one generation at a time, so a turn sent
   while the summary ran waited behind it. The job's calls carry a genkey (`_YieldingKobold`);
   the abort (`kobold_client.abort`) stops it, it stores nothing and runs after a later turn.
   `_MemoryYielded` is a `BaseException` so the summary's best-effort `except Exception`
   can't swallow it; after `MEMORY_MAX_YIELDS` (2) in a row a job is left to finish. Same as
   Pantheon. Tests: `rhapsode/tests/test_memory_yields.py`; `rhapsode/tests/__init__.py`
   makes the abort a no-op so no test reaches a real backend.
   `DELETE /api/sessions/{id}/messages` now also resets the summary (it used to keep the cleared
   story's summary, and an index past the new end).

**Image generation flow:**
1. JS POSTs to `/api/generate/image` with checkpoint, style, dimensions, etc.
2. FastAPI builds a ComfyUI KSampler workflow JSON and POSTs it to `/prompt`
3. Polls `/history/{prompt_id}` until done, fetches PNG from `/view`
4. Returns base64-encoded PNG; JS displays it inline in the story

## Key models (models/schema.py)

- `StorySession` — the running state: mode, messages, scenario, RPG stats
- `Scenario` — world setting, characters, narrator config, generation config
- `Message` — role (narrator/player/character:name/system), content, optional image
- `KoboldSettings` — LLM connection + sampling params
- `ComfyUISettings` — image gen connection, checkpoint, style, sampler, etc.
- `RPGStats` — HP, stats, inventory, gold, quests, level/XP
- `PantheonLink` — on a `Character` imported from Pantheon: source kind + id, preset, the
  fields Pantheon owns, and a hash of them as last synced (see "Pantheon import / update")

## Pantheon import / update

Characters → **⇄ Pantheon: import / update** (shown only when the library is mounted; also
**Update from Pantheon** in the editor of an imported character). Pantheon's companions,
personas and relationship presets come over as **copies** — Rhapsode never writes to Pantheon,
whose files are mounted read-only, one user's `characters/ personas/ presets/` only.

| Pantheon | Rhapsode |
|---|---|
| Character card | NPC: name, description (+ pronouns), personality, example dialogue → `speaking_style`, appearance, portrait (upload, else the chosen sprite / VRM still) |
| Persona | Player character (`is_player`): name, title + description + background, image |
| Relationship preset | The NPC's `seed_relationship` (chosen per companion; ★ = paired with that card) |

`{{char}}` becomes the name and `{{user}}` "the player" at import — prompt_builder doesn't
expand macros (only the engine's `cards.py` does). The modal has two checklists: which
companions/personas, and which **scenarios and adventures in progress** to add them to or
update them in. Each item shows *new* / *up to date* / *changed in Pantheon* / *edited here*.

- **Update rewrites only Pantheon-owned fields** (`PantheonLink.owned`); role, quest-giver
  fields, location, faction and portrait prompt are Rhapsode's and survive. A field emptied in
  Pantheon is cleared here. A new appearance drops the visual-builder state (it would rebuild
  the old look on save).
- **edited here** = the copy differs from the last sync; an update overwrites those edits.
- **Adventures in progress** get the new description etc. on the cached session object (a turn
  in flight saves the same object). The starting relationship is not touched once the
  relationship exists — it only seeds a new one.
- A persona isn't added where the scenario already has a player; it's reported as skipped.
- The character editor spreads the stored copy before its own fields, so saving there keeps
  the link (and `seed_relationship`, `location`, `faction`, which it never showed).
- Tests: `rhapsode/tests/test_pantheon_import.py` (12), each guard mutation-checked.
- **Exposure:** this app publishes `0.0.0.0:7860` with no login, on purpose: the stack is a
  local product for whoever installs it, and every app is reachable from the LAN.

## Event / Continue / Write for me

The bar under the action chips, every mode (same feature as Pantheon's narrator, which
there is a separate voice — here the AI is already the narrator, so the new message is
an **Event**). *Event* streams something that happens in the scene — the world only, never
the characters' words or actions — and saves it as `role="event"` (dashed italic box,
"✦ Event"); text in the box steers it. It's its own short prompt
(`build_event_messages`: scene as a labelled transcript, rules restated last, one
paragraph via a `"\n\n"` stop — in Pantheon, without those, it wrote the characters'
lines for paragraphs). In history an event is narration (assistant), and when it's the
latest message the closing user turn names it (`event_reaction_turn`) instead of
"Continue.", so the next turn reacts rather than skipping past it. *Continue* is
`generate({cont: true})`: sends nothing, leaves the box alone. *Write for me*
(`build_draft_messages`) streams the player's next input into the box in the style of
their earlier ones. Events never touch relationships or RPG stats; Undo removes an event
alone. `clean_piece` drops "Event:" / "I write:" labels. Tests:
`rhapsode/tests/test_scene_events.py` (8), each guard mutation-checked.

## Story modes

Each mode in `services/prompt_builder.py` constructs a different raw-text
prompt that KoboldCPP continues:

| Mode      | Perspective | Prompt style                                    |
|-----------|-------------|-------------------------------------------------|
| story     | 3rd person  | Author notes + rolling narrative                |
| adventure | 2nd person  | `> action` then AI narrates outcome             |
| rpg       | 2nd person  | Same as adventure + stat block header; AI can emit `[HP: -10]` `[GAINED: sword]` tags which are parsed and applied to `RPGStats` |
| chat      | —           | Character card + `Name: message` dialogue turns |

## Image styles (services/comfyui.py)

`STYLE_PRESETS` dict — keys: `none`, `photorealistic`, `anime`, `fantasy_art`,
`oil_painting`, `watercolor`, `comic_book`, `dark_fantasy`, `cinematic`,
`pixel_art`. Each adds `positive_suffix` and `negative_prefix` strings to
the prompt before sending to ComfyUI.

## Environment variables

| Variable      | Default                                    | Purpose                     |
|---------------|--------------------------------------------|-----------------------------|
| `KOBOLD_URL`  | `http://oracle:5001`                       | Oracle, the text service (the name is older) |
| `COMFYUI_URL` | `http://host.containers.internal:8188`     | ComfyUI endpoint            |
| `PANTHEON_DIR` | `/app/data/pantheon`                      | Where Pantheon's library is mounted |
| `FORTUNA_URL` | empty (run-podman.sh: `http://fortuna-local:8009` when it is on `ai-net`) | Fortuna for the chat emotion, intimacy and guard reads; empty turns it off |
| `EMOTION_ENGINE`, `INTIMACY_ENGINE`, `GUARD_ENGINE` | `fortuna` | `fortuna` (KoboldCPP when it can't answer) or `kobold` (KoboldCPP only), per chat read |
| `NPC_MAKER_URL` | `http://npc_maker:7865` | npc_maker, for a project whose characters are there (`campaign/npc_templates.py`) |
| `HUB_SOURCES` | empty (no hubs) | The content hubs to add from, JSON: `[{"name": "Halo", "path": "/hub"}, {"name": "Public", "url": "https://…/index.json"}]`; a mistake in it stops the start |

All are settable at container runtime with `-e VAR=value`.
The first two can also be changed live via the Settings panel in the UI without restart.

`pantheon.env` (git-ignored, read by `run-podman.sh`) picks whose Pantheon library is
mounted: `PANTHEON_USER=<username>`, or `PANTHEON_USER=none` to turn the import off. Unset
and Pantheon has exactly one user → that one. `PANTHEON_DATA` overrides where Pantheon's
`data/` is (default `../companion/data`).

## API endpoints

```
GET  /                           # Serves the SPA
GET  /api/kobold/status          # {online, version, model, engine, where, leaves_machine}
GET  /api/kobold/settings        # Current LLM settings
POST /api/kobold/settings        # Update LLM settings

GET  /api/comfyui/status         # {online, version}
GET  /api/comfyui/settings       # Current image settings
POST /api/comfyui/settings       # Update image settings
GET  /api/comfyui/checkpoints    # List available SD checkpoints
GET  /api/comfyui/samplers       # {samplers: [...], schedulers: [...]}
GET  /api/comfyui/styles         # [{id, label}, ...]

GET  /api/sessions               # List all sessions (summary)
POST /api/sessions               # Create session
GET  /api/sessions/{id}          # Load full session
PUT  /api/sessions/{id}          # Update session fields
DEL  /api/sessions/{id}          # Delete session
DEL  /api/sessions/{id}/messages # Clear story history

GET  /api/scenarios              # List scenario presets
POST /api/scenarios              # Save new preset
GET  /api/scenarios/{id}         # Load preset
PUT  /api/scenarios/{id}         # Update preset
DEL  /api/scenarios/{id}         # Delete preset

GET  /api/pantheon               # Pantheon items, their copies here and their state, targets
POST /api/pantheon/sync          # {items:[{kind,id,preset_id}], targets:[{type,id}]}

POST /api/generate               # SSE stream: text generation
POST /api/event                  # SSE: a neutral scene event, saved as role "event" ({session_id, direction?})
POST /api/draft                  # SSE: the player's next input for the box; never saved
POST /api/generate/image         # Blocking: image via ComfyUI

# Narrative engine (rhapsode/api.py) — all session-scoped
GET  /api/sessions/{id}/world              # derived catalog + what it is missing
POST /api/sessions/{id}/world/generate     # invent places/powers/beasts/things
GET  /api/sessions/{id}/quest-givers       # eligible characters + readiness
GET  /api/sessions/{id}/arcs               # arcs in this session
POST /api/sessions/{id}/arcs               # {character_id} -> plan an arc (Stage A)
GET  /api/sessions/{id}/arcs/{aid}         # full arc
GET  /api/sessions/{id}/arcs/{aid}/next    # expand & cache the current beat
POST /api/sessions/{id}/arcs/{aid}/events  # {quest_id, outcome} -> advance
POST /api/sessions/{id}/arcs/{aid}/replan  # regenerate beats N..8
DEL  /api/sessions/{id}/arcs/{aid}         # ?terminated=true to keep the ledger
```

## Narrative engine (`rhapsode/`)

A package **inside this repo** that the existing SPA consumes — not a separate service.
Design spec: [`RHAPSODE_NARRATIVE_ENGINE.md`](RHAPSODE_NARRATIVE_ENGINE.md).

Given one NPC and a world catalog, it produces a coherent multi-quest arc, one quest at a
time, with machine-readable objectives. **The core invariant: the LLM never owns
progression.** A deterministic state machine owns the arc, the beat index, and which verbs
are legal next; the model only fills content into slots `beats.py` already decided exist.

**Which NPCs get arcs.** A `Character` with `is_quest_giver = True` (added to
`models/schema.py`) drives a story-circle arc. Ordinary NPCs are unaffected and keep
behaving exactly as they do now.

**Bridge to the relationship system.** A quest's `world_deltas` use a key convention: a key
of the form `rel.<axis>` (`rel.trust`, `rel.tension`, …) is applied to the session
`Relationship` between the player persona and that questgiver, so arc progress moves the
same axes the relationship strip already shows. Any other key is opaque and accumulates in
`Arc.flags` for the consumer to interpret.

### Decisions taken (were §15 open questions)

- **`travel` is a fifth verb**, not `talk` at a distance. A client has to be told plainly
  that an objective requires crossing to a location.
- **Beat-4 fan-out is config-driven**, from `Beat.min_quests`/`max_quests`, not model-chosen.

### Running the harness

```bash
python3 -m rhapsode.harness.walk                     # first dossier, all 8 beats
python3 -m rhapsode.harness.walk --dossier all       # all three fixture dossiers
python3 -m rhapsode.harness.walk --fail 4 --fail 6   # divergence: those beats fail
python3 -m rhapsode.harness.walk --plan llm          # real Stage A skeleton (needs Kobold)
python3 -m rhapsode.harness.walk --json              # machine-readable dump

python3 -m rhapsode.harness.plan_batch --count 20            # read 20 skeletons
python3 -m rhapsode.harness.plan_batch --dossier all --count 7

python3 -m rhapsode.harness.arc_batch --count 1              # one whole arc, ~55 s
python3 -m rhapsode.harness.arc_batch --dossier all --count 2

python3 -m rhapsode.harness.play                             # one arc, persisted
python3 -m rhapsode.harness.play --fail 4 --replan 5 --keep

python3 -m unittest discover -s rhapsode/tests -t .          # 185 tests, no model
```

The `-t .` matters: without it the test modules load as top-level and their relative
imports fail.

`walk` exits non-zero on any beat-table or catalog-reference violation. Quests are still
template-generated (the expander is step 5), which is enough to exercise the beat table, the
fan-out and the advancement rules.

`plan_batch` needs KoboldCPP up (`stack up`) and defaults to `localhost:5001`, since the
harness runs on the host rather than in the app container.

### Build status

| Step | Module | State |
|---|---|---|
| 1 | `beats.py`, `models.py` | ✅ done |
| 2 | `harness/` | ✅ done |
| 3 | `llm.py`, `planner.py` (Stage A) | ✅ done |
| 4 | `grammar.py`, `scoping.py` | ✅ done |
| 5 | `expander.py`, `validator.py` (Stage B/C) | ✅ done |
| 6 | `arc.py`, `store.py` | ✅ done |
| 7 | `api.py` + SPA integration | ✅ done |

`rhapsode/llm.py` is separate from `services/kobold.py` on purpose: the engine sends its own
prompt to Oracle's raw `/v1/completions` with `grammar` and `seed`, while the story path streams
`/v1/chat/completions`. It reads Oracle's capabilities first and refuses (`LLMError`) a grammar or
a raw prompt the engine can't take; a seed the engine can't honour is not recorded
([`ORACLE_API_PLAN.md`](ORACLE_API_PLAN.md) D-5, D-6). Every engine call uses the ChatML
prefilled-empty-`<think>` wrapper, because a `<think>` block and a JSON grammar cannot both go first.

### App integration (step 7)

**Arcs are session-scoped**, the same decision as relationships: one adventure, one set of
arcs, gone when the session is deleted. Every route is nested under a session, an arc from
another session 404s rather than merely being filtered out, and `delete_session` drops its
arcs.

**The catalog is derived from the scenario.** `adapters.py` is the only module that knows
both sides — the engine still imports nothing from the app, and `api.py` takes
`load_session` / `save_session` / `kobold_url` as injected callables, plus an optional
`on_outcome` hook called once per recorded quest outcome (the ledger bridge, below in "Memory:
Muninn"). `WorldSetting` now
carries `locations`, `items`, `creatures` and `factions` using the engine's own catalog
models, so there is one definition rather than two that drift, and NPCs are derived from the
scenario's own characters — an arc can only send the player to people who exist in the story.

Scenarios authored before the engine have none of that furniture, so `worldgen.py` invents it
once from the world's description and saves it onto the session's scenario, editable by hand
afterwards. **The model never writes an ID**: it gives names, and slugs are derived here,
which removes malformed IDs, collisions and mismatches in one go. Measured: 4 locations, 3
factions, 4 creatures and 6 items in ~10 s.

`Character` gains `is_quest_giver`, `want`, `need`, `wound`, `constraints`, `location` and
`faction`, all edited in the Characters panel. The Quests panel shows the derived world and
its gaps, the quest givers and whether they are ready, and an arc's eight beats with the
current one expandable a beat at a time.

**The relationship bridge is live**: completing a quest applies the beat's `rel.*` deltas to
the session `Relationship` and the strip re-renders. Verified end to end over HTTP — bare
scenario, furnished world, planned arc, four beats played, trust 0 -> 9, zero template
fallbacks.

Two bugs this surfaced, both invisible to the fixtures:

- **`Store` held one SQLite connection created at import time**, and FastAPI serves from a
  different thread; the very first request raised "SQLite objects created in a thread can only
  be used in that same thread". Now `check_same_thread=False` with an `RLock` serialising
  every method.
- **NPC scoping keyed only on faction.** Factions are optional and most authored scenarios
  have none, so a factionless questgiver saw no other NPCs at all — and beat 2, which permits
  only `talk`, had no expressible objective, falling back to a template in every such world.
  Scoping now also includes whoever is in the beat's locations.

One thing to know: a session embeds a **copy** of its scenario, so furnishing a world from the
Quests panel changes that session's copy, not the scenario in the library. That matches
session-scoped arcs, but it does mean a second session from the same scenario starts unfurnished.

### Arc state and persistence (step 6)

`arc.py` owns progression: `create_arc`, `ensure_beat` (idempotent — a client restart must
not change a quest's text), `record_outcome`, `replan`, `terminate`. A **failed** quest still
advances the beat; only its world deltas are withheld. Beat 4 advances on `min_completions`
successes, or once every sibling is resolved either way.

**Relationship deltas come from the beat table, not the model.** How much a quest shifts
trust *is* progression, and the core invariant says the model does not own that — left to the
model, an arc resolves emotionally at beat 3. `Beat.deltas` encodes the shape: tension climbs
to beat 6, where the cost is paid, and releases over 7 and 8. `expander.assign_deltas`
overwrites anything the model proposed, and the fallback templates read the same table, so
both paths move an arc identically.

`store.py` is **SQLite**, which deviates from the rest of the app's plain-JSON storage. The
reason is the `generations` table: §12 makes recording every request/response non-optional,
and that is tens of thousands of rows nobody wants as files. The schema is written so a
Postgres swap is mechanical — TEXT uuid primary keys (no rowid or AUTOINCREMENT dependence),
ISO-8601 text timestamps, JSON text columns, declared foreign keys. Deleting an arc cascades
to its quests and ledger but deliberately **keeps its generations**: the tuning record should
outlive the thing it explains.

The database lives at `data/rhapsode/rhapsode.db`. Only immediate subdirectories of `data/`
are volume-mounted, so that path is load-bearing — mounts were added to both `run-podman.sh`
and `compose.yaml`. While adding them: `compose.yaml` was missing `data/characters`, which
`run-podman.sh` has always mounted, so a compose-run container lost saved characters on
restart. Fixed in the same change.
`data/campaign` was missing from both until 2026-12-01; `run-podman.sh` copies campaigns out of a
container made before that, before removing it (`podman diff` doesn't list them, so it uses `podman cp`).

### Whose arc is it? — the single most important framing decision

**The questgiver owns the arc emotionally; the PLAYER does the going.** The want/need gap is
the questgiver's and they are the one who changes, but the player crosses the threshold,
struggles and returns.

The first version got this wrong, and the failure is instructive. Harmon's circle is a
protagonist structure, and §7.1 says "the arc belongs to ONE character", so `Beat.job` was
written for someone who physically moves — "Cross the threshold. Leave the familiar behind."
Every skeleton then had the *questgiver* travelling:

> "Mira walks out of Ashford and crosses the Old Span…" — for a character whose dossier says
> `cannot leave Ashford`. One generation tried to have it both ways: "She travels to the Old
> Span **without leaving Ashford**."

This is the real cause of the constraint violations recorded under Stage A below. That was
diagnosed as a prompt-adherence problem and fixed at Stage C with an objective-level check —
worth having, but treating a symptom. The *structure* was demanding the impossible thing and
no prompt wording was going to stop it.

Reframed (`plan.v2`), all twelve of a fresh batch put the player across the threshold, and
several turn the constraint into the reason:

> "Wren crosses into the Grey Fen, stepping across the road where Mira is forbidden to tread."
> "…while Aldis Venn remains pinned inside Reeve Hall."

The constraint became a story asset instead of a rule being broken. If you edit `beats.py` or
`plan.v2.md`, keep this framing: it is what makes a questgiver's limits generative rather than
an obstacle.

### `{{user}}` and `{{char}}`

The card convention is now implemented (`cards.py`). It was *named* in this codebase —
`Persona` is documented as "the `{{user}}` side of a relationship" — but nothing substituted
anything, so authored text like "to see {{user}} carry the commission", or any imported V2/V3
card, would have reached the model verbatim.

Substitution happens at the **content** layer, in `dossier_from_character`, before anything is
rendered into a prompt template. So `{{user}}` means the same thing at both layers: resolved in
authored text, and the template variable the planner is handed. `{{char}}` resolves to the
questgiver. Case and inner spacing are tolerated, as are the older `<user>` / `<char>` forms.

The player's name comes from `adapters.player_name`: the session persona, else the scenario's
player character, else the generic "the player" — the default persona name "You" reads badly in
a third-person skeleton, so it is treated as unset.

### GBNF on this build — read before touching `grammar.py`

Grammar sampling works on KoboldCPP 1.111.2, and an unparseable grammar **fails silently**:
you get unconstrained prose, not an error. The first working version of `grammar.py` looked
correct and produced 700 words of a fictional diary. Two constructs in the spec's §8.1
grammar are the cause, and `rhapsode/tests/test_grammar.py` pins both:

| Construct | Result |
|---|---|
| A rule wrapped onto a second line | **dropped** — emit one rule per line |
| `["\\/bfnrt]` in the string escape class | **kills the grammar** — use `["\\bfnrt]` |
| `{0,n}` bounded repetition | **works** — so objective counts are enforced structurally |

To check whether some construct is supported, post it with a trivial prompt and see whether
the output is constrained; `root ::= "yes"` is the smallest positive control.

Two things GBNF cannot do here, which therefore belong to Stage C: cross-field agreement (a
`kill` target actually living in the location beside it), and preventing a repeated
objective.

`grammar.py` deviates from §8.1 in one way on purpose. The spec gives `verb` and `target`
independent enums, which leaves `{"verb": "kill", "target": "item.rusted_seal"}` perfectly
representable. Here each verb gets its own objective alternative with its own target enum,
so verb/target pairing is enforced by the grammar too.

### Stage A: what 21 skeletons showed

Measured over the three fixture dossiers at temp 0.85: **21/21 parsed, 1 repair, ~6.3 s per
skeleton.** The want/need gap does produce arcs worth playing — partial wins at beat 5 that
get surrendered at beat 6 and land on the need at beat 8.

The one consistent failure was **dossier constraints being ignored**: Cotter Shaw's "will not
enter Reeve Hall" violated in several skeletons, once explicitly ("a confrontation he cannot
physically avoid"). Prompt wording did not fix it, and Stage C's objective-level check
(`validator.py`) catches what reaches an objective. **The root cause turned out to be the arc
framing** — see "Whose arc is it?" above. `plan.v2` fixes it at source; the Stage C check
remains as the backstop.

## RPG campaigns (`campaign/`): the Whimsy port

A one-time port of Whimsy's RPG campaign code (El-Iguana/companion, as of `857c994`), decided
in JotunheimPress/jp-parent#43. The plan and its phases are in
[`CAMPAIGN_PORT_PLAN.md`](CAMPAIGN_PORT_PLAN.md). It sits beside `rhapsode/` and the story
modes and touches neither.

- **Named in jp-parent's terms.** A template is the reusable character, a cast member is the
  instance, and a campaign is a playthrough of a world (the #12 session). Everything carries a
  `project_id`.
- **Storage and characters go through `campaign/ports.py`**. Campaigns and the catalog are in
  **PostgreSQL** (`campaign/pg.py`, #27, [`CAMPAIGN_POSTGRES_PLAN.md`](CAMPAIGN_POSTGRES_PLAN.md)): schema `narrative_engine` in database
  `jotunheim`, login from `stack db add narrative_engine --in jotunheim`, passed as `DATABASE_URL`.
  - records are whole documents in **`json`, never `jsonb`** (key order is cast order; `\u0000`)
  - a commit is one transaction holding the campaign's row; repeating one that succeeded returns it
  - migrations (`campaign/db/migrations`, Alembic) run at startup, one server at a time
  - the database down → 503 `store-unavailable`; a turn's own commit retries for 10 s
  - `campaign/server.py` refuses to start without `DATABASE_URL`, with a newer schema, or while
    `data/campaign` holds files never imported (`./run-podman.sh --import-campaigns`, which runs
    `campaign/importfiles.py`: all or nothing, compared before commit, files only read)
  - `campaign/files.py` (JSON files) stays for tests and as the import source
- **Lore found by meaning** (`campaign/recall.py`, Whimsy #89): a keyless lore entry is switched on
  for a turn whose input, note or last turns are about it in other words (Muninn's BGE embedder,
  baked into the image; gated as companion's). Who may know it is decided as for any entry. The
  vectors are cached in the campaign store's recall rows (Postgres `recall` table, migration 0003;
  `recall/<kind>.json` in a file campaign), which go with the campaign. No embedder (the venv has
  none) means nothing is found.
- **Earlier moments recalled** (`campaign/recall.py`, Whimsy #98, #133, #160): turns the summary
  covers, and scene records, are indexed (kind `turn` in the recall rows) by the memory job; each
  prompt asks about the input, note and last turns and gets the moments its voice may know of (a core
  AI: present or speaking, never only named; scenes they were in), shown as past with where they
  happened. Entries are dropped when their events leave the timeline. The gate repeats Muninn's (D-20).
- **Knowledge visibility** (`campaign/knowledge.py`): who knows a lore entry comes from records,
  never from its label alone. A `guarded` entry is a secret some characters share, with the `cover` they give
  instead; `knowledge.guarded_from` says which are in force in a scene (SHARED_SECRETS_PLAN.md).
  In such a turn (`service._write_guarded`) each character is written alone and nobody's prompt has the secret, not even
  the prompt of who knows it: they get the `cover` as true (`narrator.hidden_from`, `_guarding`). Sentences with its `keys`
  are cut from whole layers (`knowledge.without`; a new layer must go through `narrator._hide`), and private earlier turns
  about it are left out (`scene.unsaid`), with the memories made of them. Fortuna decides which, whether the player told it,
  and whom they speak to (`secrets_check.py`; off: the `keys`). A `told` or `found_out` never gives a guarded fact away: only the player's own words or `tell` do.
- **The cast in circles** (`campaign/cast.py`, phase 2): core / side / associate / ephemeral,
  with presence separate from tier and directed relationship edges. Plain functions over
  `WorldState`. Speaker names resolve by full name, alias, unshared given name (`cast.given_name`,
  the word after any title or epithet: Old Tom is "Tom"), a shortened name that fits one member,
  a family word for one of the player's relatives ("[Mum]", from the edge's `relation`), or a long
  tag clearly closest to one member's whole name (`cast.close_match`, "[Hermione Jran Granger]"). Merge folds a duplicate into the real member; `state.merged` maps its id
  for old events.
  **Who is in the scene follows the turn** (Whimsy #125, #128): an associate or ephemeral who
  neither speaks nor is named for 3 turns becomes nearby, after 6 absent (`cast.fade_quiet`, run
  by `state.apply` even when the extraction failed); an extracted arrival counts only if they speak
  or the turn names them (`cast.named_in`: also a surname or "nickname"); a "First seen (met at X)"
  profile reaches the prompt only while the scene is at X (`cast.current_profile`).
  **Someone the narration shows but the records have away** (#166): the extraction prompt names them,
  then one short here-or-mentioned question each (`state.ask_here`, at most `MAX_HERE_ASKS` a turn,
  anyone the extraction gave a feeling first; names in speech, the player's line or a speaker label
  don't count) adds a "here" to the arrivals, which go through the same arrival checks. A feeling
  alone brings nobody in. Someone the room rule refused (`WorldState.turned_away`, member -> turn)
  comes in if a turn within `cast.TURNED_AWAY_TURNS` (3) names them; a new scene clears it.
  **The scene stays put, and fuller rooms are harder to join** (`campaign/scene_limits.py`, Whimsy
  #131): a turn's place changes only when the player's words, a named place or a button move it
  (else refused: "the player didn't go anywhere", and `# Place` headings are dropped). Newcomers
  the player didn't name join every 2 turns with ≤2 others here, every 5 with 3–4, never at 5;
  past 5 the least involved side characters step back; quiet extras fade sooner in a fuller room.
  Paragraphs of newcomers who may not join are dropped (`tidied`). Counted in `WorldState.scene_turn`
  and `last_arrival`. GM narration isn't limited. The scene buttons (`scene_limits.SCENE_BEATS`,
  then `Scenario.scene_beats`) are listed in the campaign view as `beats`; a client sends a
  button's `direction`, and Time skip, Change of scene and Someone arrives are recognised by it.
- **The narrator** (`campaign/narrator.py`, phase 3): one call per turn, prompt in seven
  layers with a share of the window each (rules, world, player, scene, lore, memory, turns).
  Imported text sits under `===` headings as data, and can't open a heading of its own.
  `CAMPAIGN_PROMPT_ORDER=stable_first` (default; `classic` is the fallback) puts what changes
  every turn (scene, lore, the core AI's ties and feeling) in a system message after the turns, so
  KoboldCPP reuses the prompt up to the newest turn; tests read layers with `narrator.system_text`.
  `[Name]` tags become segments; untagged speech stays with its speaker. `campaign/guard.py`
  removes sentences that decide for the player character (one judging call, code removes; it
  sees the player's action, and sentences that only retell it or only look at the player aren't
  judged);
  `campaign/player.py` writes the player character's lines, secrets for the narrator only.
  A reply that shares 12 words in a row with an earlier turn loses the copied sentences
  (`narrator.cut_copies`; kept in `provenance.cut`) and stands. Only a replayed moment (a fifth of the reply
  and 40 words, half of it, or a third of what is said aloud), or nothing left, sends `retry` and is written once
  more. Someone in the scene who has become scenery (silent and repeating themselves) is left out of the
  narrator's next turn (`scene_habits.to_rest`; `provenance.rested`), unless the player's action involves them;
  a rested member doesn't fade. Tests: `test_copied_lines.py`.
  The text model is the `Model` port; `services/kobold.KoboldClient` is one as it is. It speaks
  Oracle's API ([`ORACLE_API_PLAN.md`](ORACLE_API_PLAN.md)): one cached capabilities read gives the model,
  window and features; DRY/XTC fields are sent only when the engine has them; health reports `engine`,
  `where` and `leaves_machine` (text sent to a third party: say so to the user).
- **What a turn changed** (`campaign/state.py`, phase 4): one extraction call proposes place,
  time, arrivals, discoveries, who learned what, feelings and promotions; `apply` keeps only
  what the cast, the facts and the turn's own words support, and the rest is logged with a
  reason in the turn's `state_update` event. Promotion is only ever a suggestion, never again
  once dismissed (`WorldState.declined`), and asked about only for who could be promoted. With
  `TurnRequest.changes_after`, the turn's `done` comes first and the extraction commits after it as
  its own revision, with an `update` event; the next turn waits for it (`service.settle`).
- **Memory** (`campaign/memory.py`): past FOLD_AFTER turns, older ones fold into the summary,
  and up to four members a fold get notes from only the turns they were present or spoke in (core
  AI first, then by tier); the rest catch up later from `notes_through`. Notes calls read the
  transcript first, at most NOTES_CALL_CHARS, aren't shown stored notes (repeats are dropped in code),
  and past NOTES_CAP the oldest auto notes are condensed. The same job first writes 2–4 notes on
  each finished scene (`scene_records`, a `scene_recorded` event); a core AI who wasn't there for
  the whole story gets the records of the scenes they were in instead of the summary. A core AI who
  last spoke before the summary's end gets "since you last spoke" (`catch_up`, a `caught_up` event)
  until they speak again; promoting someone to core starts the job. The last 5 summaries a fold,
  rebuild or restore replaced are kept (`summary_history`) and can be put back; `POST …/memory/rebuild`
  (or `python -m campaign.memory rebuild ID`, which asks the server) makes the memory again from the
  event log as one revision. `campaign/jobs.py`
  runs the fold in the background; a turn makes it step aside (KoboldCPP does one
  generation at a time). A turn whose commit clashes only with the job's own events (`memory.MEMORY_EVENTS`) is
  composed again on top of them; a rollback stops a running fold, and a fold whose turns were undone is dropped.
- **Setting, world, story, playthrough** ([`WORLD_ERAS_PLAN.md`](WORLD_ERAS_PLAN.md)). The screens call a `Scenario` a
  *campaign* and a `Campaign` a *playthrough*; stored names and routes keep the old words (D-3):

  | On screen | Stored as | Holds |
  |---|---|---|
  | Setting | `World`, `kind: "setting"` | what is true in every era; not played in |
  | World (era) | `World`, `builds_on` a setting | a period: its state, people and timeline |
  | Campaign | `Scenario` | the premise, its own people, lore and rules, what it leaves out of the era |
  | Playthrough | `Campaign` | one run |

  `campaign/layers.py` puts them together when a campaign is loaded (`service.load`, `start`) and stores nothing, so
  `p.world` is the composed copy: never save it. The nearer layer wins, by lore id or name.
  In a world with dates (`World.starts`), `WorldState.on` is the day and `date` only the time of it; read them with
  `calendar.when(state)` and change them with `calendar.tell` (`campaign/calendar.py`), never by assigning `date`. An era's events
  (`campaign/timeline.py`) happen when their day passes, unless the story or a person marked them otherwise; nothing a
  player can reach may show one that is still to come. `service.move` puts a playthrough in another world or story, and a
  rollback can't go past that.
- **Writing style** ([`WRITING_STYLE_PLAN.md`](WRITING_STYLE_PLAN.md)). `writing_style` on a `World` or `Scenario` goes among the
  rules of the narrator and the core AI (`narrator._styled`), the nearest one alone (`layers.style`). It is the one text a user writes
  that is an instruction and not data, so **every way in from a file passes `layers.unread`**, which leaves it off
  (`writing_style_off`) until someone saves it as on; a new importer must too. Without a style a prompt doesn't change by a letter.
- **Playing one of the cast** ([`PLAY_AS_CAST_PLAN.md`](PLAY_AS_CAST_PLAN.md)). `PlayerCharacter.template_id` names the template they were
  made from. In a campaign they play, that template isn't in the cast (`layers.without_played`), and their member carries its id, so
  what it knew they know and what the others feel toward it is toward them (`cast.known_as`). `service.load` works it out each time.
- **The scenario a campaign started from** ([`CAMPAIGN_SCENARIO_PLAN.md`](CAMPAIGN_SCENARIO_PLAN.md)):
  `service.start` keeps a copy in `campaign_created`'s payload (`scenario: {copy, names}`), so branches and
  rollbacks keep it. It is a reference only: turns still read the live scenario. `GET …/campaigns/{id}/scenario`
  serves it with the scenario it names now (`changed` by content, `deleted`); the player's view unless
  `secrets` is an allowlist (`export._PLAYER_FIELDS`, #145): name, description, premise, date, place, the
  opening scene's cast and their names, People by name and relation, the opening without AI-only setup, public
  lore. Absent storyline members, a person's note, `extra`, scene buttons and the starting state stay the
  author's. The player-view export filters it the same way and drops `campaign_created`'s `core_ai_note`. Campaigns started before 2026-12-15 have no copy (`started_from: null`).
- **The API** (`campaign/api.py`, phase 5a): `/api/v1/projects/{project_id}/…` for templates,
  players, worlds, scenarios and campaigns (create, view, turn as SSE, preview, cast, scene,
  checkpoints, rollback, branch, export, summaries and their restore, memory rebuild). Errors are `application/problem+json`; lists are
  cursor-paged. **After changing a route or a model it uses, regenerate the committed spec:**
  `.venv/bin/python -m campaign.api > openapi/v1.json` (a test fails on drift). **A caller is required only
  with `NE_REQUIRE_CALLER=1`** (`campaign/auth.py`, SEVERAL_PLAYERS_PLAN.md S-9; default off): then every route
  checks a jp-auth token (`NE_AUTH_JWKS_URL`) against its rule in `campaign/access.py` (`RULES`, `ROLES_FOR`),
  401 without one, 404 without the right. A campaign's own routes go by its **members** (`campaign/members.py`,
  S-10; table `campaign_members`, migration 0005, `members.json` in a file campaign; `…/campaigns/{id}/members`):
  the creator is GM, the GM adds players by jp-auth account, each playing one character, whose `player_id` the
  player routes then use; a removed member gets 403 at once. A campaign with no GM is the project owners'. Off, a request's `Authorization: Bearer` token is only passed on to
  npc_maker (below). `NE_REQUIRE_CALLER=1 .venv/bin/python -m unittest …` runs the API tests with it on, signed
  by keys made for the run (`campaign/tests/minted.py`).
- **A player's own view** (#35, [`PLAYER_VIEW_PLAN.md`](PLAYER_VIEW_PLAN.md)): `GET …/campaigns/{id}` is the author's and
  the GM's view (Whimsy's, unchanged). For a player who isn't the author:
  - `GET …/campaigns/{id}/player-view` (`campaign/player_view.py`) is an allowlist. It has the present and
    nearby cast (name, presence, portrait; no tier, notes, profile or absent members), the player character
    without secrets, the facts they know, the inventory, the story and the built-in scene buttons.
  - A turn with `view: "player"` gets a `done` with only the text, speakers, scene and that cast. It gets no
    `update`, `retry` as `{}`, and errors only in words a player may read (`service.player_error`). Drafts and
    Another take are refused for it.
  - Write for me with `view: "player"` (#156) still streams, since its text is the player's own move. Its errors
    come only in words a player may read. In either form, a model failure is an `error` event, not a broken stream.
  - `campaign/access.py` places every `/api/v1` operation id in `PLAYER`, `PUBLIC` or `NOT_PLAYER`.
    `campaign/tests/test_secrecy.py` fails on a route placed in none, or in more than one. It also plants a
    marker in every GM-only place and calls each `PLAYER` route as the player. **A new route goes into one of
    those lists, and a new player route into the marker test.**
- **Characters from npc_maker** (#30, [`NPC_MAKER_TEMPLATES_PLAN.md`](NPC_MAKER_TEMPLATES_PLAN.md)):
  `Catalog.templates` is `campaign/npc_templates.SourcedTemplates`, switched per project by a
  `template_source` record. `local` (every project until it is moved) is the template records, as before.
  `npc_maker`: npc_maker holds the characters and their portraits, and the template records are a mirror.
  - **The caller's token is forwarded** (`campaign/auth_context.py`, pure ASGI middleware from `api.install`):
    never verified here, stored or logged; its `role` claim is read unverified only to decide whether a read
    may refresh the mirror (owner, editor). Memory jobs run without it (`detached`) and read the mirror.
  - **The mirror** is refreshed by a read at most every `MIRROR_TTL` (5 s) per project, from one list call
    (`campaign/npcmaker.py`, the client), skipping NPCs whose revision and `updated_at` didn't move. A tester's
    read, a request with no token and npc_maker down all read the mirror. Archived in npc_maker = gone here.
  - **Writes** go to npc_maker first (a write with no token is 401, a tester's 403, npc_maker down 503), then
    the mirror; last write wins, as for local templates (D-13). Delete archives the NPC (npc_maker has no
    delete). Ids stay: an `npc_link` record maps a template id to its NPC; an NPC made in npc_maker shows
    with its own id.
  - **The card** (`campaign/npc_card.py`) carries the whole template in `extensions.narrative_engine`, so
    nothing npc_maker's card model lacks (lore visibility, the adventure pack tag) is lost; an edit made in
    npc_maker wins field by field.
  - **Moving a project**: `GET …/templates/source`, then `POST …/templates/move-to-npc-maker?dry_run=` with an
    owner's or editor's token: copies what isn't linked, keeps ids, switches only when nothing failed; run
    again, it finishes.
  - **A template's NPC** (`GET …/templates/{id}/npc`, D-19): `{template_id, npc_id}` for a client that calls
    npc_maker itself (Whimsy's portraits); a moved template's NPC has another id; null when local.
  - Tests use a stand-in, never a running npc_maker (`campaign/tests/npcmaker_stub.py`);
    `campaign/tests/test_on_npcmaker.py` reruns the campaign, chat and pack suites with every project on it.
- **Content hub items** (jp-parent `docs/spec-content-hub.md`; the file format is `bifrost.hub`): `campaign/hub_out.py`
  writes a world, a setting or a template as a file for a hub (`POST …/worlds|templates/{id}/hub-item`, `?preview=true` for
  every text that would go out). Card fields and settings are an allowlist, and a new `World`,
  `Template`, `LoreEntry` or `TimelineEvent` field fails `test_hub_out` until someone says whether it may go out.
  `campaign/hub_in.py` adds what was picked from the hubs in `HUB_SOURCES` (`GET …/hub/items`, `POST …/hub/add`, `dry_run`
  first). A secret of a character who wasn't picked waits in the world's `extra.hub.waiting`, with the narrator only.
  They are connected when the character is added, or when a refresh brings one in from npc_maker whose card has
  `extensions.hub` `{id, version, source}` (`SourcedTemplates.arrived`). `GET …/hub/updates` and `POST …/hub/update`: a newer
  version replaces a copy only if nobody edited it (`hub_in.fingerprint`). `extra.hub` is kept by a PUT, like the adventure pack tag.
- **Imports** (phase 5b): `campaign/convert.py` (cards, NPC seeds, persona files),
  `campaign/worldinfo.py` (SillyTavern World Info both ways), `campaign/seedpack.py` (seed
  packs: `python -m campaign.seedpack PACK` (into `DATABASE_URL`), or a zip to
  `/imports/seed-pack`) and `campaign/castimport.py` (`whimsy_cast` → a new campaign). Every
  file is untrusted: parsed and checked whole before anything is written.
- **The service layer** (`campaign/service.py`): `start`, `turn` (streams), `preview`,
  `change_cast`, `change_scene` and `load`, over a `Tenant`. Errors are `NotFound`, `Refused` and
  `RevisionClash` (phase 5 maps them to 404, 400 and 409). Promoting to side with `create_template`
  saves a new template through `Catalog`, after the commit: the seam for npc_maker's "template from
  instance" (#5). **A turn has two halves**
  (MYTHWARDEN_GM_PLAN.md): `generate` makes the model calls (narration, guard, extraction) and
  stores nothing; `compose` decides what they change, from the current state. A plain turn composes
  and commits at once; a **draft** (`draft_turn`, `approve`, `reject`) keeps what `generate` made,
  in the store (`save_draft` …, one per campaign, migration `0002_drafts`), so the GM can edit the
  narration and pick changes before it is composed. Approving rebases over memory folds only.
  - **GM narration** (`gm_narration`): the GM's own segments, `source: "gm"`, never the player's
    words, not guarded; extraction only with `extract`.
  - **Held NPCs** (`CastMember.held`, cast actions `hold`/`release`): named in the prompt's scene
    layer and closing note; `narrator.without_held` drops their lines.
  - **The core AI** (#32, Whimsy's phase 9a with its #111, #114, #148 and call-in rule): one present
    side character, made `core`/`primary_ai` by the GM, for the current scene only (`cast.core_ai`,
    `end_core`). `TurnRequest.mode` `""` goes to them, `"narrate"` to the narrator, `"core"` to them;
    calling someone in goes to the narrator (`service.turn_voice`). Their prompt is
    `narrator.compile_core`: their template, what they know, only turns they were present for, and
    the summary only if they saw all of it. `narrator.keep_voice` keeps each writer to its part.
  - **The character spoken to answers** ([`ADDRESSED_VOICE_PLAN.md`](ADDRESSED_VOICE_PLAN.md)): in a group
    the narrator had everyone speak every turn, whatever the prompt said. With no core AI in the scene and
    no mode, a turn whose action names one character (`cast.addressed`: here, not held, with a template;
    a possessive names nobody) is written by `compile_core` for them, for that turn only: no tier change,
    `provenance.voice` as for a core AI. "To" means called by name or in something the player's
    character does (`cast.spoken_to`), not only mentioned. Not when the player's character goes
    somewhere, someone is to come in, or the turn has a button or a note. `service.for_voice` keeps such
    a turn in the moment (`TurnLimits.one_voice`: no time heading, nobody fades). Another take keeps the
    voice unless it has a new action or `mode: "narrate"`. `CampaignOptions.addressed_voice` (default
    true) turns it off.
  - **The player can say who a turn is to** (`TURN_TO_PLAN.md`): `TurnRequest.to` is `""` (worked out as
    above), `"all"` (the narrator) or a member's id, who answers alone whatever the action names,
    before the core AI and the option (`service.picked` refuses who can't: not in the scene, held, no
    template). Only with `mode` `""`. The narrator still takes it when the player's character goes
    somewhere or someone is to come in. A retake with `to` picks the writer again. `provenance.to`
    records it. The service keeps no memory of it: the client sends it each turn.
  - **Help for the player** (`campaign/assist.py`, `service.assist`, `service.recap`): Write for me
    within `control`, three suggestions, a recap of at most 300 words; built from an allow-list of
    what the player can see, refused while a turn for the campaign is being written.

Tests use `unittest`, like `rhapsode/`:
`.venv/bin/python -m unittest discover -s campaign/tests -t .`
They use the file store; with `NE_PG_LIVE=1` they also start a scratch Postgres in podman (its own
container, killed and stopped by the outage tests) and run the store and API suites on it again
(`test_pg`, `test_importfiles`, `test_on_pg`).
The GM's controls are checked live by `eval/campaign/gm.py --pack examples/worlds/lantern_harbor
--script eval/campaign/gm.json` (needs KoboldCPP: it uses the GPU).
`campaign/tests/test_acceptance.py` plays the example world (`examples/worlds/lantern_harbor`)
end to end through the API. Against a live KoboldCPP:
`KOBOLD_URL=http://127.0.0.1:5001 .venv/bin/python eval/campaign/run.py --pack
examples/worlds/lantern_harbor --script eval/campaign/lantern_harbor.json` (a throwaway store;
results in `eval/campaign/results/`, git-ignored). The plan's phase 6 holds the last run.

## Known issues / future work

- No user accounts or auth — single-user local app
- Sessions are in-memory + disk; server restart drops in-memory cache (reloads
  from disk on next access, so no data is lost)
- ComfyUI workflow is hardcoded to a basic KSampler pipeline; LoRA support,
  ControlNet, SDXL refiner, etc. would need workflow nodes added in
  `services/comfyui.py::_build_workflow()`
- RPG stat parsing relies on the LLM voluntarily emitting bracket tags — works
  with instruction-tuned models, unreliable with base models
- No streaming for image generation (ComfyUI's API is request/poll, not SSE)
- The default scenario ("The Wanderer's Tale") is created on first startup if
  `data/scenarios/default-fantasy.json` does not exist
