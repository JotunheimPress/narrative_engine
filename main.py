"""
Rhapsode — FastAPI backend
Connects to KoboldCPP for text and image generation.
"""
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from contextlib import asynccontextmanager
from pathlib import Path
import asyncio
import uuid
import json
import os
import re
from datetime import datetime

from models.schema import (
    Scenario, StorySession, GenerateRequest, ImageRequest,
    Message, StoryMode, KoboldSettings, ComfyUISettings, RPGStats, Character, Relationship,
    SceneRequest,
)
from services.kobold import KoboldClient
from services.comfyui import ComfyUIClient, STYLE_PRESETS, get_checkpoint_defaults
from services.prompt_builder import build_messages, build_image_prompt, active_npc_ids
from services import prompt_builder
from muninn import context, episodic
from muninn import relationship as R
from services import emotions, quests
from services import memory
from services import pantheon

from rhapsode.api import EngineDeps, build_router, delete_session_arcs
from campaign import api as campaign_api
from campaign.db import url_from_env
from campaign.jobs import MemoryJobs
from campaign.server import Stores
from rhapsode.store import Store

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / "data"
SESSIONS_DIR = DATA_DIR / "sessions"
SCENARIOS_DIR = DATA_DIR / "scenarios"
CHARACTERS_DIR = DATA_DIR / "characters"
RHAPSODE_DIR = DATA_DIR / "rhapsode"        # narrative-engine arc database
CAMPAIGN_DIR = Path(os.environ.get("CAMPAIGN_DATA_DIR") or DATA_DIR / "campaign")   # old campaign files, to import

for d in (DATA_DIR, SESSIONS_DIR, SCENARIOS_DIR, CHARACTERS_DIR, RHAPSODE_DIR):
    d.mkdir(parents=True, exist_ok=True)

# ---------------------------------------------------------------------------
# App state
# ---------------------------------------------------------------------------
sessions: dict[str, StorySession] = {}

_default_kobold_url = os.environ.get("KOBOLD_URL", "http://oracle:5001")
kobold_settings = KoboldSettings(base_url=_default_kobold_url)
kobold_client = KoboldClient(kobold_settings.base_url)

_default_comfyui_url = os.environ.get("COMFYUI_URL", "http://comfyui:8188")
comfyui_settings = ComfyUISettings(base_url=_default_comfyui_url)
comfyui_client = ComfyUIClient(comfyui_settings.base_url)

# Narrative engine (rhapsode/). Arcs are session-scoped, like relationships.
arc_store = Store(os.environ.get("RHAPSODE_DB") or (RHAPSODE_DIR / "rhapsode.db"))


# RPG campaigns (campaign/) are in PostgreSQL.
campaign_stores = Stores(url_from_env(), CAMPAIGN_DIR)


@asynccontextmanager
async def lifespan(app: FastAPI):
    campaign_stores.start()
    _ensure_default_scenario()
    yield
    await kobold_client.close()
    await comfyui_client.close()
    await engine_router.llm_holder.aclose()
    arc_store.close()
    campaign_stores.close()


app = FastAPI(title="Rhapsode", version="1.0.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _now() -> str:
    return datetime.now().isoformat()


async def _load_session(session_id: str) -> StorySession:
    if session_id in sessions:
        return sessions[session_id]
    path = SESSIONS_DIR / f"{session_id}.json"
    if not path.exists():
        raise HTTPException(404, f"Session '{session_id}' not found")
    sess = StorySession(**json.loads(path.read_text()))
    sessions[session_id] = sess
    return sess


async def _save_session(session: StorySession) -> None:
    session.updated_at = _now()
    sessions[session.id] = session
    (SESSIONS_DIR / f"{session.id}.json").write_text(session.model_dump_json(indent=2))


# ---- memory maintenance, after the reply --------------------------------------------
# /api/generate saves and sends `done` first; memory.summarize runs afterwards here. The
# session object is shared through the `sessions` cache, so the player can send the next
# turn, clear the chat or delete the session while the summary waits on the model:
#   - jobs for one session run one at a time, and each summarizes a private snapshot
#     (own messages list + own memory), never the live object mid-flight;
#   - the result is written to the live session only if it still exists, its memory did
#     not move meanwhile, and the turns it folded are unchanged — otherwise it is dropped
#     and a later turn redoes it (the threshold is re-checked on every turn).
_memory_locks: dict[str, asyncio.Lock] = {}
_memory_tasks: set[asyncio.Task] = set()      # strong refs: the loop keeps only weak ones


def _spawn_memory_job(session_id: str) -> asyncio.Task:
    task = asyncio.create_task(_memory_job(session_id))
    _memory_tasks.add(task)
    task.add_done_callback(_memory_tasks.discard)
    return task


class _YieldingKobold:
    """The memory job's view of the backend: every call carries this job's genkey, so a
    new generation can cancel it (_yield_memory_jobs), and a cancelled call never
    returns its partial text — it raises, and the job stores nothing."""

    def __init__(self, base, key: str):
        self.base, self.key, self.cancelled = base, key, False

    def _check(self, result=None):
        if self.cancelled:
            raise _MemoryYielded()
        return result

    async def _call(self, name, prompt, params):
        self._check()                       # cancelled before this call: don't start it
        return self._check(await getattr(self.base, name)(prompt, {**params, "genkey": self.key}))

    async def generate_answer(self, prompt, params):
        return await self._call("generate_answer", prompt, params)

    async def generate_answer_full(self, prompt, params):
        return await self._call("generate_answer_full", prompt, params)

    def __getattr__(self, name):
        return getattr(self.base, name)


class _MemoryYielded(BaseException):
    """A memory job stopped to let a generation through; it runs again after a later turn.

    A BaseException, like asyncio.CancelledError: the memory steps are best-effort and
    catch `Exception` around every model call, which would swallow it and let the job
    carry on."""


# KoboldCPP does one generation at a time, and the summary pass (plus NPC notes) runs
# right after `done`, so a turn sent soon after waited behind it — in Pantheon, which has
# the same job, measured as the next reply's first token at 52 s instead of 2-3 s. Any
# new generation (a turn, an Event, Write for me) now cancels the running job; it is
# idempotent and runs again after a later turn. A job that has yielded MEMORY_MAX_YIELDS
# times in a row is left to finish, or a quick player would keep the summary from ever
# landing while the oldest turns are trimmed out of the prompt unsummarised.
MEMORY_MAX_YIELDS = 2
_memory_running: dict[str, _YieldingKobold] = {}
_memory_yields: dict[str, int] = {}


async def _yield_memory_jobs() -> None:
    """A generation is about to start: stop background memory work that would delay it,
    the campaigns' folds included (one KoboldCPP serves both)."""
    await campaign_jobs.step_aside()
    for sid, k in list(_memory_running.items()):
        if k.cancelled or _memory_yields.get(sid, 0) >= MEMORY_MAX_YIELDS:
            continue
        k.cancelled = True
        _memory_yields[sid] = _memory_yields.get(sid, 0) + 1
        await kobold_client.abort(k.key)
        # A call sent just before the abort may not have reached the backend yet, and an
        # abort for a key it doesn't know does nothing: send it again shortly.
        _memory_tasks.add(t := asyncio.create_task(_abort_later(k.key)))
        t.add_done_callback(_memory_tasks.discard)


async def _abort_later(key: str, delays=(0.5, 2.0)) -> None:
    for d in delays:
        await asyncio.sleep(d)
        await kobold_client.abort(key)


async def _memory_job(session_id: str) -> None:
    lock = _memory_locks.setdefault(session_id, asyncio.Lock())
    async with lock:
        k = _YieldingKobold(kobold_client, f"rhapsode-mem-{uuid.uuid4().hex[:12]}")
        _memory_running[session_id] = k
        try:
            await _maintain_memory(session_id, k)
            _memory_yields.pop(session_id, None)
        except _MemoryYielded:
            print(f"[memory] job for session {session_id[:8]} yielded to a generation", flush=True)
        except Exception as e:  # noqa: BLE001 — best-effort, as it always was
            print(f"memory maintenance failed for session {session_id}: {e!r}", flush=True)
        finally:
            if _memory_running.get(session_id) is k:
                del _memory_running[session_id]


def _session_live(session_id: str) -> StorySession | None:
    """The cached session, unless it has been deleted."""
    sess = sessions.get(session_id)
    if sess is None or not (SESSIONS_DIR / f"{session_id}.json").exists():
        return None
    return sess


async def _maintain_memory(session_id: str, kobold=None) -> None:
    kobold = kobold or kobold_client
    live = _session_live(session_id)
    if live is None or not memory.needs_summary(live):
        return
    summary0, index0 = live.memory.summary, live.memory.last_summarized_index
    folded0 = [(m.id, m.content) for m in live.messages]
    work = live.model_copy()                       # shallow: only these two are written
    work.messages = list(live.messages)
    work.memory = live.memory.model_copy()
    work.npc_memory = {k: v.model_copy(deep=True) for k, v in live.npc_memory.items()}
    await memory.summarize(kobold, work, context_tokens=await _context_tokens())
    summary1, index1 = work.memory.summary, work.memory.last_summarized_index
    if (summary1, index1) == (summary0, index0):
        return
    live = _session_live(session_id)
    if live is None:
        return                                     # deleted meanwhile
    if (live.memory.summary, live.memory.last_summarized_index) != (summary0, index0):
        return                                     # cleared or summarized meanwhile
    if [(m.id, m.content) for m in live.messages][:index1] != folded0[:index1]:
        return                                     # a folded turn is gone or changed
    live.memory.summary, live.memory.last_summarized_index = summary1, index1
    # NPC notes come only from this job (one per session at a time); moments come only
    # from turns, which may have added some meanwhile, so only notes are written back.
    for cid, mem in work.npc_memory.items():
        live.npc_memory.setdefault(cid, mem.model_copy(update={"moments": []})).notes = mem.notes
    await _save_session(live)


async def _context_tokens() -> int:
    """The window to budget against: the setting (0 = Auto), never above the backend's."""
    return context.effective(kobold_settings.max_context_length,
                             await kobold_client.context_limit())


def _ensure_relationships(session: StorySession) -> None:
    """Lazily create a session-scoped relationship for each NPC (Phase 3 seeds these
    from a preset; for now they start neutral and evolve during the adventure)."""
    sc = session.scenario
    if not sc:
        return
    player = next((c for c in sc.characters if c.is_player), None)
    pid = player.id if player else ""
    for c in sc.characters:
        if not c.is_player and c.id not in session.relationships:
            if c.seed_relationship:                      # scenario-authored starting state
                session.relationships[c.id] = R.from_preset(c.seed_relationship, c.id, pid)
            else:
                session.relationships[c.id] = Relationship(character_id=c.id, persona_id=pid)


# ---------------------------------------------------------------------------
# Narrative engine routes
#
# The engine takes its dependencies by injection rather than importing this
# module, so rhapsode/ stays usable by a caller that has never heard of a
# StorySession. See rhapsode/api.py.
# ---------------------------------------------------------------------------
async def _quest_outcome(session, arc, quest, entry) -> None:
    """The engine recorded a quest outcome: tell the story (services/quests.py)."""
    quests.record(session, arc, quest, entry)


engine_router = build_router(EngineDeps(
    load_session=_load_session,
    save_session=_save_session,
    kobold_url=lambda: kobold_settings.base_url,
    store=arc_store,
    on_outcome=_quest_outcome,
))
app.include_router(engine_router)

# RPG campaigns (campaign/, CAMPAIGN_PORT_PLAN.md): the public /api/v1. Single-user today:
# every project is open. jp-parent#14's Bearer check goes in _campaign_tenant.
campaign_jobs = MemoryJobs()


def _campaign_tenant(project_id: str):
    return campaign_stores.tenant(project_id)


async def _campaign_turn_starts() -> None:
    await _yield_memory_jobs()          # Rhapsode's memory work steps aside too


HEALTH_PROBE_S = 2.0       # each half of /api/v1/health waits at most this long


async def _health() -> dict:
    """The store and the text model, for GET /api/v1/health (WHIMSY_FRONTEND_PLAN.md D-3)."""
    async def store() -> bool:
        return await asyncio.wait_for(asyncio.to_thread(campaign_stores.up), HEALTH_PROBE_S)

    async def model() -> dict:
        status = await asyncio.wait_for(kobold_client.check_status(), HEALTH_PROBE_S)
        where = {k: status.get(k, d) for k, d in (("engine", ""), ("where", ""), ("leaves_machine", False))}
        if not status.get("online"):
            return {"online": False, "model": "", "context": None, **where}
        return {"online": True, "model": str(status.get("model") or ""),
                "context": await asyncio.wait_for(kobold_client.context_limit(), HEALTH_PROBE_S), **where}

    up, found = await asyncio.gather(store(), model(), return_exceptions=True)
    return {"store": {"up": up is True},
            "model": found if isinstance(found, dict) else {"online": False, "model": "", "context": None,
                                                            "engine": "", "where": "", "leaves_machine": False}}


_campaign_deps = campaign_api.CampaignDeps(
    tenant=_campaign_tenant, model=lambda: kobold_client, context_tokens=_context_tokens,
    jobs=campaign_jobs, before_turn=_campaign_turn_starts, health=_health)
app.include_router(campaign_api.build_router(_campaign_deps))
app.include_router(campaign_api.health_router(_campaign_deps))
campaign_api.install(app)


def _ensure_default_scenario() -> None:
    default_path = SCENARIOS_DIR / "default-fantasy.json"
    if not default_path.exists():
        sc = Scenario(
            id="default-fantasy",
            name="The Wanderer's Tale",
            description="A classic fantasy adventure in the realm of Eldara.",
            tags=["fantasy", "adventure", "classic"],
            opening_scene=(
                "The crossroads at the edge of Thornwood Forest feel heavier than usual today. "
                "A weathered signpost points in four directions: to the north, the capital city of Valdris; "
                "east, the haunted Ashfen Moors; west, the merchant port of Cresthollow; "
                "south, the road you came from. Somewhere in the forest, a raven calls twice and falls silent."
            ),
        )
        sc.world.name = "Eldara"
        sc.world.description = "A medieval fantasy realm where magic is rare and dangerous, empires crumble, and old gods stir in their ancient tombs."
        sc.world.genre = "fantasy"
        sc.world.tone = "dark and adventurous"
        sc.world.time_period = "Medieval"
        sc.world.lore = "The Sundering War ended three centuries ago but its wounds still fester. Magic-users are mistrusted by common folk. The Iron Throne claims dominion but its reach grows thin at the borders."

        from models.schema import Character, NarratorConfig, GenerationConfig
        sc.characters = [
            Character(
                id="wanderer",
                name="The Wanderer",
                description="A scarred, grey-cloaked traveler with a hidden past and a reputation for solving problems others cannot.",
                personality="Stoic, pragmatic, secretly compassionate. Slow to trust but fiercely loyal once earned.",
                appearance="Weathered face, grey travelling cloak, a scar across the left eye, worn leather boots.",
                role="protagonist",
                speaking_style="Terse and measured. Rarely uses more words than necessary.",
                is_player=True,
            ),
            Character(
                id="lyria",
                name="Lyria",
                description="A young mage apprentice searching for her missing mentor in the ruins of the old magic colleges.",
                personality="Curious, impulsive, brave to the point of recklessness. Genuinely kind.",
                appearance="Red hair cropped short, ink-stained fingers, blue apprentice robes, a cracked crystal pendant.",
                role="supporting",
                speaking_style="Enthusiastic, asks many questions, occasionally slips in arcane terminology.",
                is_player=False,
            ),
        ]
        sc.narrator = NarratorConfig(
            persona="An omniscient storyteller in the tradition of classic dark fantasy novels",
            style="descriptive and cinematic",
            perspective="third",
            voice="Rich, evocative prose that dwells on atmosphere and sensory detail.",
        )
        sc.generation = GenerationConfig(
            max_tokens=400,
            temperature=0.82,
            top_p=0.92,
            top_k=40,
            rep_pen=1.1,
            paragraphs=3,
        )
        default_path.write_text(sc.model_dump_json(indent=2))


# ---------------------------------------------------------------------------
# Routes — frontend
# ---------------------------------------------------------------------------

@app.get("/")
async def index(request: Request):
    return templates.TemplateResponse(request, "index.html")


# ---------------------------------------------------------------------------
# Routes — KoboldCPP
# ---------------------------------------------------------------------------

@app.get("/api/kobold/status")
async def kobold_status():
    return await kobold_client.check_status()


@app.get("/api/kobold/settings")
async def get_kobold_settings():
    return kobold_settings


@app.post("/api/kobold/settings")
async def update_kobold_settings(settings: KoboldSettings):
    global kobold_settings, kobold_client
    await kobold_client.close()
    kobold_settings = settings
    kobold_client = KoboldClient(settings.base_url)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Routes — ComfyUI
# ---------------------------------------------------------------------------

@app.get("/api/comfyui/status")
async def comfyui_status():
    return await comfyui_client.check_status()


@app.get("/api/comfyui/settings")
async def get_comfyui_settings():
    return comfyui_settings


@app.post("/api/comfyui/settings")
async def update_comfyui_settings(settings: ComfyUISettings):
    global comfyui_settings, comfyui_client
    await comfyui_client.close()
    comfyui_settings = settings
    comfyui_client = ComfyUIClient(settings.base_url)
    return {"ok": True}


@app.get("/api/comfyui/checkpoints")
async def list_checkpoints():
    try:
        return await comfyui_client.list_checkpoints()
    except Exception as e:
        raise HTTPException(502, f"Could not reach ComfyUI: {e}")


@app.get("/api/comfyui/samplers")
async def list_samplers():
    try:
        return await comfyui_client.list_samplers()
    except Exception as e:
        raise HTTPException(502, f"Could not reach ComfyUI: {e}")


@app.get("/api/comfyui/styles")
async def list_styles():
    return [{"id": k, "label": v["label"]} for k, v in STYLE_PRESETS.items()]


@app.get("/api/comfyui/checkpoint-defaults")
async def checkpoint_defaults(checkpoint: str = ""):
    return get_checkpoint_defaults(checkpoint)


# ---------------------------------------------------------------------------
# Routes — Sessions
# ---------------------------------------------------------------------------

@app.get("/api/sessions")
async def list_sessions():
    result = []
    for f in sorted(SESSIONS_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            data = json.loads(f.read_text())
            result.append({
                "id": data["id"],
                "name": data.get("name", "Unnamed"),
                "mode": data.get("mode", "story"),
                "created_at": data.get("created_at", ""),
                "updated_at": data.get("updated_at", ""),
            })
        except Exception:
            pass
    return result


@app.post("/api/sessions")
async def create_session(body: dict):
    sess = StorySession(**body)
    _ensure_relationships(sess)   # seed NPC relationships from scenario (session-scoped)
    await _save_session(sess)
    return sess


@app.get("/api/sessions/{session_id}/relationships")
async def get_session_relationships(session_id: str):
    """Per-NPC relationship summaries (stage + axes) for the UI strip."""
    sess = await _load_session(session_id)
    names = {c.id: c.name for c in (sess.scenario.characters if sess.scenario else [])}
    out = []
    for cid, rel in sess.relationships.items():
        s = R.summary(rel)
        s["character_id"] = cid
        s["name"] = names.get(cid, "?")
        out.append(s)
    return out


@app.get("/api/sessions/{session_id}")
async def get_session(session_id: str):
    return await _load_session(session_id)


@app.put("/api/sessions/{session_id}")
async def update_session(session_id: str, body: dict):
    sess = await _load_session(session_id)
    allowed = {"name", "mode", "scenario", "rpg_stats"}
    for k, v in body.items():
        if k in allowed and hasattr(sess, k):
            setattr(sess, k, v)
    await _save_session(sess)
    return sess


@app.delete("/api/sessions/{session_id}")
async def delete_session(session_id: str):
    sessions.pop(session_id, None)
    path = SESSIONS_DIR / f"{session_id}.json"
    if path.exists():
        path.unlink()
    # Arcs are session-scoped: they go with it.
    delete_session_arcs(arc_store, session_id)
    return {"ok": True}


@app.delete("/api/sessions/{session_id}/messages")
async def clear_messages(session_id: str):
    sess = await _load_session(session_id)
    sess.messages = []
    # The summary described the cleared story, and its index pointed past the new end —
    # summarizing would not restart until the new chat outgrew the old one.
    sess.memory.summary = ""
    sess.memory.last_summarized_index = 0
    sess.npc_memory = {}                    # what NPCs remember of the cleared story
    sess.pending_milestones = {}
    await _save_session(sess)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Routes — Scenarios
# ---------------------------------------------------------------------------

@app.get("/api/scenarios")
async def list_scenarios():
    result = []
    for f in SCENARIOS_DIR.glob("*.json"):
        try:
            data = json.loads(f.read_text())
            result.append({
                "id": data["id"],
                "name": data.get("name", "Unnamed"),
                "description": data.get("description", ""),
                "tags": data.get("tags", []),
            })
        except Exception:
            pass
    return result


@app.post("/api/scenarios")
async def create_scenario(scenario: Scenario):
    (SCENARIOS_DIR / f"{scenario.id}.json").write_text(scenario.model_dump_json(indent=2))
    return scenario


@app.get("/api/scenarios/{scenario_id}")
async def get_scenario(scenario_id: str):
    path = SCENARIOS_DIR / f"{scenario_id}.json"
    if not path.exists():
        raise HTTPException(404, "Scenario not found")
    return json.loads(path.read_text())


@app.put("/api/scenarios/{scenario_id}")
async def update_scenario(scenario_id: str, scenario: Scenario):
    scenario.id = scenario_id
    (SCENARIOS_DIR / f"{scenario_id}.json").write_text(scenario.model_dump_json(indent=2))
    return scenario


@app.delete("/api/scenarios/{scenario_id}")
async def delete_scenario(scenario_id: str):
    path = SCENARIOS_DIR / f"{scenario_id}.json"
    if path.exists():
        path.unlink()
    return {"ok": True}


# ---------------------------------------------------------------------------
# Routes — Characters
# ---------------------------------------------------------------------------

@app.get("/api/characters")
async def list_characters():
    result = []
    for f in sorted(CHARACTERS_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime):
        try:
            result.append(json.loads(f.read_text()))
        except Exception:
            pass
    return result


@app.post("/api/characters")
async def create_character(char: Character):
    (CHARACTERS_DIR / f"{char.id}.json").write_text(char.model_dump_json(indent=2))
    return char


@app.get("/api/characters/{char_id}")
async def get_character(char_id: str):
    path = CHARACTERS_DIR / f"{char_id}.json"
    if not path.exists():
        raise HTTPException(404, "Character not found")
    return json.loads(path.read_text())


@app.put("/api/characters/{char_id}")
async def update_character(char_id: str, char: Character):
    char.id = char_id
    (CHARACTERS_DIR / f"{char_id}.json").write_text(char.model_dump_json(indent=2))
    return char


@app.delete("/api/characters/{char_id}")
async def delete_character(char_id: str):
    path = CHARACTERS_DIR / f"{char_id}.json"
    if path.exists():
        path.unlink()
    return {"ok": True}


# ---------------------------------------------------------------------------
# Routes — Pantheon import / update (services/pantheon.py)
#
# Pantheon's companions and personas come in as library characters, and can be added to
# or refreshed in the scenarios and adventures the player picks. A copy keeps a `pantheon`
# link, so "update" rewrites only the fields Pantheon owns.
# ---------------------------------------------------------------------------

def _pantheon_targets() -> list[dict]:
    """Every scenario and adventure, with its characters as plain dicts."""
    out = []
    for f in sorted(SCENARIOS_DIR.glob("*.json")):
        try:
            sc = Scenario(**json.loads(f.read_text()))
        except Exception:
            continue
        out.append({"type": "scenario", "id": sc.id, "name": sc.name,
                    "chars": [c.model_dump() for c in sc.characters], "relationships": {}})
    for f in sorted(SESSIONS_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            sess = sessions.get(f.stem) or StorySession(**json.loads(f.read_text()))
        except Exception:
            continue
        sc = sess.scenario
        out.append({"type": "session", "id": sess.id, "name": sess.name,
                    "scenario": sc.name if sc else "",
                    "chars": [c.model_dump() for c in sc.characters] if sc else [],
                    "relationships": sess.relationships})
    return out


def _linked(chars: list[dict], kind: str, source_id: str) -> dict | None:
    return next((c for c in chars if (c.get("pantheon") or {}).get("kind") == kind
                 and c["pantheon"].get("id") == source_id), None)


def _library_chars() -> list[dict]:
    out = []
    for f in CHARACTERS_DIR.glob("*.json"):
        try:
            out.append(json.loads(f.read_text()))
        except Exception:
            pass
    return out


@app.get("/api/pantheon")
async def pantheon_library():
    """Pantheon's companions/personas/presets, and where each already has a copy here."""
    if not pantheon.available():
        return {"available": False, "items": [], "presets": [], "targets": []}
    lib = pantheon.library()
    library_chars = _library_chars()
    targets = _pantheon_targets()
    items = []
    for kind in ("card", "persona"):
        for sid, src in sorted(lib[kind].items(), key=lambda kv: kv[1].get("name", "").lower()):
            def status(char, seed=True):
                link = char.get("pantheon") or {}
                fields = pantheon.mapped(kind, src, lib["preset"].get(link.get("preset_id", "")))
                return pantheon.state(char, fields, seed=seed)
            local = _linked(library_chars, kind, sid)
            copies = {}
            for t in targets:
                c = _linked(t["chars"], kind, sid)
                if c:
                    copies[f"{t['type']}:{t['id']}"] = status(c, seed=c["id"] not in t["relationships"])
            items.append({
                "kind": kind, "id": sid, "name": src.get("name", ""),
                "subtitle": (src.get("title") if kind == "persona" else src.get("chat_mode", "")) or "",
                "preset_ids": [p["id"] for p in lib["preset"].values() if p.get("character_id") == sid],
                "library": ({"id": local["id"], "preset_id": local["pantheon"].get("preset_id", ""),
                             **status(local)} if local else None),
                "copies": copies,
            })
    presets = [{"id": p["id"], "name": p.get("name", ""), "description": p.get("description", ""),
                "character_id": p.get("character_id", "")} for p in lib["preset"].values()]
    return {"available": True, "items": items, "presets": sorted(presets, key=lambda p: p["name"].lower()),
            "targets": [{"type": t["type"], "id": t["id"], "name": t["name"],
                         "scenario": t.get("scenario", ""),
                         "player": next((c["name"] for c in t["chars"] if c.get("is_player")), "")}
                        for t in targets]}


@app.post("/api/pantheon/sync")
async def pantheon_sync(body: dict):
    """Import or update the chosen Pantheon items in the library and the chosen targets.

    body: {"items": [{"kind", "id", "preset_id"}], "targets": [{"type", "id"}]}
    A copy that exists is updated; a missing one is added (a persona only where the
    scenario has no player yet). In an adventure under way the starting relationship
    is left alone once the relationship exists — it only seeds a new one.
    """
    if not pantheon.available():
        raise HTTPException(404, "Pantheon library not mounted")
    lib = pantheon.library()
    picks = []
    for it in body.get("items") or []:
        kind, sid = it.get("kind"), it.get("id")
        src = lib.get(kind, {}).get(sid) if kind in pantheon.KINDS else None
        if not src:
            raise HTTPException(404, f"Pantheon {kind} '{sid}' not found")
        preset_id = it.get("preset_id") or ""
        if preset_id and preset_id not in lib["preset"]:
            raise HTTPException(404, f"Pantheon preset '{preset_id}' not found")
        picks.append((kind, sid, preset_id, pantheon.mapped(kind, src, lib["preset"].get(preset_id))))

    report = {"library": [], "targets": [], "skipped": []}

    def sync_into(chars: list[dict], kind, sid, preset_id, fields, *, seed_for=lambda c: True):
        """Update the linked copy in `chars`, or append a new one. Returns the verb or None."""
        c = _linked(chars, kind, sid)
        if c:
            pantheon.apply(c, kind, sid, preset_id, fields, seed=seed_for(c))
            return "updated"
        if kind == "persona" and any(x.get("is_player") for x in chars):
            return None
        chars.append(pantheon.new_character(kind, sid, preset_id, fields))
        return "added"

    # the library: one copy per Pantheon item
    for kind, sid, preset_id, fields in picks:
        chars = _library_chars()
        c = _linked(chars, kind, sid)
        char = (pantheon.apply(c, kind, sid, preset_id, fields) if c
                else pantheon.new_character(kind, sid, preset_id, fields))
        model = Character(**char)
        (CHARACTERS_DIR / f"{model.id}.json").write_text(model.model_dump_json(indent=2))
        report["library"].append({"name": model.name, "action": "updated" if c else "imported"})

    for t in body.get("targets") or []:
        ttype, tid = t.get("type"), str(t.get("id") or "")
        if ttype == "scenario":
            path = SCENARIOS_DIR / f"{tid}.json"
            if not path.exists() or path.parent != SCENARIOS_DIR:
                continue
            sc = Scenario(**json.loads(path.read_text()))
            chars = [c.model_dump() for c in sc.characters]
            done = []
            for kind, sid, preset_id, fields in picks:
                verb = sync_into(chars, kind, sid, preset_id, fields)
                (done if verb else report["skipped"]).append(
                    {"name": fields["name"], "action": verb} if verb else
                    {"name": fields["name"], "where": sc.name, "why": "already has a player"})
            sc.characters = [Character(**c) for c in chars]
            path.write_text(sc.model_dump_json(indent=2))
            report["targets"].append({"type": "scenario", "name": sc.name, "changes": done})
        elif ttype == "session":
            try:
                sess = await _load_session(tid)
            except HTTPException:
                continue
            if not sess.scenario:
                continue
            chars = [c.model_dump() for c in sess.scenario.characters]
            done = []
            for kind, sid, preset_id, fields in picks:
                verb = sync_into(chars, kind, sid, preset_id, fields,
                                 seed_for=lambda c: c["id"] not in sess.relationships)
                (done if verb else report["skipped"]).append(
                    {"name": fields["name"], "action": verb} if verb else
                    {"name": fields["name"], "where": sess.name, "why": "already has a player"})
            # on the cached session: a turn in flight holds this same object and saves it after
            sess.scenario.characters = [Character(**c) for c in chars]
            await _save_session(sess)
            report["targets"].append({"type": "session", "name": sess.name, "changes": done})
    return report


# ---------------------------------------------------------------------------
# Routes — Generation
# ---------------------------------------------------------------------------

@app.post("/api/generate")
async def generate(req: GenerateRequest):
    sess = await _load_session(req.session_id)
    await _yield_memory_jobs()

    # Add player input as a message before generating
    if req.input_text.strip():
        player_msg = Message(role="player", content=req.input_text.strip())
        sess.messages.append(player_msg)

    _ensure_relationships(sess)   # session-scoped relationships for NPCs (Phase 2)

    sc = sess.scenario
    gen = sc.generation if sc else None

    # Token budget scales with requested paragraph count so responses always
    # complete naturally. ~400 tokens per paragraph + 200 overhead is generous
    # enough for rich prose; the continuation loop in kobold.py handles any overflow.
    _paragraphs = gen.paragraphs if gen else 2
    if sess.mode == StoryMode.CHAT:
        _paragraphs = min(_paragraphs, 2)
    _max_tokens = _paragraphs * 400 + 200

    # Fit the prompt to the window: oldest history turns go first, never the system turn
    # (muninn.context). History was capped by message count only, and long replies
    # pushed a full window past the backend's limit.
    window = await _context_tokens()
    trimmed: list = []
    messages = build_messages(
        sess, req.input_text.strip(), req.action_type, context_tokens=window,
        reserve=context.reply_reserve(_max_tokens, continue_rounds=KoboldClient.CONTINUE_ROUNDS),
        trimmed=trimmed)
    if trimmed and trimmed[0]:
        print(f"[context] dropped {trimmed[0]} oldest turn(s) of session {sess.id[:8]} "
              f"to fit {window} tokens", flush=True)
    # A milestone beat is used once, in the prompt of the first turn its NPC is on scene.
    if sess.pending_milestones and sc:
        for cid in active_npc_ids(sess, sc):
            sess.pending_milestones.pop(cid, None)

    params: dict = {
        "max_tokens": _max_tokens,
        "temperature": gen.temperature if gen else kobold_settings.temperature,
        "top_p": gen.top_p if gen else kobold_settings.top_p,
        # KoboldCPP-specific extensions honoured even via the OpenAI-compatible endpoint
        "top_k": gen.top_k if gen else kobold_settings.top_k,
        "rep_pen": gen.rep_pen if gen else kobold_settings.rep_pen,
        "rep_pen_range": kobold_settings.rep_pen_range,
        **_dry_params(),
    }

    # Stop sequences: only natural ones (prevent model writing the player's lines)
    stop_seqs = list(gen.stop_sequences) if gen and gen.stop_sequences else []
    if sc:
        player = next((c for c in sc.characters if c.is_player), None)
        if player:
            for pat in (f"\n{player.name}:", f"{player.name}:"):
                if pat not in stop_seqs:
                    stop_seqs.append(pat)
    if stop_seqs:
        params["stop"] = stop_seqs

    # Determine narrator role label for chat mode
    if sess.mode == StoryMode.CHAT and sc:
        chat_char = next((c for c in sc.characters if not c.is_player), None)
        narrator_role = f"character:{chat_char.name}" if chat_char else "narrator"
    else:
        narrator_role = "narrator"

    async def stream_response():
        full_text = ""
        try:
            async for token in kobold_client.chat_generate_stream(messages, params):
                full_text += token
                yield f"data: {json.dumps({'token': token})}\n\n"
        except Exception as e:
            yield f"data: {json.dumps({'error': str(e)})}\n\n"
            return

        text = full_text.strip()
        if not text:
            yield f"data: {json.dumps({'error': 'No text generated'})}\n\n"
            return

        # Parse RPG stat changes if in RPG mode
        rpg_deltas: dict = {}
        if sess.mode == StoryMode.RPG and sess.rpg_stats:
            rpg_deltas = _parse_rpg_deltas(text)
            if rpg_deltas:
                _apply_rpg_deltas(sess.rpg_stats, rpg_deltas)

        # Evolve session-scoped relationships from this turn's emotional read.
        rel_summ: dict = {}
        milestone_notes: list[str] = []
        if sess.scenario and sess.relationships:
            try:
                # One read per NPC the reply is about, for how they feel toward the
                # player; NPCs not in the reply don't move (emotions.read_npcs).
                reads = await emotions.read_npcs(kobold_client, sess, text)
                names = {c.id: c.name for c in sess.scenario.characters}
                who = prompt_builder.persona_name(sess, sess.scenario)
                for cid, emo in reads.items():
                    rel = sess.relationships.get(cid)
                    if not rel:
                        continue
                    before = episodic.axes(rel)
                    fired = []
                    power = rel.power_dynamic if rel.power_dynamic is not None else 0.0
                    social = rel.social_acceptance if rel.social_acceptance is not None else 50.0
                    R.update(rel, emo, power, social)
                    # Milestones: the first crossing of a stage or physical rung shows a
                    # notice now and queues a one-time beat for the NPC's next scene;
                    # recorded on the relationship so it never fires twice.
                    sub = lambda s: s.replace("{char}", names.get(cid, "?")).replace("{user}", who)
                    for m in R.newly_reached(rel):
                        rel.milestones.append(m["id"])
                        fired.append(m["id"])
                        milestone_notes.append(sub(m["toast"]))
                        sess.pending_milestones[cid] = (
                            sess.pending_milestones.get(cid, "") + " " + sub(m["beat"])).strip()
                    # A turn that moved the relationship sharply, or crossed a milestone,
                    # is kept as a moment: what the player said and the reply's line
                    # about this NPC. It is the "why" behind the numbers.
                    mem = sess.npc_memory.get(cid) or episodic.PersonMemory()
                    if episodic.record_moment(
                            mem, before, rel, emotion=emo, said=req.input_text.strip(),
                            reply=text, name=names.get(cid, ""), at=len(sess.messages),
                            milestone=",".join(fired)):
                        sess.npc_memory[cid] = mem
                    rel_summ[cid] = R.summary(rel)
            except Exception:
                rel_summ = {}

        ai_msg = Message(role=narrator_role, content=text)
        sess.messages.append(ai_msg)
        # Saved now; the summary (a model call of its own) runs after `done` in a
        # background job. Run before `done`, it kept the reply "busy" after the text was
        # on screen, and a stream cut in that window (closed tab, aborted fetch)
        # cancelled the save and lost a reply the player had already read.
        await _save_session(sess)
        _spawn_memory_job(sess.id)

        done_payload: dict = {"done": True, "message_id": ai_msg.id}
        if rpg_deltas:
            done_payload["rpg_deltas"] = rpg_deltas
            done_payload["rpg_stats"] = sess.rpg_stats.model_dump()
        if rel_summ:
            done_payload["relationships"] = rel_summ
        if milestone_notes:
            done_payload["milestones"] = milestone_notes
        yield f"data: {json.dumps(done_payload)}\n\n"

    return StreamingResponse(
        stream_response(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------------------------------------------------------------------------
# Events and "Write for me" (services/prompt_builder.py, build_event_messages /
# build_draft_messages). An Event is a neutral scene event saved as role "event"; the
# next generate reacts to it. A draft is the player's next input for the box — never
# saved. Neither touches relationships or RPG stats.
# ---------------------------------------------------------------------------

def _dry_params() -> dict:
    """The DRY sampler settings sent with every story generation (KoboldSettings.dry_*)."""
    s = kobold_settings
    return {"dry_multiplier": s.dry_multiplier, "dry_base": s.dry_base,
            "dry_allowed_length": s.dry_allowed_length, "dry_penalty_last_n": s.dry_penalty_last_n}


def _scene_params(sess: StorySession, max_tokens: int, stop: list[str]) -> dict:
    gen = sess.scenario.generation if sess.scenario else None
    return {
        "max_tokens": max_tokens,
        "temperature": gen.temperature if gen else kobold_settings.temperature,
        "top_p": gen.top_p if gen else kobold_settings.top_p,
        "top_k": gen.top_k if gen else kobold_settings.top_k,
        "rep_pen": gen.rep_pen if gen else kobold_settings.rep_pen,
        "rep_pen_range": kobold_settings.rep_pen_range,
        **_dry_params(),
        "stop": stop,
    }


def _name_stops(sess: StorySession) -> list[str]:
    names = [c.name for c in sess.scenario.characters] if sess.scenario else []
    names.append(prompt_builder.persona_name(sess, sess.scenario))
    # One paragraph: past a blank line the piece runs on into the characters' side.
    return ["\n\n"] + [f"\n{n}:" for n in dict.fromkeys(names) if n]


async def _sse_tokens(messages: list, params: dict, acc: list):
    acc.append("")
    async for tok in kobold_client.chat_generate_stream(messages, params):
        acc[0] += tok
        yield f"data: {json.dumps({'token': tok})}\n\n"


@app.post("/api/event")
async def scene_event(req: SceneRequest):
    sess = await _load_session(req.session_id)
    await _yield_memory_jobs()
    messages = prompt_builder.build_event_messages(sess, req.direction)
    params = _scene_params(sess, 220, _name_stops(sess))

    async def stream():
        acc: list = []
        try:
            async for ev in _sse_tokens(messages, params, acc):
                yield ev
        except Exception as e:
            yield f"data: {json.dumps({'error': str(e)})}\n\n"
            return
        text = prompt_builder.clean_piece(acc[0], ["Event", "Narrator", "Narration"])
        if not text:
            yield f"data: {json.dumps({'error': 'the event came up empty — try again'})}\n\n"
            return
        live = _session_live(sess.id)
        if live is None:
            yield f"data: {json.dumps({'error': 'that session no longer exists'})}\n\n"
            return
        msg = Message(role="event", content=text)
        live.messages.append(msg)
        await _save_session(live)
        _spawn_memory_job(live.id)
        yield f"data: {json.dumps({'done': True, 'message_id': msg.id})}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/draft")
async def draft_input(req: SceneRequest):
    """The player's next input, written for the box. Nothing is saved."""
    sess = await _load_session(req.session_id)
    await _yield_memory_jobs()
    messages = prompt_builder.build_draft_messages(sess, req.direction)
    params = _scene_params(sess, 200, _name_stops(sess))
    player = prompt_builder.persona_name(sess, sess.scenario)

    async def stream():
        acc: list = []
        try:
            async for ev in _sse_tokens(messages, params, acc):
                yield ev
        except Exception as e:
            yield f"data: {json.dumps({'error': str(e)})}\n\n"
            return
        text = prompt_builder.clean_piece(acc[0], [player, "The player"])
        yield f"data: {json.dumps({'done': True, 'text': text})}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/generate/image")
async def generate_image(req: ImageRequest):
    # Merge request fields with saved settings (request overrides settings)
    checkpoint = req.checkpoint or comfyui_settings.checkpoint
    if not checkpoint:
        # Auto-pick first available checkpoint
        try:
            available = await comfyui_client.list_checkpoints()
            if not available:
                raise HTTPException(500, "No checkpoints found in ComfyUI")
            checkpoint = available[0]
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(502, f"Cannot reach ComfyUI: {e}")

    try:
        image_b64 = await comfyui_client.generate(
            positive=req.prompt,
            negative=req.negative_prompt or comfyui_settings.negative_prompt,
            checkpoint=checkpoint,
            style=req.style or comfyui_settings.style,
            width=req.width or comfyui_settings.width,
            height=req.height or comfyui_settings.height,
            steps=req.steps or comfyui_settings.steps,
            cfg=req.cfg_scale or comfyui_settings.cfg_scale,
            sampler=req.sampler or comfyui_settings.sampler,
            scheduler=req.scheduler or comfyui_settings.scheduler,
            seed=req.seed,
        )
    except TimeoutError as e:
        raise HTTPException(504, str(e))
    except Exception as e:
        raise HTTPException(500, f"ComfyUI generation failed: {e}")

    # Attach image to a specific message, or the last message if only session_id given
    if req.session_id:
        try:
            sess = await _load_session(req.session_id)
            if req.target_message_id:
                msg = next((m for m in sess.messages if m.id == req.target_message_id), None)
                if msg:
                    msg.image = image_b64
                    await _save_session(sess)
            elif sess.messages:
                sess.messages[-1].image = image_b64
                await _save_session(sess)
        except Exception:
            pass

    return {"image": image_b64, "checkpoint": checkpoint}


@app.delete("/api/sessions/{session_id}/messages/{message_id}/image")
async def delete_message_image(session_id: str, message_id: str):
    sess = await _load_session(session_id)
    msg = next((m for m in sess.messages if m.id == message_id), None)
    if not msg:
        raise HTTPException(404, "Message not found")
    msg.image = None
    await _save_session(sess)
    return {"ok": True}


# ---------------------------------------------------------------------------
# RPG stat delta helpers
# ---------------------------------------------------------------------------

_DELTA_RE = re.compile(
    r'\[(HP|GOLD|XP|EXP|GAINED|LOST|SKILL|QUEST):\s*([^\]]+)\]',
    re.IGNORECASE,
)


def _parse_rpg_deltas(text: str) -> dict:
    deltas: dict = {}
    for m in _DELTA_RE.finditer(text):
        key = m.group(1).upper()
        val = m.group(2).strip()
        deltas[key] = val
    return deltas


def _apply_rpg_deltas(stats: RPGStats, deltas: dict) -> None:
    for key, val in deltas.items():
        try:
            if key == "HP":
                n = int(val)
                stats.hp = max(0, min(stats.max_hp, stats.hp + n))
            elif key == "GOLD":
                n = int(val)
                stats.gold = max(0, stats.gold + n)
            elif key in ("XP", "EXP"):
                n = int(val)
                stats.experience += n
                if stats.experience >= stats.level * 100:
                    stats.experience -= stats.level * 100
                    stats.level += 1
            elif key == "GAINED":
                if val not in stats.inventory:
                    stats.inventory.append(val)
            elif key == "LOST":
                stats.inventory = [i for i in stats.inventory if i.lower() != val.lower()]
            elif key == "SKILL":
                if val not in stats.skills:
                    stats.skills.append(val)
            elif key == "QUEST":
                if val not in stats.quests:
                    stats.quests.append(val)
        except (ValueError, TypeError):
            pass
