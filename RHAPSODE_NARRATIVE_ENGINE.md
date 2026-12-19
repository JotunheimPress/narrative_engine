# Rhapsode — The Narrative Engine

Context document for Claude Code. Describes the architecture, data contracts, and build
order for the dynamic quest-generation engine in the `ai_ecosystem` suite.

**Status:** design spec, not yet implemented.
**Runtime:** Python 3.11+, FastAPI, kobold.cpp (local, OpenAI-compatible + `/api/extra`
grammar support). No hosted model dependency.
**Position in suite:** Rhapsode is a service in the shared `ai_ecosystem` backend. Pantheon
holds the figures, Iguana Studio renders them, Rhapsode puts them in motion.

---

## 1. Purpose

Given one NPC and a description of the world they live in, produce a coherent multi-quest
narrative arc, one quest at a time, on demand, where each quest carries machine-readable
objectives that a game client can actually execute.

**Non-goals.** Rhapsode does not simulate the world, own player inventory, run combat, or
render dialogue. It does not know what engine consumes it. It emits data.

---

## 2. The core invariant

> **The LLM never owns progression.**

A deterministic state machine owns the arc, the beat index, and the set of objectives that
are legal to emit next. The model only fills content into slots the engine has already
decided exist.

Every design decision below follows from this. When in doubt during implementation, ask
"could a bad generation break the arc?" — if yes, move that decision out of the model and
into code.

---

## 3. Glossary

| Term | Meaning |
|---|---|
| **Arc** | One NPC's complete eight-beat story. The top-level persistent object. |
| **Beat** | One of the eight story-circle positions. Fixed, ordered, never skipped. |
| **Skeleton** | The eight one-line beat intents, generated once at arc creation. |
| **Quest** | A fully expanded beat: title, hook dialogue, objectives, rewards, completion dialogue. |
| **Objective** | A single machine-readable task: verb + target + count + location. |
| **Ledger** | Compacted record of what actually happened in completed beats. Feeds continuity. |
| **World catalog** | Caller-supplied inventory of legal entity IDs, item IDs, locations, factions. |
| **Dossier** | The NPC's characterization: want, need, wound, voice, faction, resources. |

---

## 4. The beat table

Harmon's story circle, not the full Hero's Journey — eight beats, it loops, and each
position has a clear functional job. **This table is the spine of the system.** It lives in
config (`rhapsode/beats.py`), not in a prompt. It is what makes generated quests feel like
an arc rather than a shuffled bag: the verb budget itself carries the story shape.

| # | Beat | Functional job | Allowed verbs | Fan-out |
|---|---|---|---|---|
| 1 | **You** | Establish the NPC's normal. Low stakes, introduces voice. | `talk`, `fetch` | 1 |
| 2 | **Need** | The ask. What's missing. | `talk` | 1 |
| 3 | **Go** | Cross the threshold. Leave the familiar. | `travel`, `escort` | 1 |
| 4 | **Search** | Adapt and struggle. The long middle. | `kill`, `fetch`, `talk` | **2–4** |
| 5 | **Find** | Get the thing wanted. | `kill`, `fetch` | 1 |
| 6 | **Take** | Pay the price for it. | `kill`, `escort` | 1 |
| 7 | **Return** | Come back changed. | `escort`, `travel` | 1 |
| 8 | **Change** | The new normal. Resolution. | `talk`, `fetch` | 1 |

**Verb set.** `kill`, `fetch`, `talk`, `escort` are the committed four. `travel` appears in
beats 3 and 7 — implement it as `talk` with a target NPC in a distant location, or add it as
a fifth verb. Decide before writing `beats.py`; do not leave both paths open.

**Fan-out.** Beat 4 (Search) holds 2–4 sibling quests sharing one skeleton entry. Any subset
satisfying `min_completions` (default 2) advances the arc. This is where "multiple quests per
NPC" lives without breaking the spine. All other beats are single-quest.

**Hard rule.** A quest generated for beat N may only use verbs in row N. Enforced by grammar
(§8), not by prompt instruction.

---

## 5. Data contracts

All models are Pydantic. Schemas here are illustrative shapes, not final field lists —
implement as Pydantic models in `rhapsode/models.py` and derive JSON Schema from those.

### 5.1 World catalog (caller-supplied, injected)

Rhapsode never knows about Godot, Pax Ganelonia, or any specific game. The caller posts a
catalog; Rhapsode returns objectives referencing only IDs from it.

```json
{
  "catalog_id": "pax-ganelonia-v3",
  "locations": [
    {"id": "loc.grey_fen", "name": "The Grey Fen", "tags": ["wilderness", "dangerous"]},
    {"id": "loc.ashford", "name": "Ashford", "tags": ["town", "safe"]}
  ],
  "npcs": [
    {"id": "npc.mira_solvig", "name": "Mira Solvig", "location": "loc.ashford",
     "faction": "fac.wardens", "role": "quartermaster"}
  ],
  "items": [
    {"id": "item.rusted_seal", "name": "rusted seal", "tags": ["quest", "small"]}
  ],
  "creatures": [
    {"id": "cre.fen_lurker", "name": "fen lurker", "location": "loc.grey_fen", "tier": 2}
  ],
  "factions": [
    {"id": "fac.wardens", "name": "The Wardens",
     "relations": {"fac.reeve_guild": "hostile"}}
  ]
}
```

Catalogs are stored by `catalog_id` and referenced thereafter. Cache the derived grammar
alongside — regenerating it per request is wasteful.

### 5.2 NPC dossier

```json
{
  "npc_id": "npc.mira_solvig",
  "name": "Mira Solvig",
  "want": "to reclaim her brother's commission from the Wardens",
  "need": "to accept that he chose to leave",
  "wound": "signed the transfer order that sent him to the Fen",
  "voice": "clipped, procedural, deflects with paperwork",
  "faction": "fac.wardens",
  "resources": ["warden ledgers", "access to the armory"],
  "constraints": ["cannot leave Ashford", "will not harm Wardens directly"]
}
```

`want` vs `need` is the engine of the whole arc. The skeleton prompt (§7.1) leans on the gap
between them; if a dossier has them identical or missing, reject it at validation rather than
generating a flat arc.

### 5.3 Arc (persisted)

```json
{
  "arc_id": "uuid",
  "npc_id": "npc.mira_solvig",
  "catalog_id": "pax-ganelonia-v3",
  "seed": 918273,
  "status": "active",
  "current_beat": 4,
  "skeleton": [ {"beat": 1, "name": "You", "intent": "..."}, ... ],
  "quests": { "1": {...}, "2": {...}, "4": [{...}, {...}] },
  "ledger": [ {"beat": 1, "outcome": "completed", "summary": "..."} ],
  "world_deltas": [ {"beat": 2, "key": "mira.trust", "op": "add", "value": 1} ]
}
```

`status`: `active` | `complete` | `terminated` (see §10).

### 5.4 Quest (the output that matters)

```json
{
  "quest_id": "uuid",
  "arc_id": "uuid",
  "beat": 4,
  "title": "What the Fen Keeps",
  "hook": "Mira's dialogue offering the quest. In her voice.",
  "objectives": [
    {"verb": "kill", "target": "cre.fen_lurker", "count": 4, "location": "loc.grey_fen"},
    {"verb": "fetch", "target": "item.rusted_seal", "count": 1, "location": "loc.grey_fen"}
  ],
  "completion": "Mira's dialogue on turn-in.",
  "failure": "Mira's dialogue if the player fails or abandons.",
  "rewards": [{"type": "item", "id": "item.warden_token", "count": 1}],
  "world_deltas": [{"key": "mira.trust", "op": "add", "value": 1}],
  "min_completions": 2
}
```

`min_completions` only meaningful on beat 4 sibling groups; 1 elsewhere.

---

## 6. Pipeline

### Stage A — Plan once (arc creation)

One LLM call. Input: dossier + a thin world summary (location names, faction names, the
NPC's own faction relations — **not** the full catalog). Output: eight beat intents, one
line each, **no mechanics**.

Cheap, and regenerable at will since nothing downstream exists yet. Expose regeneration in
any authoring UI.

### Stage B — Expand on demand

Triggered when the player reaches beat N. Input:

1. Dossier
2. Full skeleton (all eight lines — continuity depends on the model seeing where it's going)
3. Compacted ledger for beats 1..N-1
4. Current world-state slice supplied by caller
5. **Only** the catalog subset in scope (see §8.2)
6. The verb subset for beat N

Output: one quest object (or 2–4 for beat 4).

### Stage C — Validate and repair

1. Schema validation (Pydantic)
2. Verb whitelist check against beat table
3. Target resolution — every `target` and `location` must exist in the catalog
4. Semantic checks: count within bounds, target reachable from location, no objective
   requiring the player to harm the questgiver's own faction if `constraints` forbid it
5. On failure: feed the specific error back, retry. **Max 2 retries.**
6. On exhaustion: fall back to a template quest for that beat (§9.3)

With grammar sampling (§8) most of Stage C is a formality rather than where 30% of
generations die.

---

## 7. Prompts

Keep prompts in `rhapsode/prompts/` as versioned template files, not inline strings. Every
generated quest records the prompt version that produced it.

### 7.1 Stage A system prompt (shape)

```
You are a story planner. You produce the eight-beat skeleton of a character arc using
Dan Harmon's story circle: You, Need, Go, Search, Find, Take, Return, Change.

The arc belongs to ONE character. It is driven by the gap between what they WANT and
what they NEED. They should get what they want and discover it was not what they needed,
or fail to get it and find the need met anyway.

Write one line per beat. State only what happens and why it matters to the character.
Do NOT invent tasks, quantities, items, monsters, or rewards. Do NOT write dialogue.
Do NOT use any proper noun that does not appear in the world summary.

Output JSON: {"beats": [{"beat": 1, "name": "You", "intent": "..."}, ...]}
```

### 7.2 Stage B system prompt (shape)

```
You are writing ONE quest for beat {n} ("{beat_name}") of an existing character arc.

The job of this beat is: {beat_job}

You may use ONLY these verbs: {allowed_verbs}
You may reference ONLY the IDs listed in the catalog below.

Write the quest in {npc_name}'s voice: {voice}
The hook must sound like a person with a problem, not a job board posting.
Reference what has already happened where it is natural to do so.

Do not resolve the arc early. Beat {n} of 8.
```

Then user message: skeleton, ledger, world-state slice, scoped catalog.

**Voice note.** The prose fields are where this either works or reads like generic fantasy
filler. Give the model the `voice` line and one example of the NPC speaking in the dossier
if you have one. It matters more than any other prompt tweak.

---

## 8. Grammar-constrained generation

kobold.cpp supports GBNF grammar sampling. **Use it.** Do not rely on JSON-schema prompting
and hope. An invalid objective should be structurally unrepresentable, not something caught
afterward.

### 8.1 Per-request grammar generation

Build the grammar at request time from (a) the beat's allowed verbs and (b) the scoped
catalog. Verb becomes a literal enum of that beat's verbs; target becomes a literal enum of
in-scope IDs. Prose fields stay free strings so voice isn't flattened.

```gbnf
root      ::= "{" ws quest-body ws "}"
quest-body::= "\"title\":" ws string ws ","
              ws "\"hook\":" ws string ws ","
              ws "\"objectives\":" ws objectives ws ","
              ws "\"completion\":" ws string ws ","
              ws "\"failure\":" ws string

objectives::= "[" ws objective (ws "," ws objective)* ws "]"
objective ::= "{" ws "\"verb\":" ws verb ws ","
              ws "\"target\":" ws target ws ","
              ws "\"count\":" ws count ws ","
              ws "\"location\":" ws location ws "}"

# --- generated per beat ---
verb      ::= "\"kill\"" | "\"fetch\"" | "\"talk\""

# --- generated per scoped catalog ---
target    ::= "\"cre.fen_lurker\"" | "\"item.rusted_seal\"" | "\"npc.mira_solvig\""
location  ::= "\"loc.grey_fen\"" | "\"loc.ashford\""

count     ::= [1-9] [0-9]?
string    ::= "\"" ([^"\\] | "\\" ["\\/bfnrt])* "\""
ws        ::= [ \t\n]*
```

Bounded repetition (`{1,3}`) is supported by recent llama.cpp; if the pinned build rejects
it, use `*` and enforce the objective count in Stage C.

Implement in `rhapsode/grammar.py` with `build_grammar(beat, scoped_catalog) -> str`.
Cache on `(catalog_id, beat, scope_hash)`.

### 8.2 Catalog scoping

Do not send the whole catalog. A 400-entry catalog produces an unusable grammar and a
distracted model. Scope to:

- The NPC's own location and any location named in the skeleton line for this beat
- Creatures in those locations
- Items tagged `quest` or already in the ledger
- NPCs of the same faction plus any faction with a relation entry

Target 10–30 IDs. This is a real tuning knob — too narrow and every arc uses the same three
monsters, too wide and targeting drifts.

### 8.3 If voice quality suffers

Fall back to two calls: an unconstrained prose call (title, hook, completion, failure), then
a grammar-constrained mechanics call given that prose. Slower, better voice. Measure before
switching.

---

## 9. Validation, repair, fallback

### 9.1 Repair loop

On validation failure, resend with a terse error block:

```
Your previous output was rejected:
- objective[1].target "item.brass_key" is not in the catalog
- objective[0].verb "escort" is not permitted at this beat

Emit corrected JSON only.
```

Two retries maximum. Log every repair with the failure reason — repair frequency by beat is
the best early signal of a bad prompt or bad scoping.

### 9.2 Determinism

Store the seed on the arc. Stage B uses `seed + beat_index` so the same arc regenerates
identically. Cache expanded quests by `(arc_id, beat_index)` so a client restart never hands
a player different text for a quest they already have.

### 9.3 Template fallback

One hand-written template quest per beat, parameterized on `(npc_name, nearest_location,
tier-appropriate creature)`. Bland but structurally valid. The arc must never stall because
generation failed three times.

---

## 10. Divergence and replanning

Players refuse quests, fail them, and murder questgivers. **Never regenerate a whole arc in
response.**

| Event | Handling |
|---|---|
| Quest declined | No state change. Re-offer cached quest on next interaction. |
| Quest failed | Record in ledger with `outcome: "failed"`. Advance beat. The skeleton stays; the ledger carries the loss forward and Stage B will reference it. |
| Quest abandoned | Same as failed, distinct outcome tag. |
| World-state contradicts skeleton | `POST /replan` — regenerate beats N..8 only, with beats 1..N-1 pinned as fixed context. |
| Questgiver dies | Arc `status: terminated`. Ledger persists as world-state other arcs can reference. |

That last row is what turns a set of NPCs into an ecosystem rather than eight isolated
storylines. A terminated arc's ledger should be queryable as world facts.

---

## 11. API surface

```
POST   /rhapsode/catalogs                   store a world catalog, returns catalog_id
POST   /rhapsode/arcs                       create arc from dossier + catalog_id (Stage A)
GET    /rhapsode/arcs/{id}                  full arc state
GET    /rhapsode/arcs/{id}/next             expand & cache next quest (Stage B+C)
POST   /rhapsode/arcs/{id}/events           record outcome, advance beat index
POST   /rhapsode/arcs/{id}/replan           regenerate beats N..8
DELETE /rhapsode/arcs/{id}                  terminate
```

`GET /next` is idempotent — returns the cached quest if the beat is already expanded.

Module name `rhapsode` in the polyrepo; import alias `rhap` at call sites if the full word
gets tedious.

---

## 12. Persistence

SQLite to start (single-writer, fine for local), schema written so a Postgres swap is
mechanical. Tables: `catalogs`, `arcs`, `quests`, `ledger_entries`, `generations`.

`generations` stores every raw LLM request/response with prompt version, seed, grammar hash,
latency, and repair count. Non-optional — arc quality tuning is impossible without it.

---

## 13. Repo layout

```
rhapsode/
├── beats.py           # THE BEAT TABLE. Start here.
├── models.py          # Pydantic contracts
├── grammar.py         # GBNF generation from catalog + beat
├── scoping.py         # catalog subsetting
├── planner.py         # Stage A
├── expander.py        # Stage B
├── validator.py       # Stage C + repair loop
├── arc.py             # state machine, beat advancement, replan
├── llm.py             # kobold.cpp client, grammar param, retries
├── store.py           # persistence
├── api.py             # FastAPI router
├── prompts/
│   ├── plan.v1.md
│   └── expand.v1.md
├── fallbacks/
│   └── templates.py
└── harness/
    ├── fake_catalog.json
    ├── fake_dossiers.json
    └── walk.py        # CLI: run an arc 1→8, print every quest
```

---

## 14. Build order

Engine-first. No API and no frontend until arcs read well.

1. **`beats.py` + `models.py`** — the beat table and contracts. Nothing else can be right
   until these are.
2. **`harness/`** — fake catalog, three fake dossiers, `walk.py`. Build this second, before
   any real generation code. It's the instrument you'll tune everything else with.
3. **`llm.py` + `planner.py`** — Stage A only. Generate 20 skeletons, read them all. If the
   want/need gap isn't producing interesting arcs, fix the prompt now.
4. **`grammar.py` + `scoping.py`** — grammar generation with unit tests asserting invalid
   IDs are unrepresentable.
5. **`expander.py` + `validator.py`** — Stage B/C. Walk full arcs. Read fifty of them.
6. **`arc.py` + `store.py`** — state machine and persistence.
7. **`api.py`** — the HTTP surface.
8. Frontend or game-client integration, once the consumer is decided.

Step 2 is the one that's tempting to skip and shouldn't be. Being able to read fifty
generated arcs in an afternoon is what determines whether the beat table and prompts are
right, and that's what determines whether this feels good.

---

## 15. Open questions

- **`travel` as a fifth verb, or `talk` at distance?** Decide before `beats.py`.
- **Beat 4 fan-out count** — is 2–4 driven by the model, or by arc-level difficulty config?
  Lean toward config.
- **Cross-arc awareness.** Should Stage B see other NPCs' completed arcs? Powerful, and a
  fast route to prompt bloat. Defer past step 7.
- **Reward balance.** Rhapsode currently invents rewards from catalog items. If the consuming
  game has an economy, rewards should probably be requested from the caller instead of
  generated.
