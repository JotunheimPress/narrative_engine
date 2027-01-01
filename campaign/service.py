"""Campaign operations over a Tenant's ports: start a campaign, play a turn, change its cast,
start a new scene. Ported from Whimsy's main.py handlers (create_campaign, campaign_turn,
preview_campaign_turn, change_cast, change_scene, _campaign_parts). Each one loads, changes a copy of the state with campaign/cast.py, and
commits the change as an event at the revision the caller saw.

Errors are campaign/ports.py's: NotFound, Refused, RevisionClash. The /api/v1 routes
(port phase 5) turn them into 404, 400 and 409.
"""
from __future__ import annotations

import asyncio
import dataclasses
import logging
import re
import time
from dataclasses import dataclass
from typing import AsyncIterator, Callable, Dict, Iterator, List, Optional

from pydantic import ValidationError

from campaign import assist as assist_mod
from campaign import cast as cast_mod
from campaign import calendar, guard, knowledge, layers, minors, narrator
from campaign import memory as memory_mod
from campaign import recall as recall_mod
from campaign import scene_habits, scene_limits, secrets_check
from campaign import state as state_mod
from campaign import story as story_mod
from campaign import timeline as timeline_mod
from campaign.models import (Campaign, CampaignOptions, CharacterKnowledge, CampaignOptionsRequest, CastChange, CastMember, Draft, DraftChange, DriftRequest, Event, EventMark, EventMarkRequest, MoveRequest, PlayerCharacter, Scenario, SceneChange,
                             Template, World, WorldState)
from campaign.ports import DRAFT_OPEN, Model, NotFound, Refused, RevisionClash, StoreUnavailable, Tenant
from campaign.start import initial_state

log = logging.getLogger(__name__)


def now() -> str:
    """The timestamp the models use for created_at / updated_at."""
    from campaign.models import _now
    return _now()


OPENING_EVENTS = {"narrator": "narration", "char": "narration", "note_user": "note", "note_ai": "setup"}


def macros(text: str, player_name: str) -> str:
    """{{user}} is the player character; {{char}} means nobody in particular in a campaign."""
    text = re.sub(r"\{\{char\}\}", "", text or "", flags=re.I)
    return re.sub(r"\{\{user\}\}", player_name, text, flags=re.I)


@dataclass
class Parts:
    campaign: Campaign
    state: WorldState
    world: World
    player: PlayerCharacter
    scenario: Optional[Scenario]
    templates: Dict[str, Template]       # by template id: the world's cast and every linked one
    players: Dict[str, PlayerCharacter] = dataclasses.field(default_factory=dict)   # every one, first is `player`
    members: Dict[str, str] = dataclasses.field(default_factory=dict)   # player id -> their member's id (#6)

    def pcs(self) -> List[PlayerCharacter]:
        """Every player character as the engine sees them: with their member's id (a branch's copy plays the
        original's member, `Campaign.played_by`)."""
        out = []
        for pid, pc in self.players.items():
            mid = self.members.get(pid, pid)
            out.append(pc if mid == pc.id else pc.model_copy(update={"id": mid}))
        return out


PLAYERS_MAX = 8                          # SEVERAL_PLAYERS_PLAN.md D-4


def names_and(names: List[str]) -> str:
    """"Ana", "Ana and Bo", "Ana, Bo and Cy"."""
    names = [n for n in names if n]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1] if names else ""


def load(tenant: Tenant, campaign_id: str) -> Parts:
    """A campaign and everything its turns read. The state is a loaded copy: changes to it
    are stored only by a commit."""
    camp = tenant.campaigns.load_campaign(campaign_id)
    state = tenant.campaigns.load_state(campaign_id) if camp else None
    if camp is None or state is None:
        raise NotFound("campaign not found")
    cat = tenant.catalog
    world = cat.worlds.get(camp.world_id)
    if world is None:
        raise NotFound("this campaign's world was deleted")
    player = cat.players.get(camp.player_id)
    if player is None:
        raise NotFound("this campaign's player character was deleted")
    players = {player.id: player}
    knowledge.upgrade(state)                               # a state from before #7 (D-9)
    first = state.player()
    members = {player.id: first.id if first is not None else player.id}
    for pid in camp.player_ids[1:]:
        m = state.player_member(member_of(camp, state, pid))
        if m is None or m.status != "active":
            continue                                       # left the campaign
        other = cat.players.get(pid)
        if other is None:
            raise NotFound("a player character in this campaign was deleted")
        m.display_name = other.name or m.display_name
        players[pid], members[pid] = other, m.id
    scenario = cat.scenarios.get(camp.scenario_id) if camp.scenario_id else None
    there = _people_of(world, scenario)
    world = layers.composed(tenant, world, scenario)
    plays = _plays(state, players, members, there)
    world = layers.without_played(world, plays.values())
    templates = {}
    for tid in dict.fromkeys(world.cast + [m.template_id for m in state.cast.values() if m.template_id]):
        t = cat.templates.get(tid)
        if t is not None:
            templates[tid] = t
    me = state.player()
    if me is not None:
        me.display_name = player.name or me.display_name      # the name follows the player character
    for mid, pc in plays.items():
        if pc.template_id in templates:
            cast_mod.play(state.cast[mid], templates[pc.template_id])
    cast_mod.fill_relations(state, templates, player)
    return Parts(camp, state, world, player, scenario, templates, players, members)


PLAYED = "someone already plays them"


def _people_of(world: World, scenario: Optional[Scenario]) -> set:
    """The template ids that belong to this world or story, one the story leaves out included."""
    return {*world.cast, *((*scenario.members, *scenario.cast) if scenario is not None else ())}


def _plays(state: WorldState, players: Dict[str, PlayerCharacter], members: Dict[str, str],
           there: set) -> Dict[str, PlayerCharacter]:
    """Member id -> player character, for those who play the template they were made from (PLAY_AS_CAST_PLAN.md).
    It follows from the player character on every load: their member's `template_id` is set again here, or cleared.
    A template from elsewhere changes nothing, and neither does one who is in the cast as themselves."""
    out: Dict[str, PlayerCharacter] = {}
    for pid, pc in players.items():
        m = state.cast.get(members[pid])
        if m is None or m.role != "player":
            continue
        was, m.template_id = m.template_id, ""
        same = [x for x in state.cast.values() if pc.template_id and x.id != m.id and x.template_id == pc.template_id]
        if not pc.template_id or pc.template_id not in there | {was} or any(
                x.role != "player" or x.id in out for x in same):
            continue
        for x in same:                                     # a player who left, or whose turn below comes to nothing
            x.template_id = ""
        m.template_id = pc.template_id
        out[m.id] = pc
    return out


def member_of(camp: Campaign, state: WorldState, player_id: str) -> str:
    """The member id a player character plays (#6): the first one's member, or the member `played_by` gives
    them, else their own id."""
    if player_id == camp.player_id:
        first = state.player()
        return first.id if first is not None else player_id
    return next((mid for mid, pid in camp.played_by.items() if pid == player_id), player_id)


def _player_member(pc: PlayerCharacter) -> CastMember:
    return CastMember(id=pc.id, display_name=pc.name or "Player", player_id=pc.id, tier="core", role="player",
                      presence="present")


def _played(cat, pcs: List[PlayerCharacter], there: set) -> Dict[str, tuple]:
    """Player id -> (their member, the template they play), for a campaign that starts."""
    out: Dict[str, tuple] = {}
    for pc in pcs:
        t = cat.templates.get(pc.template_id) if pc.template_id in there else None
        if t is None:
            continue
        if any(t.id == x.id for _, x in out.values()):
            raise Refused(PLAYED)
        m = _player_member(pc)
        cast_mod.play(m, t)
        out[pc.id] = (m, t)
    return out


def _opening_core(state: WorldState, template_id: str, templates: Dict[str, Template]) -> str:
    """Make the scenario's core AI (a template id) the opening scene's, when they start in it.
    Returns why not, or ""."""
    if not template_id:
        return ""
    mid = next((m.id for m in state.cast.values() if m.template_id == template_id), "")
    name = templates[template_id].name if template_id in templates else template_id
    if not mid or state.cast[mid].presence != "present":
        return f"{name} can only be the core AI if they're in the opening scene: left out."
    try:
        cast_mod.change(state, mid, "promote", tier="core", reason="core AI for the opening scene")
    except cast_mod.CastError as exc:
        return f"{name} can't be the core AI: {exc}"
    return ""


def scenario_copy(scenario: Scenario, templates: Dict[str, Template]) -> dict:
    """The scenario as a campaign started from it (CAMPAIGN_SCENARIO_PLAN.md S-1): kept in
    `campaign_created`, with its cast's names as they were, so a template deleted since still has one."""
    return {"copy": scenario.model_dump(mode="json"),
            "names": {t: templates[t].name for t in scenario.members if t in templates}}


_NOT_CONTENT = ("id", "project_id", "created_at", "updated_at", "pack", "schema_version")


def _as_now(d: dict) -> dict:
    """A scenario dump as today's `Scenario` writes it, so a field added or a validator changed since a copy was
    kept doesn't read as an edit; a copy today's model refuses is compared as it is."""
    try:
        return Scenario.model_validate(d).model_dump(mode="json")
    except ValidationError:
        return d


def scenario_view(tenant: Tenant, campaign_id: str, secrets: bool = False) -> dict:
    """The scenario a campaign started from, and the one it names now (S-2). `changed` compares
    content (D-4); a campaign from before S-1 has no copy (D-5)."""
    camp = tenant.campaigns.load_campaign(campaign_id)
    if camp is None:
        raise NotFound("campaign not found")
    # The one it moved to since, if it did (WORLD_ERAS_PLAN.md S-8).
    created = next((e for e in reversed(tenant.campaigns.read_timeline(campaign_id))
                    if e.type in ("campaign_created", "campaign_moved")), None)
    from campaign.export import kept_scenario, scenario_player_view
    kept = kept_scenario(created.payload.get("scenario")) if created is not None else None
    live = tenant.catalog.scenarios.get(camp.scenario_id) if camp.scenario_id else None
    if kept and secrets:
        started = {**kept["copy"], "names": kept["names"], "setup_hidden": 0, "lore_hidden": 0}
    else:
        started = scenario_player_view(kept) if kept else None
    content = lambda d: {k: v for k, v in d.items() if k not in _NOT_CONTENT}   # noqa: E731
    return {"started_from": started,
            "current": ({"id": live.id, "name": live.name, "updated_at": live.updated_at} if live else None),
            "changed": bool(kept and live and content(_as_now(kept["copy"])) != content(_as_now(live.model_dump(mode="json")))),
            "deleted": bool(camp.scenario_id and live is None),
            "secrets_included": bool(secrets)}


def start(tenant: Tenant, world_id: str, player_id: str, scenario_id: str = "", name: str = "",
          player_ids: Optional[List[str]] = None) -> Parts:
    """A new campaign at revision 1: the scenario's starting state and cast, and its opening
    scene as the first events. `player_ids` may add more player characters after `player_id` (#6); the
    scenario's notes toward the player go to the first (SEVERAL_PLAYERS_PLAN.md D-15)."""
    cat = tenant.catalog
    world = cat.worlds.get(world_id)
    if world is None:
        raise NotFound("world not found")
    if world.kind == "setting":
        raise Refused("a setting isn't played in: pick one of its worlds")
    ids = list(dict.fromkeys(x for x in [player_id, *(player_ids or [])] if x))
    if not ids:
        raise Refused("say which player character plays")
    if len(ids) > PLAYERS_MAX:
        raise Refused(f"a campaign has at most {PLAYERS_MAX} players")
    pcs = [cat.players.get(x) for x in ids]
    if any(pc is None for pc in pcs):
        raise NotFound("player character not found")
    player = pcs[0]
    scenario = None
    if scenario_id:
        scenario = cat.scenarios.get(scenario_id)
        if scenario is None:
            raise NotFound("scenario not found")
        if scenario.world_id != world.id:
            raise Refused("that scenario belongs to another world")
    there = _people_of(world, scenario)
    world = layers.composed(tenant, world, scenario)
    try:
        state, begin = initial_state(scenario)
    except ValidationError as exc:
        raise Refused(f"the scenario's starting state doesn't load: {exc.errors()[0]['msg']}")
    if on := state.on or (scenario.starts_on if scenario else "") or world.starts:
        state.on, state.date = on, calendar.time_of(state.date, on)
        timeline_mod.settle(state, world.timeline)
    played = _played(cat, pcs, there | set(begin["present"]))
    who = {t.id: mid for mid, (_, t) in played.items()}      # template id -> the player who is them
    world = layers.without_played(world, [pc for pc in pcs if pc.id in played])
    begin["present"] = [t for t in begin["present"] if t not in who]
    if begin.get("core_ai", "") in who:
        begin["core_ai"] = ""
    for k in state.knowledge:
        k.character_id, k.revealed_to = who.get(k.character_id, k.character_id), [who.get(x, x) for x in k.revealed_to]
    others = scenario and scenario.model_copy(update={"members": [t for t in scenario.members if t not in who],
                                                      "cast": [t for t in scenario.cast if t not in who]})
    wanted = dict.fromkeys(world.cast + (others.members if others else []) + begin["present"])
    templates = {t: tpl for t in wanted if (tpl := cat.templates.get(t)) is not None}
    for pc in pcs[1:]:
        if pc.id in templates:
            raise Refused(f"{pc.name or pc.id} can't play: the id is already in the cast")
    state.cast, state.edges = cast_mod.build(player, world, others, templates, begin, played)
    for pc in pcs[1:]:
        state.cast.setdefault(pc.id, _player_member(pc))
    core_note = _opening_core(state, begin.get("core_ai", ""), templates)
    camp = Campaign(name=(name or "").strip()[:120] or world.name + (f": {scenario.name}" if scenario else ""),
                    project_id=tenant.project_id, world_id=world.id,
                    scenario_id=scenario.id if scenario else "", player_id=player.id, player_ids=ids)
    events = [Event(type="campaign_created", source="system",
                    payload={"world_id": world.id, "scenario_id": camp.scenario_id, "player_id": player.id,
                             **({"player_ids": ids} if len(ids) > 1 else {}),
                             **({"core_ai_note": core_note} if core_note else {}),
                             **({"scenario": scenario_copy(scenario, {**templates, **{t.id: t for _, t in played.values()}})}
                                if scenario else {})})]
    for line in (scenario.opening if scenario else []):
        text = macros(line.text, names_and([pc.name or "Player" for pc in pcs])).strip()
        if text:
            events.append(Event(type=OPENING_EVENTS[line.kind], source="system", payload={"text": text},
                                provenance={"opening": True}))
    tenant.campaigns.create(camp, state, events)
    return load(tenant, camp.id)


def _tell(tenant: Tenant, campaign_id: str, p: Parts, state: WorldState, m: CastMember, req: CastChange,
          ev: Event, revision: int) -> dict:
    """The GM tells a player character a fact (#7): they know it from now on, as if found out in play. Anyone
    still in the campaign can be let in on a shared secret (SHARED_SECRETS_PLAN.md D-9)."""
    scene = narrator.CampaignScene(world=p.world, player=p.player, state=state, templates=p.templates,
                                   events=[], player_input="", scenario=p.scenario)
    entry = next((e for e in narrator.all_lore(scene) if e.id == req.fact_id), None) or \
        next((e for e in narrator.all_lore(scene, whole_cast=True) if e.guarded and e.id == req.fact_id), None)
    if m.status != "active" or (m.role != "player" and not (entry is not None and entry.guarded)):
        raise Refused("only a player character still in the campaign can be told a fact")
    if entry is None or not req.fact_id:
        raise NotFound("no such fact in this world")
    if any(k.character_id == m.id and k.fact_id == entry.id for k in state.knowledge) or (
            m.role != "player" and m.id in knowledge.knowers(entry, state, narrator.member_templates(scene))):
        raise Refused(f"{m.display_name} already knows it")
    state.knowledge.append(CharacterKnowledge(character_id=m.id, fact_id=entry.id, event_id=ev.id))
    ev.payload = {"member_id": m.id, "action": "tell", "fact_id": entry.id, "name": m.display_name}
    state = tenant.campaigns.commit(campaign_id, [ev], state, revision)
    return {"member": state.cast[m.id].model_dump(), "revision": state.state_revision, "template_id": ""}


def change_cast(tenant: Tenant, campaign_id: str, member_id: str, req: CastChange) -> dict:
    """Promote, demote, archive, pin, set presence, link a template, rename, note or merge a
    cast member. The caller's own call: nothing here comes from the model. The member keeps
    its id; the change is an event and goes into the member's history.

    Promoting to side with `create_template` makes a template from what the campaign knows
    about them, through the Catalog. That is the seam where npc_maker's "template from
    instance" goes (narrative_engine#5). It is saved only after the commit succeeds."""
    p = load(tenant, campaign_id)
    revision = p.state.state_revision if req.revision is None else req.revision
    state = p.state.model_copy(deep=True)
    m = state.cast.get(member_id)
    if m is None:
        raise NotFound("that character isn't in this campaign")
    ev = Event(type="cast_changed", source="player", participants=[member_id])
    if req.action == "tell":
        return _tell(tenant, campaign_id, p, state, m, req, ev, revision)
    if req.action == "merge":
        try:
            step = cast_mod.merge(state, member_id, req.into, event_id=ev.id)
        except cast_mod.CastError as exc:
            raise Refused(str(exc))
        ev.participants = [req.into]
        ev.payload = {"member_id": member_id, "action": "merge", "into": req.into,
                      "name": m.display_name, "from_tier": m.tier, "to_tier": step.to_tier}
        state = tenant.campaigns.commit(campaign_id, [ev], state, revision)
        into = state.cast[req.into]
        return {"member": into.model_dump(), "revision": state.state_revision, "template_id": into.template_id}
    template_id, new = req.template_id, None
    if template_id and tenant.catalog.templates.get(template_id) is None:
        raise NotFound("template not found")
    if template_id and any(x.role == "player" and x.status == "active" and x.template_id == template_id
                           for x in state.cast.values()):
        raise Refused(PLAYED)
    if req.create_template:
        if m.template_id:
            raise Refused(f"{m.display_name} already has a template")
        new = Template(project_id=tenant.project_id, name=m.display_name, description=m.profile,
                       aliases=list(m.aliases))
        template_id = new.id
    try:
        step = cast_mod.change(state, member_id, req.action, tier=req.tier, presence=req.presence,
                               template_id=template_id, text=req.text, reason=req.reason, event_id=ev.id,
                               toward=member_of(p.campaign, state, req.toward) if req.toward else "")
    except cast_mod.CastError as exc:
        raise Refused(str(exc))
    ev.payload = {"member_id": member_id, "action": req.action, "from_tier": step.from_tier,
                  **({"toward": req.toward} if req.toward else {}),
                  "to_tier": step.to_tier, "template_id": template_id, "created_template": bool(new),
                  "reason": step.reason}
    state = tenant.campaigns.commit(campaign_id, [ev], state, revision)
    if new is not None:                   # only once the change is stored
        tenant.catalog.templates.save(new)
    return {"member": state.cast[member_id].model_dump(), "revision": state.state_revision,
            "template_id": template_id}


def change_scene(tenant: Tenant, campaign_id: str, req: SceneChange) -> dict:
    """A new scene: place, date and who is in it. Ephemerals of the scene that ended become
    disposable unless pinned; they stay in the history and can still be promoted."""
    p = load(tenant, campaign_id)
    revision = p.state.state_revision if req.revision is None else req.revision
    state = p.state.model_copy(deep=True)
    try:
        try:
            on = calendar.iso(req.on)
        except ValueError:
            raise Refused("the day is written like 1994-10-04")
        if on and not state.on and state.scene_records:    # its first day: the scenes before it changed nothing to come
            state.timeline_through = state.scene_records[-1].through_seq
        state.on = on or state.on
        disposed = cast_mod.change_scene(state, req.location, req.date, req.present, by_hand=True)
        state.on = on or state.on                          # the day given, whatever the words name
        timeline_mod.settle(state, p.world.timeline)
    except cast_mod.CastError as exc:
        raise Refused(str(exc))
    ev = Event(type="scene_changed", source="player", participants=state.present(), world_time=calendar.when(state),
               payload={"scene": state.scene, "location": state.location, "date": calendar.when(state), "on": state.on,
                        "present": state.present(), "disposable": disposed})
    state = tenant.campaigns.commit(campaign_id, [ev], state, revision)
    return {"scene": state.scene, "present": state.present(), "disposable": disposed,
            "revision": state.state_revision}


def standing_drift(events: List[Event]) -> Optional[dict]:
    """The newest turn's warning that the story and the scene disagree (Whimsy #147), with its
    `state_update` (`event_id`) and turn, unless something after it settled it: a new scene, or an
    accept, fix or dismiss. Undone turns are off the timeline, so a rollback takes their warning too."""
    for e in reversed(events):
        if e.type in ("drift_settled", "scene_changed"):
            return None
        if e.type == "state_update":
            d = e.payload.get("drift")
            return {**d, "turn": e.payload.get("turn", ""), "event_id": e.id} if d else None
    return None


DRIFT_ACTIONS = ("accept", "fix", "dismiss")


def settle_drift(tenant: Tenant, campaign_id: str, event_id: str, req: DriftRequest) -> dict:
    """Accept, fix or dismiss the standing drift warning, as one revision with a `drift_settled` event
    (and a `scene_changed` one when the place changes)."""
    if req.action not in DRIFT_ACTIONS:
        raise Refused("action is accept, fix or dismiss")
    p = load(tenant, campaign_id)
    drift = standing_drift(tenant.campaigns.read_timeline(campaign_id))
    if drift is None or drift["event_id"] != event_id:
        raise Refused("that warning isn't standing: nothing to settle")
    place, when = ((drift.get("place"), drift.get("time")) if req.action == "accept" else
                   ((req.location or "").strip(), (req.date or "").strip()) if req.action == "fix" else ("", ""))
    if req.action == "fix" and not (place or when):
        raise Refused("say the place or the date to fix the scene with")
    revision = p.state.state_revision if req.revision is None else req.revision
    state = p.state.model_copy(deep=True)
    events = [Event(type="drift_settled", source="player",
                    payload={"turn": drift["turn"], "event_id": event_id, "action": req.action,
                             "location": place or "", "date": when or ""})]
    if place:
        disposed = cast_mod.change_scene(state, place, when or None,
                                         [m for m in state.present() if m != p.player.id], by_hand=True)
        events.append(Event(type="scene_changed", source="player", participants=state.present(),
                            world_time=calendar.when(state),
                            payload={"scene": state.scene, "location": state.location, "date": calendar.when(state), "on": state.on,
                                     "present": state.present(), "disposable": disposed}))
    elif when:
        calendar.tell(state, when, by_hand=True)                 # only time moved on: the same scene
    timeline_mod.settle(state, p.world.timeline)
    state = tenant.campaigns.commit(campaign_id, events, state, revision)
    return {"location": state.location, "date": state.date, "on": state.on, "scene": state.scene,
            "revision": state.state_revision}


# --------------------------------------------------------------------------
# Turns
# --------------------------------------------------------------------------
# Whimsy's turn samplers (#113, #93, #129): no token penalty; DRY on longer repeats in recent
# story, with the cast's names as breakers (narrator.dry_window, narrator.dry_breakers, per turn).
NARRATION_PARAMS = {"max_tokens": narrator.NARRATION_MAX_TOKENS, "temperature": 0.9, "top_p": 0.92,
                    "top_k": 40, "rep_pen": narrator.TURN_REP_PEN, "min_p": 0.05, "dry_multiplier": 0.8,
                    "dry_base": 1.75, "dry_allowed_length": narrator.TURN_DRY_ALLOWED_LENGTH}
# Write for me and suggestions: the same, without DRY (Whimsy's draft call).
ASSIST_PARAMS = {"temperature": 0.9, "top_p": 0.92, "top_k": 40, "rep_pen": narrator.TURN_REP_PEN, "min_p": 0.05}


def turn_params(messages: List[dict], state: WorldState, player_name: str, max_tokens: int) -> dict:
    """A turn's samplers: DRY reaching the newest turns, and every name word a breaker,
    the player's and the present cast's first."""
    names = [player_name] + [m.display_name for m in sorted(state.cast.values(), key=lambda m: m.presence != "present")]
    return {**NARRATION_PARAMS, "max_tokens": max_tokens,
            "dry_penalty_last_n": narrator.dry_window(messages),
            "dry_sequence_breakers": narrator.dry_breakers(names),
            "stop": [f"\n{player_name}:", f"\n[{player_name}]"]}
NARRATOR_LABELS = ["Narrator", "Narration", "Game Master", "GM"]


_CALLS = re.compile(r"\b(?:call|calls|calling|call out to|calls out to|call for|calls for|summon|summons|summoning|"
                    r"send for|sends for|fetch|fetches|beckon|beckons|beckon over|wave over|waves over|"
                    r"whistle for|whistles for|ring for|rings for|ask for|asks for)\s+(?:to\s+)?"
                    r"((?:Professor |Madam |Mr\.? |Mrs\.? |Miss )?[A-Z][\w'-]+(?:\s+[A-Z][\w'-]+)?)")
MODES = ("", "narrate", "core")
NO_CORE = "nobody is the core AI in this scene: the GM makes a side character who is here the core AI"


def calls_in(state: WorldState, text: str) -> bool:
    """Whether the player calls for someone who isn't in the scene ("I call Tippy"). Ported from
    Whimsy's scene_limits (its SCENE_SYNC_PLAN.md D-16)."""
    here = set(state.present())
    return any(cast_mod.match(state, n) not in here for n in _CALLS.findall(text or ""))


# Someone away spoken with: a telephone, a Trump, a knock at the door (SHARED_SECRETS_PLAN.md D-3).
_CONTACT = re.compile(r"\b(?:tele)?phon(?:e|es|ed|ing)\b|\btrump(?:s|ed|ing)?\b|\b(?:contact|reach(?:es|ed|ing)?\s+(?:out|for)|"
                      r"dial|greet|welcome|hail|visit|knock|arriv|enters?\b|walks?\s+in\b|joins?\s+us\b|introduc)", re.I)


def _named_unaware(scene: narrator.CampaignScene) -> set:
    """Members away whom the turn names, and who don't know a shared secret somebody here does."""
    if not scene.limits.invited or not narrator.shared_secrets(scene):
        return set()
    there = dataclasses.replace(scene, reached=sorted(scene.limits.invited))
    return {m for g in narrator.guarded_here(there) for m in g.unaware if m in scene.limits.invited}


TO_ALL = "all"
CANT_ANSWER = "that character can't answer just now"     # a refused pick, in the player's view


def picked(state: WorldState, to: str, known: Optional[dict] = None) -> CastMember:
    """The member a turn says it is to (TURN_TO_PLAN.md D-2), or Refused naming why they can't answer.
    `known` is the campaign's templates; without it that check is left to the turn."""
    m = state.cast.get(to)
    if m is None:
        raise Refused("nobody in this campaign has that id")
    if m.role == "player":
        raise Refused(f"{m.display_name} is the player's own character")
    if m.status != "active" or m.presence != "present":
        raise Refused(f"{m.display_name} isn't in the scene")
    if m.held:
        raise Refused(f"{m.display_name} is held for the GM")
    if known is not None and m.template_id not in known:
        raise Refused(f"{m.display_name} has no template to write from")
    return m


def turn_voice(state: WorldState, mode: str, player_input: str = "", limits=None,
               templates: Optional[dict] = None, to: str = "", known: Optional[dict] = None) -> Optional[CastMember]:
    """Who answers this turn besides the narrator (None): the core AI (#32), or the one character the
    player speaks to (ADDRESSED_VOICE_PLAN.md). With no mode, a turn goes to the core AI when there is
    one in the scene, unless the player calls someone in: they have to be able to arrive, and the core
    AI writes only themself.

    With `templates` (the campaign has `addressed_voice` on) and no core AI in the scene, a turn with
    no mode whose action is to one character is theirs, for that turn only (`cast.addressed`). Not
    when the player's own character goes somewhere, someone is to come in, or the turn has a button or
    a (( note )) (`limits.player_text` beyond the action): those are the narrator's to carry out.
    Words about a place or a time don't count ("did you go to the library?", "tomorrow, then?").

    `to` is the player saying who it is to (TURN_TO_PLAN.md): "all" is the narrator, a member's id is
    that member (`picked`), before the core AI and whatever `templates` is. The narrator still takes
    it when that member couldn't carry it out: the player's character goes somewhere, someone is to
    come in, or the note asks for time to pass (D-4). The core AI, picked, answers as it would have."""
    if mode not in MODES:
        raise Refused("mode is narrate, core or empty")
    core = cast_mod.core_ai(state)
    if core is not None and core.presence != "present":
        core = None
    if to:
        if mode:
            raise Refused("`to` goes with an action, not with narrate or core")
        if to == TO_ALL:
            return None
        member = picked(state, to, known)
        if calls_in(state, player_input):
            return None
        if core is not None and member.id == core.id:      # theirs anyway: they write a move themself
            return core
        moves = limits is not None and (limits.own_move or limits.someone_arrives or limits.newcomers
                                        or limits.note_time)
        return None if moves else member
    if mode == "core" and core is None:
        raise Refused(NO_CORE)
    if mode == "" and calls_in(state, player_input):
        return None
    if mode == "" and core is None and templates is not None and (player_input or "").strip() and not (
            limits is not None and (limits.own_move or limits.move_button or limits.someone_arrives
                                    or limits.newcomers or limits.directed)):
        return cast_mod.addressed(state, player_input, templates)
    return None if mode == "narrate" else core


def _voice(p: Parts, scene: narrator.CampaignScene, mode: str, to: str = "") -> Optional[CastMember]:
    voice = turn_voice(p.state, mode, scene.player_input, scene.limits,
                       p.templates if p.campaign.options.addressed_voice else None, to, p.templates)
    if voice is not None and scene.story_now and not mode and not to and voice is not cast_mod.core_ai(p.state):
        voice = None                                       # something is to happen, and only the narrator is told what
    for_voice(scene.limits, p.state, voice.id if voice is not None else "")
    return voice


def for_voice(limits: scene_limits.TurnLimits, state: WorldState, voice: str) -> scene_limits.TurnLimits:
    """The limits of a turn the character spoken to writes (not the core AI): it stays in the moment.
    A time word in a question to them ("tomorrow after classes, then?") would tell their writer to open
    with a heading and move the campaign's clock."""
    core = cast_mod.core_ai(state)
    if voice and (core is None or core.id != voice):
        limits.one_voice, limits.expects_time, limits.may_move = True, False, False
    return limits


def _personas(p: Parts):
    """Who the guard keeps the narration off: the player character, or every one of them (#6)."""
    return p.pcs() if len(p.players) > 1 else p.player


def _own_actions(actions: Optional[List[dict]]) -> Optional[Dict[str, str]]:
    """Each acting player character's own words this turn, by member id (D-7), or None for one action."""
    if not actions:
        return None
    out: Dict[str, str] = {}
    for a in actions:
        out[a["actor"]] = "\n".join(x for x in (out.get(a["actor"], ""), a["text"]) if x)
    return out


_BARE_TAG = re.compile(r"\[[^\]\n]{0,80}\]?")


def _said_words(segments: List[dict]) -> int:
    return sum(len(s["text"].split()) for s in segments)


def says_nothing(text: str, p: Parts, voice: Optional[CastMember]) -> bool:
    """Whether a reply has nothing its writer may say (#181): empty, only a name tag or a piece of one
    ("[Old Tom", "[Old Tom] *"), or only lines the turn would drop anyway (an echoed prompt line, the
    core AI's words in the narrator's turn). The model checks after it aren't run here."""
    return nothing_said(narrator.parse_segments(text, p.state, p.player), p, voice)


def nothing_said(segments: List[dict], p: Parts, voice: Optional[CastMember]) -> bool:
    """`says_nothing` for a reply already in segments."""
    segments = narrator.drop_echoes(segments)
    said = " ".join(s["text"] for s in narrator.keep_voice(segments, p.state, voice)[0]).strip(" \n*_:.\u2026\"")
    return not said or _BARE_TAG.fullmatch(said) is not None


def _compile(scene: narrator.CampaignScene, voice: Optional[CastMember], context_tokens: int):
    return (narrator.compile_core(scene, voice, context_tokens) if voice is not None
            else narrator.compile_turn(scene, context_tokens))


def action_lines(state: WorldState, actions: List[dict]) -> str:
    """Several players' actions as one text for what reads a turn's action: "Ana: I open the door.\nBo: I wait." """
    return "\n".join(f"{state.cast[a['actor']].display_name if a['actor'] in state.cast else 'Player'}: {a['text']}"
                     for a in actions if a["text"])


def turn_actions(p: Parts, actions: List[dict], input_text: str = "") -> tuple[str, List[dict]]:
    """A turn's `actions` checked (#6, SEVERAL_PLAYERS_PLAN.md S-2): each by a player character of the campaign
    who is in the scene, once. Returns the input the rest of the turn reads (the actions as `action_lines`, the
    last one's (( note )) after them) and the actions as [{actor, text}], notes taken out."""
    if input_text.strip() and actions:
        raise Refused("send input or actions, not both")
    here = set(p.state.present())
    out, note = [], ""
    for i, a in enumerate(actions):
        pid = a["player_id"]
        m = p.state.player_member(member_of(p.campaign, p.state, pid))
        if pid not in p.campaign.player_ids or m is None or m.status != "active":
            raise NotFound(f"{pid} doesn't play in this campaign")
        if m.id not in here:
            raise Refused(f"{m.display_name} isn't in the scene")
        if any(x["actor"] == m.id for x in out):
            raise Refused(f"{m.display_name} has already acted this turn")
        text, n = narrator.split_ooc(a.get("text") or "")
        if i == len(actions) - 1:
            note = n
        elif n:
            text = (a.get("text") or "").strip()           # only the last action's note steers the turn
        out.append({"actor": m.id, "text": text.strip()[:narrator.PLAYER_INPUT_CHARS]})
    joined = action_lines(p.state, out) if len(p.campaign.player_ids) > 1 or len(out) > 1 else (out[0]["text"] if out else "")
    return joined + (f"\n(( {note} ))" if note else ""), out


def scene_for(p: Parts, tenant: Tenant, input_text: str, direction: str = "",
              retake: Optional["Retake"] = None, actors: Optional[List[str]] = None) -> narrator.CampaignScene:
    """A turn's scene: the input without its (( note )), which joins the direction, and the keyless
    lore it is about in other words (recall.find_lore; ~15 ms of CPU when there is any). With `retake`
    (`p.state` is then its base), the timeline before the turn it replaces, that turn's action unless
    a new one is given, and a line quoting the old take, apart from the player's own note (D-27)."""
    text, note = narrator.split_ooc(input_text or "")
    own = " ".join(x for x in ((direction or "").strip(), note) if x)
    events = retake.events if retake is not None else tenant.campaigns.read_timeline(p.campaign.id)
    scene = narrator.CampaignScene(
        world=p.world, player=p.player, state=p.state, templates=p.templates,
        events=events,                                                   # without undone turns
        player_input=(text.strip() or (retake.action if retake is not None else "")), scenario=p.scenario,
        direction=own, reply_length=p.campaign.options.reply_length,
        retake=retake.note if retake is not None else "",
        players=p.pcs() if len(p.players) > 1 else [],
        actors=list(actors or ([a["actor"] for a in retake.actions] if retake is not None else [])))
    scene.found_lore = recall_mod.find_lore(tenant.campaigns, p.campaign.id, narrator.all_lore(scene),
                                            narrator.lore_queries(scene))
    last = next((e for e in reversed(scene.events) if e.type == "narration"), None)   # a plan to go along with
    scene.limits = scene_limits.turn_limits(p.state, scene.player_input, own,
                                            _last_text(last), _last_speakers(p, last))
    if scene.limits.invited and (scene.limits.someone_arrives or calls_in(p.state, scene.player_input)
                                 or _CONTACT.search(f"{scene.player_input}\n{own}")):
        scene.reached = sorted(scene.limits.invited)
    core = cast_mod.core_ai(p.state)
    scene.limits.rested = set(scene_habits.to_rest(
        scene.events, p.state, f"{scene.player_input}\n{own}", core.id if core is not None else ""))
    if not own:                                                      # the player's own direction leads its turn
        scene.story, scene.story_now = story_mod.for_turn(p, events)
    return scene


STORY_HIDDEN = "(the storyteller's, kept hidden)"
COMING_HIDDEN = "(what is to come, kept hidden)"


def _without_story(c: narrator.Compiled, scene: narrator.CampaignScene, p: Parts) -> narrator.Compiled:
    """A prompt as a debug view may show it: a hidden story's layer is only named (STORY_CIRCLE_PLAN.md D-10),
    and so is what the timeline has still to bring."""
    if p.campaign.options.story != "gm":
        for text, name in ((scene.story, STORY_HIDDEN), (scene.story_now, STORY_HIDDEN), (scene.coming, COMING_HIDDEN)):
            text = narrator._data(text)
            for m in c.messages if text else []:
                m["content"] = m["content"].replace(text, name)
    return c


@dataclass
class Retake:
    """Another take on the last turn (Whimsy #58): the state before it, the timeline before it, its
    action and voice, and a note quoting it."""
    turn: Event                          # the narration being replaced
    base: WorldState                     # the checkpoint before it, at the campaign's current revision
    events: List[Event]
    action: str
    voice: str                           # the core AI who answered it, or "" (the narrator)
    note: str
    actions: List[dict] = dataclasses.field(default_factory=list)   # its [{actor, text}], when it had several (#6)


NO_RETAKE = "there is no turn to take again"
RETAKE_MOVED_ON = "the campaign moved on since that turn: roll back to it first"


def retake_base(tenant: Tenant, campaign_id: str, p: Optional[Parts] = None) -> Retake:
    """What Another take replays. Only the last thing that happened may be taken again: the turn's own
    late changes (`changes_after`) and the memory job's events after it are fine, anything else is a
    RevisionClash. The commit undoes the old take in the same revision (`compose`)."""
    p = p or load(tenant, campaign_id)
    events = tenant.campaigns.read_timeline(campaign_id)
    last = next((e for e in reversed(events) if e.type == "narration" and e.source == "model"), None)
    if last is None:
        raise Refused(NO_RETAKE)
    if _retake_id(events) != last.id:
        raise RevisionClash(RETAKE_MOVED_ON)
    again = _replay(tenant, campaign_id, p, events, last)
    if again is None:
        raise Refused(NOT_KEPT)
    return again


NOT_KEPT = "the state before that turn isn't kept any more"


def _replay(tenant: Tenant, campaign_id: str, p: Parts, events: List[Event], last: Event) -> Optional[Retake]:
    """A turn as it was about to be written: the checkpoint before it (at the campaign's current
    revision), the timeline before it, its action and voice, and a note quoting it. None when that
    checkpoint isn't kept any more."""
    base = tenant.campaigns.load_checkpoint(campaign_id, last.revision - 1)
    if base is None:
        return None
    base = base.model_copy(update={"state_revision": p.state.state_revision})     # commit onto now
    acts = [e for e in events if e.revision == last.revision and e.type == "player_action"]
    actions = [{"actor": e.payload["actor"], "text": e.payload.get("text", "")} for e in acts if e.payload.get("actor")]
    action = (action_lines(p.state, actions) if actions else
              next((e.payload.get("text", "") for e in acts), ""))
    voice = last.provenance.get("voice") or ""
    who = base.cast[voice].display_name if voice in base.cast else "the narrator"
    return Retake(turn=last, base=base, events=[e for e in events if e.revision < last.revision], action=action,
                  actions=actions, voice=voice, note=narrator.retake_note(last.payload.get("text", ""), who, p.player.name or "the player"))


def _replay_voice(state: WorldState, voice: str) -> Optional[CastMember]:
    """Who answers a turn taken again: whoever answered it (the core AI, or the character spoken to),
    else the narrator. `state` is the turn's own base, where they were in the scene."""
    return state.cast.get(voice or "")


LAST_PROMPT_NOTE = ("Rebuilt from the state before the turn, its action and its voice. The player's (( note )) "
                    "and button for it aren't kept, so they aren't in it.")


def debug(tenant: Tenant, campaign_id: str, context_tokens: int = 8192) -> dict:
    """A GM's debug view (D-10; not player-safe): the raw state, members' notes, scene records, the story
    summary and the earlier ones kept, and the last turn: its raw reply, lore, the changes proposed,
    accepted and rejected, and its prompt by layer, rebuilt (`LAST_PROMPT_NOTE`). Nothing is stored and
    no model is called."""
    p = load(tenant, campaign_id)
    st = p.state
    events = tenant.campaigns.read_timeline(campaign_id)
    out = {"state": st.model_dump(exclude={"circles"}),      # the plan is asked for by name (STORY_CIRCLE_PLAN.md D-10)
           "notes": {mid: {"name": st.cast[mid].display_name if mid in st.cast else mid,
                           "notes": [n.model_dump() for n in ns]} for mid, ns in st.memories.items()},
           "scene_records": [r.model_dump() for r in st.scene_records],
           "summary": {"text": st.session_summary, "through": st.summary_through,
                       "history": [v.model_dump() for v in st.summary_history]},
           "last_turn": None, "prompt": None, "prompt_note": ""}
    last = next((e for e in reversed(events) if e.type == "narration" and e.source == "model"), None)
    if last is None:
        out["prompt_note"] = "No turn yet."
        return out
    update = next((e for e in reversed(events) if e.type == "state_update" and e.payload.get("turn") == last.id), None)
    names = {e.id: e.name for e in _candidates(p, last.provenance.get("lore") or [])}
    out["last_turn"] = {
        "event_id": last.id, "revision": last.revision, "voice": last.provenance.get("voice") or "",
        "text": last.payload.get("text", ""), "raw": last.provenance.get("raw", ""),
        "tidied": bool(last.provenance.get("tidied")), "retry": last.provenance.get("retry") or {},
        "prompt_tokens": last.provenance.get("prompt_tokens"),
        "lore": [{"id": x, "name": names.get(x, "")} for x in last.provenance.get("lore") or []],
        "changes": {"accepted": update.payload.get("accepted", []) if update else [],
                    "rejected": update.payload.get("rejected", []) if update else [],
                    "proposal": update.payload.get("proposal") if update else None,
                    "proposal_raw": update.provenance.get("raw", "") if update else "",
                    "shift": update.payload.get("shift") if update else None,
                    "drift": update.payload.get("drift") if update else None,
                    "pending": update is None}}
    again = _replay(tenant, campaign_id, p, events, last)
    if again is None:
        out["prompt_note"] = NOT_KEPT
        return out
    again.note = ""
    q = dataclasses.replace(p, state=again.base)
    scene = scene_for(q, tenant, "", "", again)
    voice = _replay_voice(again.base, again.voice)
    scene.recalled = recall_mod.search(tenant.campaigns, campaign_id, again.base, scene.events, voice,
                                       scene.player_input, scene.direction)
    voice = _first_writer(q, scene, voice)
    c = _without_story(_compile(scene, voice, context_tokens), scene, p)
    out["prompt"] = {"messages": c.messages, "layers": c.layers, "lore": c.lore, "active": c.active,
                     "budget": c.budget, "voice": voice.id if voice is not None else ""}
    out["prompt_note"] = LAST_PROMPT_NOTE
    return out


def _last_text(ev: Optional[Event]) -> str:
    return (ev.payload.get("text") or "") if ev is not None else ""


def _last_speakers(p: Parts, ev: Optional[Event]) -> List[str]:
    return [x for x in (ev.participants if ev is not None else []) if x != p.player.id]


def preview(tenant: Tenant, campaign_id: str, input_text: str, direction: str = "",
            context_tokens: int = 8192, mode: str = "", to: str = "", actions: Optional[List[dict]] = None) -> dict:
    """The turn's prompt by layer, the lore it retrieved and for whom, and the budget: what a
    GM's debug view shows. Nothing is stored and no model is called. `voice` is who would answer:
    the core AI's member id, or "" for the narrator. `actions` as a turn's (#6)."""
    p = load(tenant, campaign_id)
    acts = []
    if actions:
        input_text, acts = turn_actions(p, actions, input_text)
    scene = scene_for(p, tenant, input_text, direction, actors=[a["actor"] for a in acts])
    voice = _voice(p, scene, mode, to)
    scene.recalled = recall_mod.search(tenant.campaigns, campaign_id, p.state, scene.events, voice,
                                       scene.player_input, scene.direction)
    voice = _first_writer(p, scene, voice, mode)
    c = _without_story(_compile(scene, voice, context_tokens), scene, p)
    return {"messages": c.messages, "layers": c.layers, "lore": c.lore, "active": c.active,
            "budget": c.budget, "voice": voice.id if voice is not None else ""}


def _first_writer(p: Parts, scene: narrator.CampaignScene, voice: Optional[CastMember], mode: str = "") -> Optional[CastMember]:
    """Whose prompt a debug view shows: on a guarded turn, the first of its several writers'."""
    if not narrator.guarded_here(scene):
        return voice
    writers, own = guarded_writers(p, scene, voice, mode)
    scene.alone = [m.display_name for m in own]
    scene.unsaid = _unsaid_by_words(p, scene, narrator.guarded_here(scene))      # a view asks no model
    return writers[0]


STORE_RETRY_S, STORE_PAUSE_S = 10.0, 0.5


async def _store_turn(tenant: Tenant, campaign_id: str, events: List[Event], state, revision: int):
    """Commit a turn the player has already read, riding out a short outage. Trying again is safe: a commit
    that did succeed is recognised by its events (campaign/pg.py)."""
    until = time.monotonic() + STORE_RETRY_S
    while True:
        try:
            return await asyncio.to_thread(tenant.campaigns.commit, campaign_id, events, state, revision)
        except StoreUnavailable:
            if time.monotonic() >= until:
                raise
        await asyncio.sleep(STORE_PAUSE_S)


@dataclass
class Generated:
    """What a turn's model calls made, before anything is decided or stored: the first half of a
    turn (`generate`). `compose` turns it into events and a new state. A plain turn composes it at
    once; a draft (#34) keeps it for the GM."""
    base_revision: int
    input_text: str                      # as sent, with any (( note ))
    player_input: str                    # the action, without the note
    note: str
    raw: str                             # the narration as the model wrote it
    segments: List[dict]                 # parsed and guarded, before ephemerals get ids
    tidied: bool
    lore_ids: List[str]                  # the lore the prompt retrieved, in order
    prompt_tokens: int
    proposal: Optional[dict]
    raw_proposal: str
    voice: str = ""                      # the core AI who answered (#32), or "" for the narrator
    to: str = ""                         # who the player said it was to (TURN_TO_PLAN.md D-6)
    retry: dict = dataclasses.field(default_factory=dict)   # a first take that copied an earlier turn
                                                            # ({"copied"}) or came up empty ({"empty"}, #181)
    direction: str = ""                  # the player's note and button for the turn (scene_limits)
    last_narration: str = ""             # the turn before, and who spoke in it: a plan to go along with
    last_speakers: List[str] = dataclasses.field(default_factory=list)
    heading: dict = dataclasses.field(default_factory=dict)   # the narration's "# place — time", parsed
    shift: dict = dataclasses.field(default_factory=dict)     # where and when an expected shift reached
    replaces: dict = dataclasses.field(default_factory=dict)  # Another take: {event_id, revision} of the old one
    actions: List[dict] = dataclasses.field(default_factory=list)   # [{actor, text}] from `actions` (#6); [] for `input`
    cut: List[str] = dataclasses.field(default_factory=list)      # sentences copied from earlier turns, taken out
    rested: List[str] = dataclasses.field(default_factory=list)   # members the narrator was told to leave out
    guarded: List[str] = dataclasses.field(default_factory=list)  # shared secrets in force (SHARED_SECRETS_PLAN.md)
    voices: List[str] = dataclasses.field(default_factory=list)   # and then who wrote a part of their own
    hints: List[dict] = dataclasses.field(default_factory=list)   # what gave one away: {member, sentence, outcome}
    learned: List[dict] = dataclasses.field(default_factory=list)  # who the player told: {member_id, fact_id}


@dataclass
class Composed:
    """A turn's events and the state after them, not yet committed."""
    events: List[Event]
    state: WorldState
    report: state_mod.Report
    text: str
    segments: List[dict]
    speakers: List[str]


def _cast_pass(p: Parts, state: WorldState, segments: List[dict], player_input: str,
               narration_id: str, no_new: frozenset = frozenset()) -> tuple[List[dict], List[str], List[Event]]:
    """Who the narration brought in (changes `state`): speaker tags resolve to cast members and
    unknown names become ephemerals of this scene; everyone who spoke is present and has met
    the player. Returns the segments with member ids, the speakers and the cast events. A name in
    `no_new` (a GM refused them, #34) stays an anonymous voice."""
    pname = p.player.name or "Player"
    segments = [dict(seg) for seg in segments]
    cast_events = []
    # cast.add_ephemeral refuses generic voices, the player's name and a full scene; the
    # segment then stays an anonymous voice.
    for seg in segments:
        if seg["speaker"] and not seg["member_id"]:
            found = cast_mod.match(state, seg["speaker"])
            if found:
                seg["member_id"] = found
                continue
            if seg["speaker"] in no_new:
                continue
            m = cast_mod.add_ephemeral(state, seg["speaker"], seg["text"])
            if m is not None:
                seg["member_id"] = m.id
                cast_events.append(Event(type="ephemeral_created", source="system", participants=[m.id],
                                         payload={"member_id": m.id, "name": m.display_name,
                                                  "scene": m.scene, "event_id": narration_id}))
    speakers = list(dict.fromkeys(s["member_id"] for s in segments
                                  if s["member_id"] and not narrator.segment_player(s, state)))
    # Who they meet: every player character in the scene, or the one player as before (#6).
    meets = [m.id for m in state.players() if m.presence == "present"] if len(state.players()) > 1 else [""]
    for mid in speakers:
        came_back = state.cast[mid].status == "disposable"
        if cast_mod.arrive(state, mid):
            cast_events.append(Event(type="cast_joined", source="system", participants=[mid],
                                     payload={"member_id": mid}))
        for pm in meets:
            cast_mod.met_player(state, mid, narration_id, pm)
        if came_back:
            state_mod.suggest(state, mid, "came back in a later scene", narration_id)
    for mid in cast_mod.mentioned(state, player_input):
        if state.cast[mid].tier == "ephemeral":
            state_mod.suggest(state, mid, f"{pname} named them", narration_id)
    return segments, speakers, cast_events


def _turn_lines(p: Parts, state: WorldState, player_input: str, segments: List[dict],
                actions: Optional[List[dict]] = None) -> List[str]:
    pname = p.player.name or "Player"
    names = {**{mid: m.display_name for mid, m in state.cast.items()}, "player": pname}
    acted = ([f"{names.get(a['actor']) or 'Player'}: {a['text']}" for a in actions if a["text"]] if actions else
             [f"{pname}: {player_input}"] if player_input else [])
    return acted + [
        f"{names.get(s['member_id']) or s['speaker'] or 'Narrator'}: {s['text']}" for s in segments]


def _candidates(p: Parts, lore_ids: List[str]) -> list:
    """The lore entries a turn retrieved, in the order it retrieved them."""
    scene = narrator.CampaignScene(world=p.world, player=p.player, state=p.state, templates=p.templates,
                                   events=[], player_input="", scenario=p.scenario)
    by_id = {e.id: e for e in narrator.all_lore(scene)}
    return [by_id[x] for x in lore_ids if x in by_id]


# Campaigns with a turn being written (#33 D-10): assist waits for no queue, so it is refused then.
_WRITING: Dict[tuple, int] = {}


class _Writing:
    def __init__(self, tenant: Tenant, campaign_id: str):
        self.key = (tenant.project_id, campaign_id)

    def __enter__(self):
        _WRITING[self.key] = _WRITING.get(self.key, 0) + 1

    def __exit__(self, *exc):
        n = _WRITING.get(self.key, 0) - 1
        if n > 0:
            _WRITING[self.key] = n
        else:
            _WRITING.pop(self.key, None)


def writing(tenant: Tenant, campaign_id: str) -> bool:
    return (tenant.project_id, campaign_id) in _WRITING


async def expected_shift(p: Parts, model: Model, turn_lines: List[str],
                         limits: Optional[scene_limits.TurnLimits]) -> dict:
    """The place and time a turn the player moved on reached (Whimsy #147): the narrator's heading, then a
    short where-and-when call for what it left out. {} when no shift was expected or neither said anything;
    the extraction's own answer is the last resort. A place the call names must be in the player's text,
    the last narration or this turn."""
    if limits is None or not limits.expects_shift:
        return {}
    place = limits.narrated_place if limits.may_move else ""
    when = limits.narrated_time
    source = "heading" if (place or when) else ""
    if (limits.may_move and not place) or (limits.expects_time and not when):
        got = await state_mod.where_when(model, p.state, p.player, turn_lines, limits.last_narration) or {}
        found = got.get("place", "")
        if limits.may_move and not place and found and scene_limits.named_in(
                found, limits.player_text, limits.last_narration, "\n".join(turn_lines)):
            place, source = found, source or "call"
        if not when and got.get("time"):
            when, source = got["time"], source or "call"
    if not (place or when):
        return {}
    return {"place": place, "time": when, "source": source}


async def _extract(p: Parts, model: Model, segments: List[dict], player_input: str,
                   lore_ids: List[str], limits: Optional[scene_limits.TurnLimits] = None) -> tuple:
    """What else a turn changed: one extraction call proposes (compose decides), read against the
    cast as the narration leaves it, on a copy, and where and when an expected shift reached.
    Returns the proposal, if it failed why, and the shift."""
    seen = p.state.model_copy(deep=True)
    seen_segments, speakers, _ = _cast_pass(p, seen, segments, player_input, "")
    turn_lines = _turn_lines(p, seen, player_input, seen_segments)
    shift = await expected_shift(p, model, turn_lines, limits)
    promote = [seen.cast[m].display_name
               for m in state_mod.promotion_candidates(seen, speakers, "\n".join(turn_lines))]
    try:
        raw = await model.generate_answer(
            state_mod.build_prompt(seen, p.player, turn_lines, _candidates(p, lore_ids), promote),
            {"max_length": state_mod.EXTRACT_MAX_TOKENS, "temperature": 0.2, "top_p": 0.9, "rep_pen": 1.0})
        proposal = state_mod.parse(raw)
        if isinstance(proposal, dict):
            await state_mod.ask_here(model, seen, p.player, turn_lines, proposal)
        return proposal, raw, shift
    except Exception as exc:                       # no proposal: the turn still stands
        return None, f"(failed: {exc})", shift


@dataclass
class Part:
    """What one writer wrote for a turn, read and tidied."""
    raw: str
    segments: List[dict]
    tidied: bool
    retry: dict
    cut: List[str]


async def _write(p: Parts, model: Model, scene: narrator.CampaignScene, voice: Optional[CastMember],
                 compiled: narrator.Compiled, young: bool, own: Optional[Dict[str, str]]) -> AsyncIterator[dict]:
    """One writer's part of a turn: {"token"} as it streams, {"retry"} when it starts again, then {"part"}, or
    {"error"}."""
    campaign_id, pname = p.campaign.id, p.player.name or "Player"
    params = turn_params(compiled.messages, p.state, pname, narrator.reply_tokens(
        p.campaign.options.reply_length, narrator.CORE_MAX_TOKENS if voice is not None else narrator.NARRATION_MAX_TOKENS))
    earlier = narrator.earlier_turns(compiled.messages, scene.player_input)
    messages, retry, cut = compiled.messages, {}, []
    while True:
        raw = ""
        try:
            async for tok in model.chat_generate_stream(messages, params):
                if isinstance(tok, str) and tok:
                    raw += tok
                    if young and minors.crosses(raw):          # stopped here, and nothing of it is stored
                        log.warning("campaign %s: a turn with a minor in it was stopped", campaign_id)
                        yield {"error": minors.REFUSED}
                        return
                    yield {"token": tok}
        except Exception as exc:
            yield {"error": str(exc)}
            return
        text = narrator.drop_unfinished(narrator.clean_piece(
            narrator.cut_prompt_copy(narrator.cut_next_turn(raw)), NARRATOR_LABELS))
        if says_nothing(text, p, voice):
            if retry:                              # empty again, or after a copy: the turn fails below
                segments = narrator.parse_segments(text, p.state, p.player)
                break
            retry = {"raw": raw, "empty": True}    # nothing its writer may say (#181): written once more
            log.warning("campaign %s: the turn came up empty, writing it once more", campaign_id)
            yield {"retry": {"empty": True}}
            continue
        run = narrator.copied_run(text, earlier)
        segments = narrator.parse_segments(text, p.state, p.player)
        if not run:
            break
        copies = narrator.cut_copies(segments, earlier, p.state)
        empty = nothing_said(copies.segments, p, voice)
        if not copies.replay and not empty:        # a worn line or two: they go, and the reply stands
            segments, cut = copies.segments, copies.sentences
            break
        if "copied" in retry:                      # the second take copies too: keep it, don't loop
            retry["again"] = run
            log.warning("campaign %s: the retried turn copies an earlier one too", campaign_id)
            if not empty and _said_words(copies.segments) * 2 >= _said_words(segments):
                segments, cut = copies.segments, copies.sentences
            break
        retry = {**retry, "raw": raw, "copied": run}   # one more take, told what it copied (Whimsy #163)
        yield {"retry": {"copied": run}}
        messages = narrator.retry_note(compiled.messages, run, pname)
    segments = narrator.drop_echoes(segments)                                 # prompt lines it copied
    segments, kept_to_voice = narrator.keep_voice(segments, p.state, voice)   # each writer its own part
    segments = scene_limits.strip_headings(segments, scene.limits)            # no move the turn doesn't make
    segments, held_back = scene_limits.gate_newcomers(segments, p.state, scene.limits,
                                                      voice.id if voice is not None else "")
    kept_to_voice = kept_to_voice or held_back
    if voice is not None:
        t = p.templates.get(voice.template_id)
        segments, tidied = await guard.guard_segments(model, segments, _personas(p), voice.display_name,
                                                      (t.pronouns if t else "") or "they/them",
                                                      action=scene.player_input, state=p.state,
                                                      judge=p.campaign.options.guard, actions=own)
    else:
        segments, tidied = await guard.guard_segments(model, segments, _personas(p), action=scene.player_input,
                                                      state=p.state, judge=p.campaign.options.guard, actions=own)
    segments, dropped = narrator.without_held(                        # the GM voices them (#34)
        p.state, segments, scene.player_input,
        {m.id: p.templates[m.template_id].pronouns for m in p.state.cast.values() if m.template_id in p.templates},
        {m.id: narrator.called(p.templates[m.template_id].description if m.template_id in p.templates else m.profile)
         for m in p.state.cast.values()})
    tidied = tidied or dropped or kept_to_voice
    yield {"part": Part(raw, segments, tidied, retry, cut)}


def _their_own(part: Part, state: WorldState, voice: CastMember) -> List[dict]:
    """A lone writer's lines: another's only when the writer tagged them so. Read from the words, a line spoken to
    someone ('"Evening," she says to Old Tom.') can look like theirs."""
    tagged = {(cast_mod.match(state, who.strip()), text[:24]) for who, text in re.findall(
        r"\[([^\[\]\n]{1,60})\]:?\s*([^\n]*)", part.raw)}
    return [s if not s["speaker"] or s.get("member_id") == voice.id or not s.get("member_id")
            or (s["member_id"], s["text"][:24].split("\n")[0]) in tagged
            else {**s, "speaker": voice.display_name, "member_id": voice.id} for s in part.segments]


GUARDED_VOICES = 3


OLD_TURNS = 40                               # asked about once each, 0.3 s: 12 s at most, on the first guarded turn


def guarded_writers(p: Parts, scene: narrator.CampaignScene, voice: Optional[CastMember],
                    mode: str = "", first: str = "") -> tuple[List[Optional[CastMember]], List[CastMember]]:
    """Who writes a guarded turn, in order (None: the narrator), and everyone with a writer of their own, whom the
    narrator leaves alone (SHARED_SECRETS_PLAN.md D-4). A turn to one character is theirs only. `first`: whom the player
    seems to speak to, without a name (D-30)."""
    state, limits = p.state, scene.limits
    here = [state.cast[m] for m in state.present() if state.cast[m].role != "player"]
    own = [m for m in here if m.template_id in p.templates]
    if voice is not None:
        return [voice], own
    if mode == "narrate":
        return [None], own
    said = scene.player_input
    spoken = [m for m in here if cast_mod.spoken_to(state, m.id, said)]
    can = [m for m in own if not m.held]
    order = sorted(can, key=lambda m: (m not in spoken, m.id != first, memory_mod.last_spoke(scene.events, state, m)))
    shift = limits.expects_shift or limits.note_time
    if shift:                                    # who comes along isn't known until it is written
        order = [m for m in order if m in spoken]
    narrated = (shift or bool(scene.reached) or limits.someone_arrives or bool(limits.newcomers) or limits.directed
                or bool(scene.story_now) or not order or any(m not in own for m in spoken))
    return ([None] if narrated else []) + order[:GUARDED_VOICES], own


async def _spoken_to(p: Parts, scene: narrator.CampaignScene) -> str:
    """Whom the player speaks to when no name says so ("I wanted your council on this, dad"), else ""."""
    state, me = p.state, p.state.player()
    here = [state.cast[m] for m in state.present() if state.cast[m].role != "player"]
    if me is None or len(here) < 2 or any(cast_mod.spoken_to(state, m.id, scene.player_input) for m in here):
        return ""
    people = {}
    for m in here:
        t, e = p.templates.get(m.template_id), state.edge(m.id, me.id)
        people[m.id] = (m.display_name, "; ".join(x for x in (
            t.pronouns if t is not None else "", " ".join((e.relation if e is not None else "").split())[:200]) if x))
    return await secrets_check.spoken_to(scene.player_input, p.player.name or "Player", people)


def _earlier(p: Parts, scene: narrator.CampaignScene, g: knowledge.Guarded) -> List[List[tuple]]:
    """What the prompts tell of earlier, in order: the turns, then the lines of each summary. Each is (marks for
    `scene.unsaid`, text, whether it is one line); no text for a turn that everybody here who doesn't know the
    secret was there for. Of the turns the summary covers, the newest: recall and memories may still tell of those."""
    acts: List[Event] = []
    old, new = [], []
    for e in scene.events:
        if e.type == "player_action":
            acts.append(e)
        elif e.type == "narration":
            there = set(e.participants) | set(e.payload.get("present") or [])
            (new if e.seq > p.state.summary_through else old).append((
                {e.id, *(a.id for a in acts)}, "" if set(g.unaware) <= there else narrator.event_text(e), False))
            acts = []
    return [old[-OLD_TURNS:] + new, *([({x}, x, True) for x in (text or "").split("\n") if x.strip()] for text in
                                      [p.state.session_summary, *(r.text for r in p.state.scene_records)])]


def _with_between(group: List[tuple], about: List[bool]) -> set:
    """The marks of what is about the secret, and of the one thing between two of those: what was said in the middle
    of it is part of it (SHARED_SECRETS_PLAN.md D-29)."""
    return set().union(*(marks for i, (marks, text, _) in enumerate(group) if text and (
        about[i] or (0 < i < len(group) - 1 and about[i - 1] and about[i + 1]))))


def _unsaid_by_words(p: Parts, scene: narrator.CampaignScene, guards: List[knowledge.Guarded]) -> Dict[str, set]:
    return {g.entry.id: set().union(*(_with_between(group, [knowledge.holds(text, [g.entry]) for _, text, _ in group])
                                      for group in _earlier(p, scene, g))) for g in guards}


async def _unsaid(p: Parts, scene: narrator.CampaignScene, guards: List[knowledge.Guarded]) -> Dict[str, set]:
    """By secret: the earlier turns and summary lines about it, which nobody writes from this turn
    (SHARED_SECRETS_PLAN.md D-25)."""
    out, names = {}, narrator.names_of(scene)
    for g in guards:
        who, found = secrets_check.named(g.unaware, names), set()
        for group in _earlier(p, scene, g):
            found |= _with_between(group, [bool(text) and await secrets_check.touches(
                text, g, who, secrets_check.TOUCHES_LINE if line else secrets_check.TOUCHES) for _, text, line in group])
        out[g.entry.id] = found
    return out


_PIECE_END = re.compile(r"[.!?\u2026][\"'\u201d\u2019)\]*]*\s+|\n+")
_TAG = re.compile(r"\s*\[([^\[\]\n]{1,60})\]")


class Shown:
    """What of a lone writer's text may be on screen while it is written: whole sentences, without the ones that hold
    a secret's words, and without what they write for somebody else (SHARED_SECRETS_PLAN.md D-26)."""
    AHEAD = 60                               # after a closing quote: whose line was it?

    def __init__(self, state: WorldState, voice: Optional[CastMember], bad: Callable[[str], bool], speech, alone: set):
        self.state, self.voice, self.bad, self.speech, self.alone = state, voice, bad, speech, alone
        self.buf, self.gap, self.skip, self.start, self.sent = "", "", False, True, False

    def feed(self, text: str, end: bool = False) -> str:
        self.buf, out = self.buf + text, ""
        while self.buf:
            m = _PIECE_END.search(self.buf)
            if m is None or (m.end() == len(self.buf) and not end):
                if not end:
                    break
                piece = self.buf
            else:
                piece = self.buf[:m.end()]
            rest = self.buf[len(piece):]
            if piece.rstrip().endswith(('"', "\u201d")) and "\n" not in piece and not end and len(rest) < self.AHEAD and "\n" not in rest:
                break
            self.buf = rest
            if self.start and (tag := _TAG.match(piece)):
                who = cast_mod.match(self.state, tag.group(1).strip())
                self.skip = bool(who) and (who != self.voice.id if self.voice is not None else who in self.alone)
            m = self.speech.search(piece + rest.split("\n")[0][:self.AHEAD]) if self.speech is not None else None
            if m and m.start() < len(piece):
                self.skip = True
            if not self.skip and not self.bad(piece) and (text := piece.strip()):
                if not self.sent and self.voice is not None and not text.startswith("["):
                    text = f"[{self.voice.display_name}] {text}"
                out += (self.gap if self.sent else "") + text
                self.gap, self.sent = piece[len(piece.rstrip()):], True
            elif "\n" in piece:
                self.gap = "\n\n"
            self.start = False
            if "\n" in piece:
                self.skip, self.start = False, True
        return out


def _tidy_part(part: Part, state: WorldState, voice: Optional[CastMember], bad: Callable[[str], bool], speech,
               alone: set) -> List[str]:
    """The same for the part as it is kept: others' lines, and paragraphs that speak for them, go, and so does each
    sentence with a secret's words. Returns those sentences."""
    before, found = part.segments, []
    segs = _their_own(part, state, voice) if voice is not None else before
    segs = [s for s in segs if (s.get("member_id") not in alone if voice is None else
                                not s["speaker"] or s.get("member_id") == voice.id)]
    out = []
    for s in segs:
        paras = [x for x in s["text"].split("\n") if not (speech is not None and speech.search(x))]
        text = "\n".join(paras).strip()
        lines = [x for para in guard.split_sentences(text) for x in para]
        drop = {i for i, x in enumerate(lines, 1) if bad(x)}
        found += [lines[i - 1] for i in sorted(drop)]
        text = guard.remove_sentences(text, drop) if drop else text
        if text.strip():
            out.append({**s, "text": text})
    part.tidied = part.tidied or out != before
    part.segments = out
    return found


async def _write_guarded(tenant: Tenant, p: Parts, model: Model, scene: narrator.CampaignScene,
                         writers: List[Optional[CastMember]], own_writers: List[CastMember],
                         guards: List[knowledge.Guarded], context_tokens: int, young: bool,
                         own: Optional[Dict[str, str]]) -> AsyncIterator[dict]:
    """A guarded turn: each writer alone, and none of them shown the secret (SHARED_SECRETS_PLAN.md D-4, D-24 to D-30).
    Yields {"writing"} before each and {"token"} as sentences are written, {"retry"} (then the text so far again) when
    a part is started over for copying, then {"parts"}: [(writer, Part, Compiled)] and what was found; or {"error"}."""
    names, found, done, limits = narrator.names_of(scene), [], [], scene.limits
    alone, so_far = {m.id for m in own_writers}, ""
    player, said = p.player.name or "Player", scene.player_input
    who = {g.entry.id: secrets_check.named(g.unaware, names) for g in guards}
    raised = [g.entry for g in guards if await secrets_check.aside(said, g, player, who[g.entry.id])]
    unsaid = await _unsaid(p, scene, guards)
    # What everyone hears anyway is no slip: the cover's own words, and the player's when said openly.
    slips = [g.entry.model_copy(update={"keys": [k for k in g.entry.keys if not knowledge.holds(
        g.entry.cover + ("" if g.entry in raised else "\n" + said), [g.entry.model_copy(update={"keys": [k]})])]}) for g in guards]
    knows = {m for g in guards for m in g.knows}
    about = {g.entry.id: {e.seq for e in scene.events if e.id in unsaid[g.entry.id]} for g in guards}

    for voice in writers:
        name = voice.display_name if voice is not None else ""
        yield {"writing": {"name": name}}
        hears = voice is not None and voice.id in knows
        at = dataclasses.replace(scene, so_far=so_far, sole=len(writers) == 1, alone=[m.display_name for m in own_writers], unsaid=unsaid,
                                 raised=[e.id for e in raised],
                                 player_input=said if hears else knowledge.without(said, raised))
        if voice is not None:
            at.limits = for_voice(dataclasses.replace(limits), p.state, voice.id)
        at.recalled = [r for r in await asyncio.to_thread(
            recall_mod.search, tenant.campaigns, p.campaign.id, p.state, scene.events, voice, at.player_input, scene.direction)
            if not [g for g in guards if not (hears and g.entry in raised)
                    and (r.get("seq") in about[g.entry.id] or await secrets_check.touches(r["text"], g, who[g.entry.id]))]]
        compiled = _compile(at, voice, context_tokens)
        # Who doesn't know can't let it slip: their words are only their own.
        bad = (lambda x: knowledge.holds(x, slips)) if voice is None or hears else (lambda x: False)
        speech = narrator.speech_of([n for m in in_scene_others(p.state, scene, voice) for n in
                                     (m.display_name, *m.aliases)]) if voice is not None else None
        lead = "\n\n" if so_far else ""
        shown, part = Shown(p.state, voice, bad, speech, alone), None
        async for item in _write(p, model, at, voice, compiled, young, own):
            if "error" in item:
                yield item
                return
            if "part" in item:
                part = item["part"]
            elif "retry" in item:
                shown = Shown(p.state, voice, bad, speech, alone)
                yield item
                if so_far:
                    yield {"token": so_far}
            elif "token" in item:
                first = not shown.sent
                if text := shown.feed(item["token"]):
                    yield {"token": (lead if first else "") + text}
        first = not shown.sent
        if text := shown.feed("", end=True):
            yield {"token": (lead if first else "") + text}
        member = voice.id if voice is not None else ""
        found += [{"member": member, "sentence": x, "outcome": "cut"} for x in _tidy_part(part, p.state, voice, bad, speech, alone)]
        text = narrator.join_segments(part.segments)
        if not part.segments:
            continue
        so_far = f"{so_far}{lead}{text}"
        done.append((voice, part, compiled))
    yield {"parts": done, "hints": found}


def in_scene_others(state: WorldState, scene: narrator.CampaignScene, voice: CastMember) -> List[CastMember]:
    return [state.cast[m] for m in narrator.in_scene(scene) if m != voice.id and m in state.cast]


async def _told_by_player(p: Parts, model: Model, scene: narrator.CampaignScene) -> List[dict]:
    """Who learns a shared secret because the player's own action plainly tells it (SHARED_SECRETS_PLAN.md D-9):
    [{member_id, fact_id}]. Only those present hear it, and only a player's character who knows it can tell it."""
    names, here, out = narrator.names_of(scene), set(p.state.present()), []
    first = p.state.player()
    actors = scene.actors or ([first.id] if first is not None else [])
    for g in narrator.guarded_here(scene):
        hearers = [m for m in g.unaware if m in here]
        teller = next((a for a in actors if a in g.knows), "")
        if teller and await secrets_check.states(model, scene.player_input, g, names.get(teller, "the player"), hearers, names):
            out += [{"member_id": m, "fact_id": g.entry.id} for m in hearers]
    return out


def _learn(state: WorldState, learned: List[dict], event_id: str = "") -> List[dict]:
    """Those told, written down; the ones it was news to."""
    new = []
    for x in learned:
        if x["member_id"] in state.cast and not any(
                k.character_id == x["member_id"] and k.fact_id == x["fact_id"] for k in state.knowledge):
            state.knowledge.append(CharacterKnowledge(character_id=x["member_id"], fact_id=x["fact_id"], event_id=event_id))
            new.append(x)
    return new


async def generate(tenant: Tenant, model: Model, campaign_id: str, input_text: str, direction: str = "",
                   context_tokens: int = 8192, jobs=None, mode: str = "", extract: bool = True,
                   retake: bool = False, to: str = "", actions: Optional[List[dict]] = None) -> AsyncIterator[dict]:
    """The first half of a turn: the model calls, and nothing stored. Yields {"token"} while the
    narration streams, then {"generated": Generated, "parts": Parts}, or {"error"}.

    The narration is parsed into speaker segments and guarded (what writes the player is taken
    out). Then one extraction call proposes what else changed, read against the cast as the
    narration leaves it (on a copy); with `extract` False it doesn't (the turn extracts after it is
    stored, `changes_after`). With `jobs` (campaign/jobs.MemoryJobs), a running memory fold steps
    aside first. The last turn's own late extraction, if one is running, finishes first.

    With `retake` (Whimsy #58), the last turn is written again from the state before it, in the same
    voice, with a note quoting the old take; `input_text` "" keeps its action. The commit undoes the old
    take in the same revision."""
    await settle(tenant, campaign_id)
    p = load(tenant, campaign_id)
    again = None
    if retake:
        again = retake_base(tenant, campaign_id, p)
        p.state = again.base
    scene = scene_for(p, tenant, input_text, direction, again, [a["actor"] for a in actions or []])
    if (again is not None and mode != "narrate" and not to
            and not narrator.split_ooc(input_text or "")[0].strip()):
        voice = _replay_voice(p.state, again.voice)        # the same take again: whoever answered it
        for_voice(scene.limits, p.state, again.voice)
    else:                                                  # a new action, the narrator asked for, or `to`
        voice = _voice(p, scene, mode, to)
    asked_narrator = mode == "narrate"
    if again is not None:
        mode = mode or "narrate"                           # a take needs no action
    if not scene.player_input and not scene.direction and not mode:
        raise Refused("say what you do, or leave a (( note ))")
    young = bool(narrator.minors_here(scene))              # SHARED_SECRETS_PLAN.md S-8
    if young and minors.crosses(f"{scene.player_input}\n{scene.direction}"):
        raise Refused(minors.REFUSED)
    if jobs is not None:
        if again is not None:
            await jobs.stop(tenant, campaign_id)   # a fold of the take being replaced is moot (Whimsy #79)
        await jobs.step_aside()                    # a fold running now would delay the reply
    scene.recalled = await asyncio.to_thread(recall_mod.search, tenant.campaigns, campaign_id, p.state, scene.events,
                                             voice, scene.player_input, scene.direction)
    own = _own_actions(actions or (again.actions if again is not None else None)) if len(p.players) > 1 else None
    whole, learned = p, []                                 # `p` as loaded is what is stored onto
    if narrator.guarded_here(scene):
        learned = await _told_by_player(p, model, scene)
        if learned:                                        # they heard it, so this very turn may answer it
            state = p.state.model_copy(deep=True)
            _learn(state, learned)
            p, scene = dataclasses.replace(p, state=state), dataclasses.replace(scene, state=state)
    # The narrator may still bring in someone the player only named: held until it is known who came.
    away = _named_unaware(scene) if voice is None else set()
    guards, voices, hints, part = narrator.guarded_here(scene), [], [], None
    if not guards:
        compiled = _compile(scene, voice, context_tokens)
        held = []
        async for item in _write(p, model, scene, voice, compiled, young, own):
            if "part" in item:
                part = item["part"]
            elif away and "token" in item:
                held.append(item)
            elif away and "retry" in item:
                held = []
            else:
                yield item
                if "error" in item:
                    return
        came = away & {s.get("member_id") for s in part.segments}
        if came:
            scene.reached = sorted(came)
            guards = narrator.guarded_here(scene)
            log.warning("campaign %s: someone who doesn't know a shared secret came in; written again", campaign_id)
        else:
            for item in held:
                yield item
    if guards:
        first = await _spoken_to(p, scene) if voice is None and not asked_narrator else ""
        scene.said_to = first
        writers, alone = guarded_writers(p, scene, voice, "narrate" if asked_narrator else "", first)
        parts = []
        async for item in _write_guarded(tenant, p, model, scene, writers, alone, guards, context_tokens, young, own):
            if "parts" in item:
                parts, hints = item["parts"], item["hints"]
            else:
                yield item
                if "error" in item:
                    return
        voices = [w.id for w, _, _ in parts if w is not None]
        scene.limits.rested |= {m.id for m in alone if m.id not in voices}        # not written, so not gone quiet
        part = Part(raw="\n\n".join(x.raw for _, x, _ in parts), segments=[y for _, x, _ in parts for y in x.segments],
                    tidied=any(x.tidied for _, x, _ in parts), retry=next((x.retry for _, x, _ in parts if x.retry), {}),
                    cut=[y for _, x, _ in parts for y in x.cut])
        lore_ids = list(dict.fromkeys(y["id"] for _, _, c in parts for y in c.lore))
        prompt_tokens = sum(layer["tokens"] for _, _, c in parts for layer in c.layers)
    else:
        lore_ids = [x["id"] for x in compiled.lore]
        prompt_tokens = sum(layer["tokens"] for layer in compiled.layers)
    raw, segments, tidied, retry, cut = part.raw, part.segments, part.tidied, part.retry, part.cut
    if not segments:
        yield {"error": EMPTY_NARRATION}
        return
    proposal, raw_proposal, shift = (await _extract(p, model, segments, scene.player_input, lore_ids,
                                                    scene.limits) if extract else (None, "", {}))
    yield {"generated": Generated(
        base_revision=p.state.state_revision, input_text=input_text or "", player_input=scene.player_input,
        note=narrator.split_ooc(input_text or "")[1], raw=raw, segments=segments, tidied=tidied,
        lore_ids=lore_ids, prompt_tokens=prompt_tokens,
        proposal=proposal, raw_proposal=raw_proposal, voice=voice.id if voice is not None else "", to=to,
        retry=retry, direction=scene.direction, last_narration=scene.limits.last_narration,
        last_speakers=_last_speakers(p, next((e for e in reversed(scene.events) if e.type == "narration"), None)),
        heading={"place": scene.limits.narrated_place, "time": scene.limits.narrated_time}, shift=shift,
        replaces={"event_id": again.turn.id, "revision": again.turn.revision} if again is not None else {},
        actions=list(actions or (again.actions if again is not None and not narrator.split_ooc(input_text or "")[0].strip()
                                 else [])), cut=cut, rested=sorted(scene.limits.rested) if voice is None else [],
        guarded=[g.entry.id for g in guards], voices=voices, hints=hints, learned=learned),
        "parts": whole}


def _changes(p: Parts, state: WorldState, proposal: Optional[dict], raw_proposal: str, speakers: List[str],
             turn_lines: List[str], lore_ids: List[str], narration_id: str,
             limits: Optional[scene_limits.TurnLimits] = None, shift: Optional[dict] = None) -> tuple:
    """What a turn's proposal changes, applied to `state`: (report, the `state_update` event and a
    `scene_changed` one if the scene moved). The core AI is for the scene they're in."""
    before = calendar.when(state)
    report = state_mod.apply(state, proposal, persona=p.player, templates=p.templates,
                             candidates=_candidates(p, lore_ids), speakers=speakers,
                             turn_text="\n".join(turn_lines), event_id=narration_id, limits=limits,
                             shift=shift or None,
                             said="\n".join(x for x in turn_lines[:1] if x.startswith(f"{p.player.name or 'Player'}:")))
    timeline_mod.settle(state, p.world.timeline)
    narrated = "\n".join(turn_lines[1:] if turn_lines and turn_lines[0].startswith(f"{p.player.name or 'Player'}:")
                         else turn_lines)
    report.drift = scene_limits.drift(limits, report.scene_changed, calendar.when(state) != before, narrated,
                                      lambda place, here=state.location: state_mod._same_place(place, here))
    core = cast_mod.core_ai(state)
    if core is not None and core.presence != "present":
        cast_mod.end_core(state, "left the scene", narration_id)
        report.accepted.append(f"{core.display_name} is no longer the core AI (left the scene)")
    events = [Event(type="state_update", source="model",
                    participants=[m for m in state.present() if m != p.player.id],
                    payload={**report.dump(), "proposal": proposal, "turn": narration_id,
                             **({"shift": shift} if shift else {}),
                             **({"drift": report.drift} if report.drift else {})},
                    provenance={"raw": raw_proposal if proposal is None else ""})]
    if report.scene_changed:
        events.append(Event(type="scene_changed", source="model", participants=state.present(),
                            world_time=calendar.when(state),
                            payload={"scene": state.scene, "location": state.location, "date": calendar.when(state), "on": state.on,
                                     "present": state.present(), "disposable": report.disposed}))
    return report, events


def turn_limits(p: Parts, g: Generated) -> scene_limits.TurnLimits:
    """The turn's scene limits, from the campaign as the turn started and what the player sent, with
    the heading the narration had."""
    limits = scene_limits.turn_limits(p.state, g.player_input, g.direction, g.last_narration, g.last_speakers)
    limits.narrated_place, limits.narrated_time = g.heading.get("place", ""), g.heading.get("time", "")
    limits.rested = set(g.rested)
    return for_voice(limits, p.state, g.voice)


def compose(p: Parts, g: Generated, segments: Optional[List[dict]] = None,
            proposal: Optional[dict] = ..., no_new: frozenset = frozenset(),
            provenance: Optional[dict] = None, source: str = "model", changes: bool = True) -> Composed:
    """The second half of a turn: the events and the state after them, from `p.state`. Nothing is
    stored. `segments` and `proposal` replace the generated ones (a GM's edit and the changes
    they accepted, #34); by default the turn is composed as the model made it.

    campaign/state.py keeps only what of the proposal the cast, the facts and the turn's own
    words support, and logs the rest in the `state_update` event. With `changes` False there is no
    proposal yet and no `state_update`: the turn's changes commit after it (`changes_after`)."""
    segments = g.segments if segments is None else segments
    proposal = g.proposal if proposal is ... else proposal
    state = p.state.model_copy(deep=True)
    narration = Event(type="narration", source=source)
    limits = turn_limits(p, g) if source != "gm" else None             # the GM moves the scene at will
    segments, speakers, cast_events = _cast_pass(p, state, segments, g.player_input, narration.id, no_new)
    cast_mod.note_turn(state, [e.payload["member_id"] for e in cast_events if e.type == "cast_joined"])
    text = narrator.join_segments(segments)
    told = _learn(state, g.learned, narration.id)
    turn_lines = _turn_lines(p, state, g.player_input, segments, g.actions)
    report, after = (_changes(p, state, proposal, g.raw_proposal, speakers, turn_lines, g.lore_ids, narration.id,
                              limits, g.shift if limits is not None else None)
                     if changes else (state_mod.Report(), []))
    if told:
        titles = {e.id: e.name for e in narrator.shared_secrets(narrator.CampaignScene(
            world=p.world, player=p.player, state=state, templates=p.templates, events=[], player_input="",
            scenario=p.scenario))}
        report.accepted += [f"{state.cast[x['member_id']].display_name} learned: {titles.get(x['fact_id']) or x['fact_id']}"
                            for x in told]
    events = []
    if g.replaces:                                # Another take: the old one is undone, not deleted
        events.append(Event(type="rolled_back", source="player",
                            payload={"to_revision": g.replaces["revision"] - 1,
                                     "from_revision": p.state.state_revision, "retake": True,
                                     "replaces": g.replaces["event_id"]}))
    if g.actions:                                 # each player character's own event (#6, D-6)
        events += [Event(type="player_action", source="player", participants=[a["actor"]],
                         payload={"text": a["text"], "actor": a["actor"]}) for a in g.actions if a["text"]]
    elif g.player_input:
        events.append(Event(type="player_action", source="player", participants=[p.player.id],
                            payload={"text": g.player_input}))
    events.append(narration.model_copy(update={
        "participants": speakers,
        "payload": {"text": text, "segments": segments, "present": state.present()},
        "provenance": {"raw": g.raw if g.raw.strip() != text else "", "tidied": g.tidied,
                       "lore": list(g.lore_ids), "prompt_tokens": g.prompt_tokens, "voice": g.voice,
                       **({"retry": g.retry} if g.retry else {}), **({"cut": g.cut} if g.cut else {}),
                       **({"rested": g.rested} if g.rested else {}), **({"to": g.to} if g.to else {}),
                       **({"guarded": g.guarded, "voices": g.voices} if g.guarded else {}),
                       **({"hints": g.hints} if g.hints else {}), **({"learned": g.learned} if g.learned else {}),
                       **(provenance or {})}}))
    events += cast_events + after
    return Composed(events=events, state=state, report=report, text=text, segments=segments,
                    speakers=speakers)


# A turn's errors a player may read as they are (#35, PLAYER_VIEW_PLAN.md D-8); any other reason is the GM's.
EMPTY_NARRATION = "the narrator came up empty — try again"
TURN_UNSAVED = "the turn couldn't be saved, because the campaign database can't be reached. Send it again"
TURN_MOVED_ON = "the campaign moved on while this turn was written — reload and try again"
PLAYER_ERROR = "The turn couldn't be finished. Try again."
WRITE_PLAYER_ERROR = "Write for me couldn't finish. Try again."          # #156


SAY_WHICH = "say which player's view"


def viewer(p: Parts, player_id: str = "") -> tuple[PlayerCharacter, Optional[str]]:
    """Whom a player route answers for (D-12): the player character and the member they play, None with one
    player (whose answers are as before). Several players and no `player_id`: refused; one not playing: 404."""
    if not player_id:
        if len(p.players) > 1:
            raise Refused(SAY_WHICH)
        return p.player, None
    pc = p.players.get(player_id)
    if pc is None:
        raise NotFound("that player character doesn't play in this campaign")
    return pc, (p.members.get(player_id, player_id) if len(p.players) > 1 else None)


def player_done(done: dict, parts: Parts, player_id: str = "") -> dict:
    """A turn's `done` for a player who isn't the author (D-8): the text, who spoke, the scene and the
    present cast as in the player view. No cast dump, changes, suggestions, `tidied` or `note`."""
    from campaign import player_view as pv
    _, mid = viewer(parts, player_id) if player_id or len(parts.players) < 2 else (None, None)
    voice = parts.state.cast.get(done.get("voice") or "")
    return {"done": True, "pending": bool(done.get("pending")), "voice": voice.display_name if voice else "",
            "text": done.get("text", ""), "segments": pv.segments(done.get("segments")),
            "revision": done.get("revision"), "scene": done.get("scene"), "location": done.get("location", ""),
            "date": done.get("date", ""), "on": done.get("on", ""), "cast": pv.cast(parts.state, parts.templates, mid)}


def player_error(message: str, general: str = PLAYER_ERROR) -> str:
    return message if message in PLAYER_ERRORS else general


def done_body(c: Composed, state: WorldState, tidied: bool, note: str, voice: str = "",
              pending: bool = False, retake: bool = False) -> dict:
    """A committed turn's `done` event. `voice`: the core AI who answered, or "" (the narrator).
    `pending`: the turn's changes come after, in an `update` (`changes_after`)."""
    return {"done": True, "pending": pending, "voice": voice, "text": c.text, "segments": c.segments, "tidied": tidied,
            "revision": state.state_revision, "present": state.present(), "changes": c.report.accepted,
            "scene": state.scene, "location": state.location, "date": state.date, "on": state.on,
            "suggestions": [x.model_dump() for x in state.suggestions],
            "cast": {mid: m.model_dump() for mid, m in state.cast.items()},
            "note": note, "retake": retake}


REBASE_TRIES = 3


async def _commit_turn(tenant: Tenant, campaign_id: str, p: Parts, g: Generated, changes_after: bool):
    """Compose and commit a turn at the revision it started from: (parts, composed, state). If only
    memory folds committed meanwhile, it is composed again onto the campaign as it is now and
    committed there (Whimsy #108: a fold left to finish beside a turn made the turn's commit clash,
    and the player lost a turn they had already read). Anything else is still a RevisionClash."""
    revision = g.base_revision
    for _ in range(REBASE_TRIES):
        c = compose(p, g, changes=not changes_after)
        try:
            return p, c, await _store_turn(tenant, campaign_id, c.events, c.state, revision)
        except RevisionClash:
            fresh = load(tenant, campaign_id)
            if _moved_on(tenant, campaign_id, revision, fresh.state.state_revision):
                raise
            if g.replaces:                        # a retake stays on its base; the rollback undoes the fold
                p.state = p.state.model_copy(update={"state_revision": fresh.state.state_revision})
                revision = fresh.state.state_revision
                continue
            p, revision = fresh, fresh.state.state_revision
    raise RevisionClash("the campaign kept moving while this turn was stored")


def update_body(report, state: WorldState) -> dict:
    """The `update` after a `changes_after` turn's `done`: what the turn changed, and the state after."""
    return {"update": True, "changes": report.accepted, "revision": state.state_revision,
            "present": state.present(), "scene": state.scene, "location": state.location, "date": state.date, "on": state.on,
            "suggestions": [x.model_dump() for x in state.suggestions],
            "cast": {mid: m.model_dump() for mid, m in state.cast.items()}}


# A turn's changes extracted after it is stored (`changes_after`, Whimsy #126): the extraction call
# took ~20 s after the narration finished, all of it waiting for the player. It commits as its own
# revision; the next turn or draft waits for it (`settle`). By (project, campaign).
_EXTRACTING: Dict[tuple, asyncio.Task] = {}
AFTER_TRIES = 3                          # commits that clash with a GM's change meanwhile, tried again


async def settle(tenant: Tenant, campaign_id: str) -> None:
    """Wait for a turn's late extraction on this campaign, if one is running. Its failure is its own."""
    task = _EXTRACTING.get((tenant.project_id, campaign_id))
    if task is not None and not task.done():
        try:
            await asyncio.shield(task)
        except Exception:                         # noqa: BLE001 - logged by the task; the turn goes on
            pass


async def _extract_after(tenant: Tenant, model: Model, campaign_id: str, p: Parts, g: Generated, c: Composed,
                         jobs, context_tokens: int):
    """Propose, check and commit what a stored turn changed, onto a fresh read: (report, state), or
    None when the turn was rolled back meanwhile or the commit kept clashing. Then the memory fold."""
    narration_id = next(e.id for e in c.events if e.type == "narration")
    try:
        proposal, raw, shift = await _extract(p, model, g.segments, g.player_input, g.lore_ids, turn_limits(p, g))
        for _ in range(AFTER_TRIES):
            fresh = load(tenant, campaign_id)
            timeline = await asyncio.to_thread(tenant.campaigns.read_timeline, campaign_id)
            if narration_id not in {e.id for e in timeline}:
                return None                       # rolled back: its changes are no one's now
            state = fresh.state
            lines = _turn_lines(fresh, state, g.player_input, c.segments)
            report, events = _changes(fresh, state, proposal, raw, c.speakers, lines, g.lore_ids, narration_id,
                                      turn_limits(p, g), shift)
            try:
                return report, await _store_turn(tenant, campaign_id, events, state, state.state_revision)
            except RevisionClash:
                continue
        log.warning("campaign %s: the turn's changes kept clashing; not stored", campaign_id)
        return None
    except Exception:                             # noqa: BLE001 - the turn itself is stored
        log.exception("campaign %s: the turn's late extraction failed", campaign_id)
        return None
    finally:
        if jobs is not None:
            jobs.spawn(tenant, model, campaign_id, context_tokens)


async def turn(tenant: Tenant, model: Model, campaign_id: str, input_text: str, direction: str = "",
               context_tokens: int = 8192, jobs=None, mode: str = "",
               changes_after: bool = False, retake: bool = False, to: str = "",
               actions: Optional[List[dict]] = None) -> AsyncIterator[dict]:
    """One turn: the player's action, then one narrator call that voices the scene. Yields
    {"token"} while the narration streams, then {"done", …} with the stored narration as
    speaker segments, or {"error"}. The action and the narration commit together, at the
    revision the turn started from.

    `generate` makes the narration and the extraction's proposal; `compose` decides what they
    change; then it commits. With `jobs`, a memory fold is started after the commit.

    With `changes_after` (Whimsy #126, opt-in so Mythwarden's turns are as they were), the turn
    commits without its changes and `done` comes at once, with `pending` true and no changes; the
    extraction runs after, commits as its own revision, and an {"update"} follows `done` on the same
    stream. A client that leaves after `done` doesn't stop it.

    With `retake`, Another take on the last turn (`generate`); a stopped or failed take stores nothing."""
    g = p = None
    with _Writing(tenant, campaign_id):
        async for item in generate(tenant, model, campaign_id, input_text, direction, context_tokens, jobs, mode,
                                   extract=not changes_after, retake=retake, to=to, actions=actions):
            if "generated" in item:
                g, p = item["generated"], item["parts"]
            else:
                yield item
                if "error" in item:
                    return
        try:
            p, c, state = await _commit_turn(tenant, campaign_id, p, g, changes_after)
        except StoreUnavailable:
            yield {"error": TURN_UNSAVED}
            return
        except RevisionClash:
            yield {"error": TURN_MOVED_ON}
            return
    if not changes_after:
        if jobs is not None:
            jobs.spawn(tenant, model, campaign_id, context_tokens)
        yield done_body(c, state, g.tidied, g.note, g.voice, retake=bool(g.replaces))
        return
    p.state = state                               # read against the cast as the turn left it
    task = asyncio.create_task(_extract_after(tenant, model, campaign_id, p, g, c, jobs, context_tokens))
    key = (tenant.project_id, campaign_id)
    _EXTRACTING[key] = task
    task.add_done_callback(lambda t: _EXTRACTING.pop(key, None) if _EXTRACTING.get(key) is t else None)
    yield done_body(c, state, g.tidied, g.note, g.voice, pending=True, retake=bool(g.replaces))
    got = await asyncio.shield(task)              # what the turn changed follows on the same stream
    if got is not None:
        yield update_body(*got)


# --------------------------------------------------------------------------
# Drafts: a turn the GM approves, edits or rejects (#34, MYTHWARDEN_GM_PLAN.md S-3)
# --------------------------------------------------------------------------
CHANGE_KINDS = ("time", "place", "arrived", "left", "found_out", "told", "feelings", "promote")
GM_WRITES_PLAYER = "The GM can't write the player's words."
DRAFT_MOVED_ON = "The campaign moved on since this draft: reject it and play the turn again."


def _clip(v, n: int = 160) -> str:
    return " ".join(str(v if v is not None else "").split())[:n]


def _proposal_items(proposal: Optional[dict]):
    """(kind, item) for each change the extraction proposed, in a stable order."""
    if not isinstance(proposal, dict):
        return
    for kind in CHANGE_KINDS:
        v = proposal.get(kind)
        if kind in ("time", "place"):
            if isinstance(v, str) and v.strip():
                yield kind, v
        elif isinstance(v, list):
            for item in v:
                yield kind, item
        if kind == "arrived":                # found only talked about (state.ask_here): shown to the GM as refused
            for item in proposal.get("only_named") or []:
                yield "only_named", item


def _summary(kind: str, item, p: Parts, titles: Dict[str, str]) -> str:
    pname = p.player.name or "the player"
    d = item if isinstance(item, dict) else {}
    if kind == "time":
        return f"Time: {_clip(item)}"
    if kind == "place":
        return f"Place: {_clip(item)}"
    if kind == "arrived":
        return f"{_clip(item, 60)} arrives"
    if kind == "left":
        return f"{_clip(item, 60)} leaves"
    if kind == "found_out":
        return f"{pname} finds out: {titles.get(str(item)) or _clip(item, 80)}"
    if kind == "told":
        return f"{_clip(d.get('who'), 60)} learns: {titles.get(str(d.get('fact'))) or _clip(d.get('fact'), 80)}"
    if kind == "feelings":
        return f"{_clip(d.get('from'), 60)} → {_clip(d.get('to'), 60)}: {_clip(d.get('note'), 120)}"
    if kind == "promote":
        why = _clip(d.get("why"), 120)
        return f"Suggest promoting {_clip(d.get('name'), 60)}" + (f": {why}" if why else "")
    return _clip(item)


def draft_changes(p: Parts, g: Generated) -> List[DraftChange]:
    """The draft's changes, one by one, each with a stable id and a line for the GM. A change the
    engine would refuse on its own is marked `rejected` with why, and can't be accepted."""
    titles = {e.id: e.name or e.id for e in _candidates(p, g.lore_ids)}
    out: List[DraftChange] = []
    count: Dict[str, int] = {}

    def add(kind, item, summary, rejected=""):
        n = count[kind] = count.get(kind, -1) + 1
        out.append(DraftChange(id=f"{kind}:{n}", kind=kind, summary=summary, item=item, rejected=rejected))

    # Voices the narration would add to the cast as ephemerals of this scene.
    _, _, cast_events = _cast_pass(p, p.state.model_copy(deep=True), g.segments, g.player_input, "")
    for ev in cast_events:
        if ev.type == "ephemeral_created":
            add("ephemeral", ev.payload["name"], f"New in this scene: {ev.payload['name']}")
    for kind, item in _proposal_items(g.proposal):
        c = compose(p, g, proposal={kind: item if kind in ("time", "place") else [item]})
        why = "" if c.report.accepted else (c.report.rejected[0]["reason"] if c.report.rejected
                                            else "it changes nothing")
        kind = "arrived" if kind == "only_named" else kind
        add(kind, item, _summary(kind, item, p, titles), why)
    return out


def _accepted(changes: List[DraftChange], accept: Optional[List[str]]) -> tuple[dict, frozenset, set]:
    """The proposal made of the accepted changes, the new voices that were refused, and the
    accepted ids. `accept` None = every change the engine would take."""
    ids = {c.id for c in changes if not c.rejected} if accept is None else set(accept)
    unknown = ids - {c.id for c in changes}
    if unknown:
        raise Refused(f"no such change in this draft: {', '.join(sorted(unknown))}")
    for c in changes:
        if c.id in ids and c.rejected:
            raise Refused(f"{c.summary}: can't be accepted ({c.rejected})")
    proposal: dict = {}
    for c in changes:
        if c.kind == "ephemeral" or c.id not in ids:
            continue
        if c.kind in ("time", "place"):
            proposal[c.kind] = c.item
        else:
            proposal.setdefault(c.kind, []).append(c.item)
    refused = frozenset(c.item for c in changes if c.kind == "ephemeral" and c.id not in ids)
    return proposal, refused, ids


def _moved_on(tenant: Tenant, campaign_id: str, base: int, current: int) -> bool:
    """Whether the campaign moved on since `base` with anything but the memory job's events (D-6):
    folds and scene records touch only memory fields, so a turn or draft is composed again over them."""
    if current == base:
        return False
    return any(e.type not in memory_mod.MEMORY_EVENTS for e in tenant.campaigns.read_events(campaign_id)
               if e.revision > base)


def _generated(d: Draft) -> Generated:
    return Generated(**d.generated)


def draft_view(tenant: Tenant, d: Draft, current: Optional[int] = None) -> dict:
    """A draft for the GM, without what the model wrote before it was guarded."""
    if current is None:
        state = tenant.campaigns.load_state(d.campaign_id)
        current = state.state_revision if state else d.base_revision
    body = d.model_dump(exclude={"generated"})
    body["note"] = d.generated.get("note", "")
    body["tidied"] = d.generated.get("tidied", False)
    body["text"] = narrator.join_segments(d.segments)
    body["voice"] = d.generated.get("voice", "")
    body["stale"] = _moved_on(tenant, d.campaign_id, d.base_revision, current)
    return body


def open_draft(tenant: Tenant, campaign_id: str) -> Optional[Draft]:
    found = tenant.campaigns.list_drafts(campaign_id)
    return found[0] if found else None


async def draft_turn(tenant: Tenant, model: Model, campaign_id: str, input_text: str, direction: str = "",
                     context_tokens: int = 8192, jobs=None, mode: str = "", to: str = "",
                     actions: Optional[List[dict]] = None) -> AsyncIterator[dict]:
    """A turn the GM decides on: the same model calls as a turn, kept as a draft and not committed.
    Yields {"token"}, then {"done", "draft_id", …} as `draft_view`, or {"error"}."""
    if open_draft(tenant, campaign_id) is not None:
        raise Refused(DRAFT_OPEN)
    g = p = None
    with _Writing(tenant, campaign_id):
        async for item in generate(tenant, model, campaign_id, input_text, direction, context_tokens, jobs, mode,
                                   to=to, actions=actions):
            if "generated" in item:
                g, p = item["generated"], item["parts"]
            else:
                yield item
                if "error" in item:
                    return
    d = Draft(campaign_id=campaign_id, base_revision=g.base_revision, input=g.input_text,
              direction=direction or "", mode=mode or "", segments=g.segments, changes=draft_changes(p, g),
              generated=dataclasses.asdict(g))
    try:
        d = await asyncio.to_thread(tenant.campaigns.save_draft, d)
    except Refused as exc:
        yield {"error": str(exc)}
        return
    except StoreUnavailable:
        yield {"error": "the draft couldn't be saved, because the campaign database can't be reached. Send it again"}
        return
    yield {"done": True, "draft_id": d.id, **draft_view(tenant, d, g.base_revision)}


def _plain(segments: List[dict]) -> List[dict]:
    return [{"speaker": (x.get("speaker") or "").strip(), "member_id": (x.get("member_id") or "").strip(),
             "text": (x.get("text") or "").strip()} for x in segments if (x.get("text") or "").strip()]


def _gm_segments(p: Parts, segments: List[dict]) -> List[dict]:
    """The GM's edit of a draft's narration, checked: never the player's words."""
    mine = {"player", p.player.id} | narrator.player_ids(p.state) | set(p.players)
    pnames = {(pc.name or "").strip().lower() for pc in p.players.values()} | {(p.player.name or "").strip().lower()}
    out = _plain(segments)
    for seg in out:
        speaker, mid = seg["speaker"], seg["member_id"]
        if mid in mine or (speaker and (speaker.lower() in pnames or cast_mod.match(p.state, speaker) in mine)):
            raise Refused(GM_WRITES_PLAYER)
        if mid and mid not in p.state.cast:
            raise Refused(f"no cast member {mid}")
    if not out:
        raise Refused("the narration is empty")
    return out


async def approve(tenant: Tenant, model: Model, campaign_id: str, draft_id: str,
                  segments: Optional[List[dict]] = None, accept: Optional[List[str]] = None,
                  context_tokens: int = 8192, jobs=None) -> dict:
    await settle(tenant, campaign_id)            # a turn's late changes first
    with _Writing(tenant, campaign_id):
        return await _approve(tenant, model, campaign_id, draft_id, segments, accept, context_tokens, jobs)


async def _approve(tenant: Tenant, model: Model, campaign_id: str, draft_id: str,
                   segments: Optional[List[dict]], accept: Optional[List[str]],
                   context_tokens: int, jobs) -> dict:
    """Commit a draft: the GM's edit of its narration (re-guarded) and only the changes they
    accepted. Over memory folds it composes onto the current state (D-6); anything else is a clash.
    Returns a turn's `done` body with `draft_id`."""
    d = tenant.campaigns.load_draft(campaign_id, draft_id)
    if d is None:
        raise NotFound("draft not found")
    p = load(tenant, campaign_id)
    revision = p.state.state_revision
    if _moved_on(tenant, campaign_id, d.base_revision, revision):
        raise RevisionClash(DRAFT_MOVED_ON)
    g = _generated(d)
    proposal, refused, ids = _accepted(d.changes, accept)
    tidied, edited = g.tidied, False
    if segments is not None:
        segments = _gm_segments(p, segments)
        edited = segments != _plain(d.segments)
    if edited:
        if jobs is not None:
            await jobs.step_aside()
        segments, more = await guard.guard_segments(model, segments, _personas(p), action=g.player_input,
                                                     state=p.state, judge=p.campaign.options.guard,
                                                     actions=_own_actions(g.actions) if len(p.players) > 1 else None)
        tidied = tidied or more
        if not segments:
            raise Refused("nothing is left of the narration once the player's part is taken out")
    c = compose(p, g, segments if edited else None, proposal, refused,
                provenance={"draft": d.id, "edited": edited,
                            "refused": [x.id for x in d.changes if x.id not in ids]})
    state = await _store_turn(tenant, campaign_id, c.events, c.state, revision)
    tenant.campaigns.delete_draft(campaign_id, d.id)
    if jobs is not None:
        jobs.spawn(tenant, model, campaign_id, context_tokens)
    return {**done_body(c, state, tidied, g.note, g.voice), "draft_id": d.id}


async def gm_narration(tenant: Tenant, model: Model, campaign_id: str, segments: List[dict],
                       extract: bool = False, context_tokens: int = 8192, jobs=None) -> dict:
    await settle(tenant, campaign_id)            # a turn's late changes first
    with _Writing(tenant, campaign_id):
        return await _gm_narration(tenant, model, campaign_id, segments, extract, context_tokens, jobs)


async def _gm_narration(tenant: Tenant, model: Model, campaign_id: str, segments: List[dict],
                        extract: bool, context_tokens: int, jobs) -> dict:
    """Narration the GM writes (#34), committed as a turn with `source: "gm"`. Never the player's
    words; the GM's own are not guarded. Its speakers come into the scene and meet the player, and
    an unknown name becomes an ephemeral, as in a turn. With `extract`, the extraction proposes
    what else changed and the engine checks it; otherwise nothing else changes (D-7)."""
    p = load(tenant, campaign_id)
    revision = p.state.state_revision
    segments = _gm_segments(p, segments)
    _young(p, narrator.join_segments(segments))
    proposal, raw_proposal, lore_ids = None, "", []
    if extract:
        text = narrator.join_segments(segments)
        lore_ids = [x["id"] for x in narrator.compile_turn(scene_for(p, tenant, text), context_tokens).lore]
        if jobs is not None:
            await jobs.step_aside()
        proposal, raw_proposal, _ = await _extract(p, model, segments, "", lore_ids)
    g = Generated(base_revision=revision, input_text="", player_input="", note="", raw="", segments=segments,
                  tidied=False, lore_ids=lore_ids, prompt_tokens=0, proposal=proposal, raw_proposal=raw_proposal)
    c = compose(p, g, source="gm", provenance={"extract": extract})
    state = await _store_turn(tenant, campaign_id, c.events, c.state, revision)
    if jobs is not None:
        jobs.spawn(tenant, model, campaign_id, context_tokens)
    return done_body(c, state, False, "")


def reject(tenant: Tenant, campaign_id: str, draft_id: str) -> bool:
    load(tenant, campaign_id)
    if not tenant.campaigns.delete_draft(campaign_id, draft_id):
        raise NotFound("draft not found")
    return True


# --------------------------------------------------------------------------
# Help for the player: Write for me, suggested moves, a recap (#33, MYTHWARDEN_GM_PLAN.md S-7)
# --------------------------------------------------------------------------
ASSIST_TIMEOUT_S = 60.0
ASSIST_BUSY = "a turn is being written for this campaign: try again when it's done"
_recaps = assist_mod.RecapCache()


async def _ask(model: Model, prompt: str, params: dict) -> str:
    try:
        return await asyncio.wait_for(model.generate_answer(prompt, params), ASSIST_TIMEOUT_S)
    except asyncio.TimeoutError:
        raise Refused("the model didn't answer in time: try again")


async def _chat(model: Model, messages: List[dict], max_tokens: int) -> str:
    async def collect() -> str:
        out = ""
        async for tok in model.chat_generate_stream(messages, {**ASSIST_PARAMS, "max_tokens": max_tokens}):
            if isinstance(tok, str):
                out += tok
        return out
    try:
        return await asyncio.wait_for(collect(), ASSIST_TIMEOUT_S)
    except asyncio.TimeoutError:
        raise Refused("the model didn't answer in time: try again")


ASSIST_ECHO = "the model answered with its instructions instead: try again"
# A turn's and Write for me's errors a player may read as they are (#35 D-8, #156); any other reason is the GM's.
PLAYER_ERRORS = (EMPTY_NARRATION, TURN_UNSAVED, TURN_MOVED_ON, ASSIST_ECHO, minors.REFUSED)


def _player_context(tenant: Tenant, p: Parts, player_id: str = "") -> str:
    from campaign import player_view as pv
    scene = narrator.CampaignScene(world=p.world, player=p.player, state=p.state, templates=p.templates,
                                   events=[], player_input="", scenario=p.scenario)
    pc, mid = viewer(p, player_id)
    events = pv.seen_events(tenant.campaigns.read_timeline(p.campaign.id), p.state, mid)
    return assist_mod.player_context(p.state, pc, events, narrator.all_lore(scene), narrator.member_templates(scene),
                                     mid)


def _young(p: Parts, text: str = "") -> List[str]:
    """The minors in the scene, for help outside a turn; refused when what the player asks for crosses the line."""
    names = narrator.minors_here(narrator.CampaignScene(world=p.world, player=p.player, state=p.state, templates=p.templates,
                                                        events=[], player_input="", scenario=p.scenario,
                                                        players=list(p.players.values())))
    if names and minors.crosses(text):
        raise Refused(minors.REFUSED)
    return names


def _with_rule(messages: List[dict], young: List[str]) -> List[dict]:
    if not young:
        return messages
    return [*messages[:-1], {**messages[-1], "content": f"{messages[-1]['content']}\n[{minors.rule(young)}]"}]


async def assist(tenant: Tenant, model: Model, campaign_id: str, kind: str, input_text: str = "",
                 jobs=None, player_id: str = "") -> dict:
    """"Write for me" (`write`: the player character's next move, within `control`, never sent) or
    `suggest` (3 short next moves). Built from the player's view only; nothing is stored.
    Refused while a turn for the campaign is being written (D-10)."""
    if kind not in assist_mod.KINDS:
        raise Refused("kind is write or suggest")
    p = assist_parts(tenant, campaign_id, kind, player_id)
    young = _young(p, input_text or "")
    if jobs is not None:
        await jobs.step_aside()
    context = _player_context(tenant, p, player_id)
    p = dataclasses.replace(p, player=viewer(p, player_id)[0])
    if kind == "write":
        messages = _with_rule(assist_mod.write_messages(context, p.player, input_text or ""), young)
        for _ in range(2):                         # one retry when the rules come back instead
            text = assist_mod.tidy_write(await _chat(model, messages, WRITE_TOKENS), p.player)
            if young and minors.crosses(text):
                raise Refused(minors.REFUSED)
            if text and not assist_mod.echoes(text):
                return {"kind": kind, "text": text}
        raise Refused(ASSIST_ECHO)
    answer = await _chat(model, _with_rule(assist_mod.suggest_messages(context, p.player), young), 160)
    return {"kind": kind, "suggestions": [s for s in assist_mod.parse_suggestions(answer)
                                          if not (young and minors.crosses(s))]}


def assist_parts(tenant: Tenant, campaign_id: str, kind: str = "write", player_id: str = "") -> Parts:
    """The campaign, once help of this kind may be given: Write for me only within `control` (the viewer's,
    with several players), and nothing while a turn for the campaign is being written."""
    p = load(tenant, campaign_id)
    if kind == "write" and not assist_mod.allowed(viewer(p, player_id)[0]):
        raise Refused(assist_mod.WRITE_OFF)
    if writing(tenant, campaign_id):
        raise Refused(ASSIST_BUSY)
    return p


WRITE_TOKENS = 200


async def write_stream(tenant: Tenant, model: Model, p: Parts, input_text: str = "",
                       jobs=None, player_id: str = "") -> AsyncIterator[dict]:
    """Write for me, streamed (WHIMSY_FRONTEND_PLAN.md D-4): `token` items as the model writes, then
    the tidied text, which the client keeps in place of what streamed. An answer that echoes the rules
    sends `retry` and is written once more; a second echo is an `error`. Nothing is stored."""
    try:
        young = _young(p, input_text or "")
    except Refused as exc:
        yield {"error": str(exc)}
        return
    if jobs is not None:
        await jobs.step_aside()
    context = _player_context(tenant, p, player_id)
    p = dataclasses.replace(p, player=viewer(p, player_id)[0])
    messages = _with_rule(assist_mod.write_messages(context, p.player, input_text or ""), young)
    params = {**ASSIST_PARAMS, "max_tokens": WRITE_TOKENS}
    for attempt in range(2):
        if attempt:
            yield {"retry": {"echo": True}}
        out = ""
        try:
            async for tok in model.chat_generate_stream(messages, params):
                if isinstance(tok, str) and tok:
                    out += tok
                    if young and minors.crosses(out):
                        yield {"error": minors.REFUSED}
                        return
                    yield {"token": tok}
        except Exception as exc:          # an error event, as a turn's model failure is (#156), not a broken stream
            yield {"error": str(exc)}
            return
        text = assist_mod.tidy_write(out, p.player)
        if text and not assist_mod.echoes(text):
            yield {"text": text}
            return
    yield {"error": ASSIST_ECHO}


async def recap(tenant: Tenant, model: Model, campaign_id: str, through_seq: Optional[int] = None,
                jobs=None, player_id: str = "") -> dict:
    """The story as the player saw it (export.PLAYER_EVENTS) through `through_seq`, in at most
    300 words, made only from those events' text. Cached by what it was made from."""
    from campaign import player_view as pv
    p = load(tenant, campaign_id)
    pc, mid = viewer(p, player_id)
    events = [e for e in pv.seen_events(tenant.campaigns.read_timeline(campaign_id), p.state, mid)
              if through_seq is None or e.seq <= through_seq]
    shown = [e for e in events if e.type in assist_mod.PLAYER_EVENTS]
    through = shown[-1].seq if shown else 0
    lines = assist_mod.story_lines(shown, pc, p.state)
    if not lines:
        return {"recap": "", "through_seq": through, "cached": False}
    key = (tenant.project_id, campaign_id, through, tuple(e.id for e in shown))
    hit = _recaps.get(key)
    if hit is not None:
        return {"recap": hit, "through_seq": through, "cached": True}
    if jobs is not None:
        await jobs.step_aside()
    answer = await _ask(model, assist_mod.recap_prompt(lines, pc),
                        {"max_length": 450, "temperature": 0.3, "top_p": 0.9, "rep_pen": 1.05})
    text = assist_mod.words(" ".join(assist_mod.unwrap(answer).split()))
    if text:
        _recaps.put(key, text)
    return {"recap": text, "through_seq": through, "cached": False}


# --------------------------------------------------------------------------
# Reading, saves and export
# --------------------------------------------------------------------------
def view(tenant: Tenant, campaign_id: str) -> dict:
    """What the player may see: the campaign, its state without hidden ids and others'
    knowledge, and the story so far. `beats`: the scene buttons, the built-in ones and the scenario's own
    (Whimsy #58); a client sends a button's `direction` as the turn's."""
    from campaign import export as export_mod, knowledge
    p = load(tenant, campaign_id)
    return {"campaign": p.campaign.model_dump(), "world": {"id": p.world.id, "name": p.world.name},
            "state": knowledge.player_view(p.state, p.player),
            "events": export_mod.player_events(tenant.campaigns.read_timeline(campaign_id)),
            "beats": scene_limits.beats(p.scenario),
            "drift": standing_drift(tenant.campaigns.read_timeline(campaign_id)),
            "retake_id": _retake_id(tenant.campaigns.read_timeline(campaign_id))}


def player_view(tenant: Tenant, campaign_id: str, player_id: str = "") -> dict:
    """What a player who isn't the author may see (#35, campaign/player_view.py); `view` is the author's.
    With several players, `player_id`'s (D-12)."""
    from campaign import player_view as pv
    p = load(tenant, campaign_id)
    pc, mid = viewer(p, player_id)
    scene = narrator.CampaignScene(world=p.world, player=p.player, state=p.state, templates=p.templates,
                                   events=[], player_input="", scenario=p.scenario)
    return pv.view(p.campaign, p.world, p.state, pc, p.templates,
                   tenant.campaigns.read_timeline(campaign_id), narrator.all_lore(scene, whole_cast=True), mid)


def story_told(tenant: Tenant, campaign_id: str, secrets: bool = False, player_id: str = "") -> dict:
    """What the storyteller has revealed (STORY_CIRCLE_PLAN.md S-7), or with `secrets` its circles whole."""
    p = load(tenant, campaign_id)
    _, mid = viewer(p, player_id) if player_id or not secrets else (None, None)
    out = {"mode": p.campaign.options.story,
           **story_mod.revealed(p.state, tenant.campaigns.read_timeline(campaign_id), mid)}
    return {**out, "circles": [c.model_dump() for c in p.state.circles]} if secrets else out


def timeline(tenant: Tenant, campaign_id: str, secrets: bool = False, player_id: str = "") -> dict:
    """The era's events: those that have passed and the player's character may know, and in `coming` those they were
    told of beforehand; or with `secrets` every one."""
    p = load(tenant, campaign_id)
    out = {"on": p.state.on, "starts": p.world.starts, "ends": p.world.ends}
    if secrets:
        return {**out, "events": timeline_mod.whole(p.world.timeline, p.state)}
    pc, mid = viewer(p, player_id)
    first = p.state.player()
    who = (p.state, mid or (first.id if first else ""), p.templates, pc)
    return {**out, "events": timeline_mod.told(p.world.timeline, *who),
            "coming": timeline_mod.ahead(p.world.timeline, *who)}


def mark_event(tenant: Tenant, campaign_id: str, event_id: str, req: EventMarkRequest, secrets: bool = False) -> dict:
    """Set what became of an event (D-10). Without `secrets` only one whose day has passed: that another exists
    isn't said."""
    p = load(tenant, campaign_id)
    e = next((e for e in p.world.timeline if e.id == event_id and e.enabled), None)
    if e is None or not (secrets or timeline_mod.passed(e, p.state)):
        raise NotFound("no such event has happened yet" if not secrets else "event not found")
    revision = p.state.state_revision if req.revision is None else req.revision
    state = p.state.model_copy(deep=True)
    state.timeline.pop(event_id, None)
    if req.status:
        state.timeline[event_id] = EventMark(status=req.status, note=req.note, on=state.on, by="player")
    timeline_mod.settle(state, p.world.timeline)
    ev = Event(type="timeline_marked", source="player", payload={"event_id": event_id, "status": req.status})
    state = tenant.campaigns.commit(campaign_id, [ev], state, revision)
    return {"event": timeline_mod.row(e, state), "revision": state.state_revision}


def _retake_id(events: List[Event]) -> str:
    """The turn Another take would replace, or "" (Whimsy #58's `retake_id`): the last model narration,
    unless anything but its own changes and the memory job's events came after it."""
    last = next((e for e in reversed(events) if e.type == "narration" and e.source == "model"), None)
    if last is None:
        return ""
    own = {e.revision for e in events if e.type == "state_update" and e.payload.get("turn") == last.id}
    later = any(e.revision > last.revision and e.revision not in own and e.type not in memory_mod.MEMORY_EVENTS
                for e in events)
    return "" if later else last.id


def export(tenant: Tenant, campaign_id: str, secrets: bool = False) -> dict:
    """The `whimsy_cast` file (campaign/export.py). The player's view unless `secrets`."""
    from campaign import export as export_mod
    p = load(tenant, campaign_id)
    scene = narrator.CampaignScene(world=p.world, player=p.player, state=p.state, templates=p.templates,
                                   events=[], player_input="", scenario=p.scenario)
    return export_mod.export(p.campaign, p.state, tenant.campaigns.read_timeline(campaign_id), p.world, p.player,
                             p.scenario, p.templates, narrator.all_lore(scene), secrets=bool(secrets))


def checkpoint(tenant: Tenant, campaign_id: str, label: str = "") -> int:
    """Keep the current state for good, with a label ("Before the vault")."""
    load(tenant, campaign_id)
    return tenant.campaigns.checkpoint(campaign_id, (label or "").strip()[:80])


def checkpoints(tenant: Tenant, campaign_id: str) -> list:
    """Revisions that can be rolled back to or branched from, newest first."""
    load(tenant, campaign_id)
    return tenant.campaigns.checkpoint_list(campaign_id)


def rollback(tenant: Tenant, campaign_id: str, revision: int, expected_revision: Optional[int] = None) -> int:
    """Back to an earlier revision. Nothing is deleted: the later events are undone (left out
    of the story and the prompts), and a branch can still be made from them."""
    from campaign.ports import CampaignError
    p = load(tenant, campaign_id)
    expected = p.state.state_revision if expected_revision is None else expected_revision
    if any(e.revision > revision for e in _moves(tenant, campaign_id)):
        raise Refused("this campaign has moved to another world or story since then, so it can't go back to before "
                      "that. A branch from that point plays on in the old one")
    try:
        return tenant.campaigns.rollback(campaign_id, revision, expected).state_revision
    except RevisionClash:
        raise
    except CampaignError as exc:
        raise Refused(str(exc))


MOVE_BUSY = "a turn is being written for this campaign: move it when it's done"


def _moves(tenant: Tenant, campaign_id: str) -> List[Event]:
    """The campaign's moves to another world or story, oldest first."""
    return [e for e in tenant.campaigns.read_timeline(campaign_id) if e.type == "campaign_moved"]


def _day_there(state: WorldState, world: World, scenario: Optional[Scenario], given: str) -> str:
    """The day a campaign moves to: the one given, else its own when the world has it, else where that story starts."""
    try:
        on = calendar.iso(given)
    except ValueError:
        raise Refused("the day is written like 1994-10-04")
    fits = state.on and (not world.starts or state.on >= world.starts) and (not world.ends or state.on <= world.ends)
    return on or (state.on if fits else "") or (scenario.starts_on if scenario else "") or world.starts or state.on


def move(tenant: Tenant, campaign_id: str, req: MoveRequest) -> dict:
    """The campaign plays on in another world or story (WORLD_ERAS_PLAN.md S-8). Its cast, relationships, memories
    and story aren't touched; what its members know is matched by lore id."""
    p, cat = load(tenant, campaign_id), tenant.catalog
    if writing(tenant, campaign_id):
        raise Refused(MOVE_BUSY)
    world = cat.worlds.get(req.world_id)
    if world is None:
        raise NotFound("world not found")
    if world.kind == "setting":
        raise Refused("a setting isn't played in: pick one of its worlds")
    scenario = cat.scenarios.get(req.scenario_id) if req.scenario_id else None
    if req.scenario_id and scenario is None:
        raise NotFound("scenario not found")
    if scenario is not None and scenario.world_id != world.id:
        raise Refused("that scenario belongs to another world")
    if (world.id, req.scenario_id) == (p.campaign.world_id, p.campaign.scenario_id):
        raise Refused("the campaign is already there")
    world = layers.composed(tenant, world, scenario)
    state = p.state.model_copy(deep=True)
    if on := _day_there(state, world, scenario, req.on):
        if not state.on:                                   # its first day: as in change_scene, and in start
            state.date = calendar.time_of(state.date, on)
            if state.scene_records:
                state.timeline_through = state.scene_records[-1].through_seq
        state.on = on
        timeline_mod.settle(state, world.timeline)
    world = layers.without_played(world, [pc for pc in p.pcs() if pc.id in state.cast and state.cast[pc.id].template_id])
    theirs = list(dict.fromkeys(world.cast + (scenario.members if scenario else [])))
    templates = {**p.templates, **{t: x for t in theirs if (x := cat.templates.get(t)) is not None}}
    here = narrator.CampaignScene(world=p.world, player=p.player, state=p.state, templates=p.templates,
                                  events=[], player_input="", scenario=p.scenario)
    there = narrator.CampaignScene(world=world, player=p.player, state=state, templates=templates,
                                   events=[], player_input="", scenario=scenario)
    held = {e.id for e in narrator.all_lore(there, whole_cast=True)}
    by_member = narrator.member_templates(here)
    people = {knowledge.EVERYONE, *p.state.cast}
    lore = list(dict.fromkeys(e.name or e.id for e in narrator.all_lore(here, whole_cast=True)
                              if e.id not in held and people & knowledge.knowers(e, p.state, by_member, p.player)))
    cast = [m.display_name for m in state.cast.values()
            if m.template_id and m.role != "player" and m.status == "active" and m.template_id not in theirs]
    out = {"moved": False, "on": state.on, "revision": p.state.state_revision, "lore_missing": lore, "cast_missing": cast}
    if req.dry_run:
        return out
    if lore and not req.force:
        raise Refused(f"{len(lore)} thing(s) known in this campaign aren't there: {', '.join(lore[:5])}"
                      f"{', …' if len(lore) > 5 else ''}. Send force to move it anyway")
    place = {"world_id": req.world_id, "scenario_id": req.scenario_id}
    ev = Event(type="campaign_moved", source="player", payload={
        "from": {"world_id": p.campaign.world_id, "scenario_id": p.campaign.scenario_id}, "to": place, "on": state.on,
        "lore_missing": lore, **({"scenario": scenario_copy(scenario, templates)} if scenario else {})})
    revision = p.state.state_revision if req.revision is None else req.revision
    state = tenant.campaigns.commit(campaign_id, [ev], state, revision, place=place)
    return {**out, "moved": True, "revision": state.state_revision}


def set_options(tenant: Tenant, campaign_id: str, req: CampaignOptionsRequest) -> dict:
    """How the campaign's turns are written (Whimsy #58): reply length, the guard and whether the
    character spoken to answers. Only what is
    given changes; the campaign document, not its state, so no revision."""
    camp = tenant.campaigns.load_campaign(campaign_id)
    if camp is None:
        raise NotFound("campaign not found")
    opts = camp.options.model_dump() | {k: v for k, v in req.model_dump().items() if v is not None}
    camp.options = CampaignOptions(**opts)
    tenant.campaigns.save_campaign(camp)
    return camp.options.model_dump()


def summaries(tenant: Tenant, campaign_id: str) -> dict:
    """The story summary now and the earlier ones kept (Whimsy #103), oldest first, by index."""
    st = load(tenant, campaign_id).state
    return {"current": {"summary": st.session_summary, "through": st.summary_through},
            "history": [{"index": i, **v.model_dump()} for i, v in enumerate(st.summary_history)],
            "revision": st.state_revision}


def restore_summary(tenant: Tenant, campaign_id: str, index: int, expected_revision: Optional[int] = None) -> dict:
    """Put an earlier summary back (Whimsy #103). The current one goes into the history, so this can
    be undone; turns after the restored one's end are verbatim again until the next fold."""
    p = load(tenant, campaign_id)
    revision = p.state.state_revision if expected_revision is None else expected_revision
    state = p.state.model_copy(deep=True)
    try:
        version = memory_mod.restore_summary(state, index)
    except IndexError:
        raise NotFound("that summary isn't kept any more")
    ev = Event(type="summary_restored", source="player",
               payload={"through": version.through, "at": version.at, "source": version.source})
    state = tenant.campaigns.commit(campaign_id, [ev], state, revision)
    return {"revision": state.state_revision, "through": state.summary_through}


async def rebuild_memory(tenant: Tenant, model: Model, campaign_id: str, context_tokens: int,
                         dry_run: bool = False, force: bool = False) -> dict:
    """Make a campaign's memory again from its event log (Whimsy #102): the summary, member notes
    and scene records, with the code as it is now, committed as one revision marked as a rebuild.
    Refused when the result covers fewer turns than what's stored (unless `force`); a clash when the
    campaign changed meanwhile. The summary it replaces is kept and can be put back, and a rollback
    to the revision before undoes it all. The caller keeps the memory job off meanwhile."""
    p = load(tenant, campaign_id)
    state, events = p.state, tenant.campaigns.read_timeline(campaign_id)
    new = await memory_mod.rebuild(model, state, events, p.player, context_tokens)
    names = {mid: m.display_name for mid, m in state.cast.items()}
    report = {
        "summary": {"before": {"through": state.summary_through, "chars": len(state.session_summary)},
                    "after": {"through": new.summary_through, "chars": len(new.session_summary)},
                    "text": new.session_summary},
        "notes": {names.get(mid, mid): {"before": len(state.memories.get(mid, [])), "after": len(new.memories.get(mid, []))}
                  for mid in sorted(set(state.memories) | set(new.memories), key=lambda m: names.get(m, m))},
        "scene_records": {"before": len(state.scene_records), "after": len(new.scene_records)},
        "written": False, "revision": state.state_revision}
    if dry_run:
        return report
    if new.summary_through < state.summary_through and not force:
        raise Refused("the rebuild covers fewer turns than what's stored (a fold failed?); nothing written. "
                      "Check the model and run it again, or force it")
    fresh = tenant.campaigns.load_state(campaign_id)
    if fresh is None or fresh.state_revision != state.state_revision:
        raise RevisionClash("the campaign changed while its memory was rebuilt (a turn was played?); "
                            "nothing written. Run it again when it's quiet")
    memory_mod.keep_summary(fresh, "rebuild")           # the one it replaces can be put back
    for k in memory_mod.REBUILT_FIELDS:
        setattr(fresh, k, getattr(new, k))
    ev = Event(type="memory_folded", source="system", participants=list(new.memories),
               payload={"from_seq": 1, "through_seq": new.summary_through,
                        "members": {m: [n.text for n in ns] for m, ns in new.memories.items()}},
               provenance={"rebuilt": "memory/rebuild"})
    after = tenant.campaigns.commit(campaign_id, [ev], fresh, fresh.state_revision)
    return {**report, "written": True, "revision": after.state_revision}


def _joins_as(tenant: Tenant, p: Parts, state: WorldState, pc: PlayerCharacter, mid: str) -> Optional[Template]:
    """The template a joining player plays, or None. Refused when they are in the campaign already."""
    if not pc.template_id:
        return None
    for x in state.cast.values():
        if x.id != mid and x.template_id == pc.template_id:
            if x.role != "player":
                raise Refused("they are already in this story")
            if x.status == "active":
                raise Refused(PLAYED)
    raw = tenant.catalog.worlds.get(p.campaign.world_id)
    there = _people_of(raw, p.scenario) if raw is not None else set()
    return tenant.catalog.templates.get(pc.template_id) if pc.template_id in there else None


def add_player(tenant: Tenant, campaign_id: str, player_id: str, revision: Optional[int] = None) -> dict:
    """A player character joins the campaign, present in the scene (SEVERAL_PLAYERS_PLAN.md D-14). One who left
    comes back as the member they were. The cast is committed first and the campaign's `player_ids` saved after,
    so a call repeated after a failure between the two finishes the job."""
    p = load(tenant, campaign_id)
    pc = tenant.catalog.players.get(player_id)
    if pc is None:
        raise NotFound("player character not found")
    camp = p.campaign
    state = p.state.model_copy(deep=True)
    mid = member_of(camp, state, pc.id)                # a branch's copy comes back as the member it plays
    m = state.cast.get(mid)
    if m is not None and m.role != "player":
        raise Refused(f"{pc.name or pc.id} can't play: the id is already in the cast")
    active = m is not None and m.status == "active"
    if active and pc.id in camp.player_ids:
        raise Refused(f"{pc.name or pc.id} already plays in this campaign")
    if not active and len(state.players()) >= PLAYERS_MAX:
        raise Refused(f"a campaign has at most {PLAYERS_MAX} players")
    if not active:
        plays = _joins_as(tenant, p, state, pc, mid)
        if m is None:
            state.cast[pc.id] = _player_member(pc)
            if plays is not None:
                cast_mod.play(state.cast[pc.id], plays)
                cast_mod.known_as(state, p.templates, pc.id, plays)
        else:
            m.status, m.presence, m.display_name = "active", "present", pc.name or m.display_name
        ev = Event(type="cast_changed", source="player", participants=[mid],
                   payload={"member_id": mid, "action": "join", "name": pc.name or "Player"})
        state = tenant.campaigns.commit(campaign_id, [ev], state,
                                        p.state.state_revision if revision is None else revision)
    if pc.id not in camp.player_ids:
        tenant.campaigns.save_campaign(camp.model_copy(update={"player_ids": camp.player_ids + [pc.id]}))
    return {"member": state.cast[mid].model_dump(), "revision": state.state_revision,
            "player_ids": tenant.campaigns.load_campaign(campaign_id).player_ids}


def remove_player(tenant: Tenant, campaign_id: str, player_id: str, revision: Optional[int] = None) -> dict:
    """A player character leaves (D-14): their member is marked `left` and absent, and keeps their history and what
    they knew. The first player is the campaign's `player_id`, and can't leave."""
    p = load(tenant, campaign_id)
    camp = p.campaign
    if player_id == camp.player_id:
        raise Refused("the first player can't leave")
    if player_id not in camp.player_ids:
        raise NotFound("that player character doesn't play in this campaign")
    state = p.state.model_copy(deep=True)
    m = state.player_member(member_of(camp, state, player_id))
    if m is not None and m.status == "active":
        m.status, m.presence = "left", "absent"
        ev = Event(type="cast_changed", source="player", participants=[m.id],
                   payload={"member_id": m.id, "action": "leave", "name": m.display_name})
        state = tenant.campaigns.commit(campaign_id, [ev], state,
                                        p.state.state_revision if revision is None else revision)
    tenant.campaigns.save_campaign(camp.model_copy(update={"player_ids": [x for x in camp.player_ids if x != player_id]}))
    return {"revision": state.state_revision, "player_ids": tenant.campaigns.load_campaign(campaign_id).player_ids}


def branch(tenant: Tenant, campaign_id: str, revision: int, name: str = "", scenario_id: str = "",
           player_id: str = "", players: Optional[Dict[str, str]] = None) -> Parts:
    """A new campaign from this one's state at a revision: the same world, its own state from there
    on. It reads `scenario_id` and `player_id` when given (#34: a client's own copies, so the two
    campaigns don't share them), else the original's. The original is untouched.

    The cast is the original's at that revision, the player's member included: a given player
    character is meant as the same character (a copy), and isn't renamed in the cast.

    `players` maps any of the campaign's player characters to the branch's own (#6); the copy plays the
    original's member (`Campaign.played_by`)."""
    from campaign.ports import CampaignError
    p = load(tenant, campaign_id)
    # From before a move, it plays where the campaign was then (WORLD_ERAS_PLAN.md S-8).
    moved = next((e.payload["from"] for e in _moves(tenant, campaign_id) if e.revision > revision), None)
    place = moved or {"world_id": p.campaign.world_id, "scenario_id": p.campaign.scenario_id}
    if moved and tenant.catalog.worlds.get(place["world_id"]) is None:
        raise Refused("the world this campaign was in then was deleted")
    if scenario_id:
        sc = tenant.catalog.scenarios.get(scenario_id)
        if sc is None:
            raise NotFound("scenario not found")
        if sc.world_id and sc.world_id != place["world_id"]:
            raise Refused("that scenario is for another world")
    camp = p.campaign
    swap = dict(players or {})
    if player_id:
        if swap.get(camp.player_id, player_id) != player_id:
            raise Refused("player_id and players give the first player two copies")
        swap[camp.player_id] = player_id
    for old, now in swap.items():
        if old not in camp.player_ids:
            raise NotFound(f"{old} doesn't play in this campaign")
        if not now or tenant.catalog.players.get(now) is None:
            raise NotFound("player character not found")
    ids = [swap.get(x, x) for x in camp.player_ids]
    if len(set(ids)) != len(ids):
        raise Refused("a player character can play only one part in a campaign")
    played = {mid: pid for mid, pid in camp.played_by.items() if pid not in swap}
    for old, now in swap.items():
        if old != camp.player_id:                        # the first plays the first player member anyway
            played[member_of(camp, p.state, old)] = now
    new = Campaign(name=(name or "").strip()[:120] or f"{camp.name} (branch)", project_id=tenant.project_id,
                   world_id=place["world_id"], scenario_id=scenario_id or place["scenario_id"],
                   player_id=ids[0], player_ids=ids, played_by=played,
                   options=CampaignOptions(story=camp.options.story, story_want=camp.options.story_want))
    try:
        tenant.campaigns.branch(campaign_id, revision, new)
    except CampaignError as exc:
        raise Refused(str(exc))
    return load(tenant, new.id)


# --------------------------------------------------------------------------
# Catalog deletes that leave nothing pointing at what's gone
# --------------------------------------------------------------------------
def delete_template(tenant: Tenant, template_id: str) -> bool:
    """A deleted template leaves world and scenario casts. Campaigns keep their members;
    a member whose template is gone is shown from what the campaign knows of them. Its chats and
    pairings go with it (companion #87). The template goes first: on a project on npc_maker that can be
    refused (no token, a tester) or fail (npc_maker down), and then nothing else is touched."""
    cat = tenant.catalog
    ok = cat.templates.delete(template_id)
    if tenant.chats is not None:
        tenant.chats.drop_template(template_id)
    for w in cat.worlds.list():
        if template_id in w.cast:
            cat.worlds.save(w.model_copy(update={"cast": [c for c in w.cast if c != template_id]}))
    for s in cat.scenarios.list():
        if template_id in s.members:
            cat.scenarios.save(s.model_copy(update={"cast": [c for c in s.cast if c != template_id],
                                                    "members": [c for c in s.members if c != template_id]}))
    return ok


def delete_player(tenant: Tenant, player_id: str) -> bool:
    """A player character in a campaign isn't deleted: the campaign couldn't be played without them.
    Delete those first. Otherwise their chats and pairings go with them, and nothing is left naming them:
    not the persona in use, not a scenario's suggested player (WHIMSY_FRONTEND_PLAN.md D-5)."""
    cat = tenant.catalog
    used = [c.name or c.id for c in tenant.campaigns.list_campaigns() if player_id in c.player_ids]
    if used:
        raise Refused(f"this player character is in {len(used)} campaign(s): delete them first "
                      f"({', '.join(used[:5])})")
    if tenant.chats is not None:
        tenant.chats.drop_player(player_id)
    s = cat.chat_settings.get("chat")
    if s is not None and s.default_player_id == player_id:
        cat.chat_settings.save(s.model_copy(update={"default_player_id": ""}))
    for sc in cat.scenarios.list():
        if sc.player_id == player_id:
            cat.scenarios.save(sc.model_copy(update={"player_id": ""}))
    return cat.players.delete(player_id)


def delete_world(tenant: Tenant, world_id: str) -> bool:
    """A world with scenarios isn't deleted: a scenario is where a campaign in that world
    starts, and nothing else should be lost on the way. Delete them first. Campaigns in the
    world stay, and can't be played until it is back."""
    cat = tenant.catalog
    left = [s.name for s in cat.scenarios.list() if s.world_id == world_id]
    if left:
        raise Refused(f"this world still has {len(left)} scenario(s): delete them first ({', '.join(left[:5])})")
    if left := layers.eras(tenant, world_id):
        raise Refused(f"{len(left)} world(s) build on this setting: delete them first ({', '.join(left[:5])})")
    return cat.worlds.delete(world_id)
