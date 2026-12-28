"""Import a `whimsy_cast` v1 file as a new campaign (narrative_engine#7).

The file (campaign/export.py documents it) holds a campaign's cast, relationships, facts and
story, but not the full templates or world it came from. So an import makes:

- **a player character** from the file's persona name, unless `player_id` names one
- **templates** for members the file says had a card: an existing template in the project with
  the same name is used, else one is made from what the file knows (name, profile, aliases)
- **a world** holding the file's facts as lore (each keyed by its title), unless `world_id`
  names one. An existing world is canon and isn't written to: a fact it doesn't hold keeps
  its knowledge records, and the report says the narrator won't see its text.
- **the campaign**: members (ids kept; the player's member takes the player character's id),
  edges, knowledge from each fact's `known_by`, discoveries, memories, suggestions, the
  summary and the events (ids kept, so edges and notes still point at them), in their order.

The file is untrusted data: it is checked whole before anything is written, and a newer
`spec_version` is refused. Events are committed together as the new campaign's first
revision, so its history starts at the import; the summary's `through_seq` is mapped onto the
new event numbers.
"""
from __future__ import annotations

from typing import Any, Dict, List

from pydantic import ValidationError

from campaign import layers
from campaign.models import (Campaign, CastMember, CharacterKnowledge, Event, LoreEntry, MemberNote,
                             PlayerCharacter, PromotionSuggestion, RelationshipEdge, Template, World, WorldState)
from campaign.ports import NotFound, Refused, Tenant

SPEC, SPEC_VERSION = "whimsy_cast", 1
MAX_MEMBERS, MAX_EVENTS, MAX_FACTS = 500, 20000, 2000


def _list(d: dict, key: str, most: int) -> list:
    v = d.get(key)
    if v is None:
        return []
    if not isinstance(v, list):
        raise Refused(f"{key} must be a list")
    if len(v) > most:
        raise Refused(f"too many {key} (more than {most})")
    return v


def import_cast(tenant: Tenant, data: Any, *, player_id: str = "", world_id: str = "", name: str = "") -> Dict[str, Any]:
    if not isinstance(data, dict) or data.get("spec") != SPEC:
        raise Refused("not a whimsy_cast file")
    version = data.get("spec_version")
    if not isinstance(version, int) or version < 1:
        raise Refused("the file has no spec_version")
    if version > SPEC_VERSION:
        raise Refused(f"whimsy_cast version {version} is newer than this engine reads ({SPEC_VERSION})")
    cat = tenant.catalog
    src = data.get("campaign") if isinstance(data.get("campaign"), dict) else {}
    report: Dict[str, Any] = {"created": [], "used": [], "warnings": []}
    members = _list(data, "members", MAX_MEMBERS)
    facts = _list(data, "facts", MAX_FACTS)
    raw_events = _list(data, "events", MAX_EVENTS)

    # --- who plays, and where ---------------------------------------------------------
    if player_id:
        player = cat.players.get(player_id)
        if player is None:
            raise NotFound("player character not found")
        report["used"].append(f"player {player.name}")
    else:
        pname = str((src.get("persona") or {}).get("name") or "").strip()[:80] or "Player"
        player = PlayerCharacter(project_id=tenant.project_id, name=pname,
                                 extra={"imported_from": {"spec": SPEC, "campaign_id": src.get("id", "")}})
    world = None
    if world_id:
        world = cat.worlds.get(world_id)
        if world is None:
            raise NotFound("world not found")
        if world.kind == "setting":
            raise Refused("a setting isn't played in: pick one of its worlds")
        report["used"].append(f"world {world.name}")

    # --- members and their templates -------------------------------------------------
    old_player = next((m.get("id") for m in members if isinstance(m, dict) and m.get("role") == "player"), "")
    if not old_player:
        raise Refused("the file has no player member")

    # Every other player member gets a player character of its own, named as in the file (#6).
    others: Dict[str, PlayerCharacter] = {}
    for m in members:
        if isinstance(m, dict) and m.get("role") == "player" and m.get("id") and m.get("id") != old_player:
            others[str(m["id"])] = PlayerCharacter(
                project_id=tenant.project_id, name=str(m.get("display_name") or "").strip()[:80] or "Player",
                extra={"imported_from": {"spec": SPEC, "campaign_id": src.get("id", ""), "member_id": m["id"]}})

    def mid(x: Any) -> str:
        x = str(x or "")
        return player.id if x == old_player else others[x].id if x in others else x

    by_name = {t.name.strip().lower(): t for t in cat.templates.list()}
    new_templates: List[Template] = []
    cast: Dict[str, CastMember] = {}
    try:
        for m in members:
            if not isinstance(m, dict) or not m.get("id"):
                raise Refused("a member without an id")
            fields = {k: m[k] for k in ("display_name", "aliases", "tier", "role", "status", "presence", "pinned",
                                        "profile", "notes", "history") if k in m}
            member = CastMember(id=mid(m["id"]), **fields)
            if member.role == "player" and member.id == player.id:
                member.player_id, member.display_name = player.id, player.name or member.display_name
            elif member.role == "player":
                member.player_id = member.id
            card = m.get("card") if isinstance(m.get("card"), dict) else None
            if card is not None and member.role != "player":
                cname = str(card.get("name") or member.display_name).strip()[:80] or member.display_name
                t = by_name.get(cname.lower())
                if t is None:
                    t = Template(project_id=tenant.project_id, name=cname, description=member.profile,
                                 aliases=member.aliases, extra={"imported_from": {"spec": SPEC, "card_id": card.get("id", "")}})
                    by_name[cname.lower()] = t
                    new_templates.append(t)
                    report["created"].append(f"template {cname}")
                elif t not in new_templates:
                    report["used"].append(f"template {cname}")
                member.template_id = t.id
            if member.id in cast:
                raise Refused(f"member {member.id} is in the file twice")
            cast[member.id] = member

        # --- facts -------------------------------------------------------------------
        lore = [LoreEntry(id=str(f.get("id") or ""), name=str(f.get("title") or "")[:120],
                          keys=[str(f.get("title"))] if f.get("title") else [], content=str(f.get("content") or ""),
                          visibility=f.get("visibility") or "public")
                for f in facts if isinstance(f, dict) and f.get("id")]
        knowledge = []
        for f in facts:
            if not isinstance(f, dict) or not f.get("id"):
                continue
            for who in f.get("known_by") or []:
                if who != "*" and mid(who) in cast:
                    knowledge.append(CharacterKnowledge(character_id=mid(who), fact_id=str(f["id"])))
        discovered = [str(f["id"]) for f in facts if isinstance(f, dict) and f.get("discovered") and f.get("id")]

        # --- state -------------------------------------------------------------------
        scene = data.get("scene") if isinstance(data.get("scene"), dict) else {}
        state = WorldState(
            scene=int(scene.get("number") or 1), location=str(scene.get("location") or "")[:120],
            date=str(scene.get("date") or "")[:80], cast=cast,
            edges=[RelationshipEdge(**{**e, "source": mid(e.get("source")), "target": mid(e.get("target"))})
                   for e in _list(data, "edges", MAX_MEMBERS * 20) if isinstance(e, dict)
                   and mid(e.get("source")) in cast and mid(e.get("target")) in cast],
            knowledge=knowledge, discovered_secret_ids=discovered,
            suggestions=[PromotionSuggestion(**{**s, "member_id": mid(s.get("member_id"))})
                         for s in _list(data, "suggestions", MAX_MEMBERS) if isinstance(s, dict) and mid(s.get("member_id")) in cast],
            memories={mid(m["id"]): [MemberNote(**n) for n in m.get("remembers") or [] if isinstance(n, dict)]
                      for m in members if m.get("remembers")})
        events = [Event(**{k: e[k] for k in ("id", "type", "source", "world_time", "payload", "timestamp") if k in e},
                        participants=[mid(p) for p in e.get("participants") or []])
                  for e in raw_events if isinstance(e, dict) and e.get("type")]
    except ValidationError as exc:
        err = exc.errors()[0]
        raise Refused(f"the file doesn't load: {'.'.join(str(x) for x in err['loc'])}: {err['msg']}")

    # The summary covers events up to an old seq number; map it onto the new numbering.
    summary = data.get("summary") if isinstance(data.get("summary"), dict) else {}
    through_old = int(summary.get("through_seq") or 0)
    old_seqs = [int(e.get("seq") or 0) for e in raw_events if isinstance(e, dict) and e.get("type")]
    state.session_summary = str(summary.get("text") or "")
    state.summary_through = sum(1 for s in old_seqs if 0 < s <= through_old)
    for e in events:
        for k in ("present",):
            if isinstance(e.payload.get(k), list):
                e.payload[k] = [mid(x) for x in e.payload[k]]
        if e.payload.get("actor"):
            e.payload["actor"] = mid(e.payload["actor"])
        for seg in e.payload.get("segments") or []:
            if isinstance(seg, dict) and (seg.get("member_id") == old_player or seg.get("member_id") in others):
                seg["member_id"] = mid(seg["member_id"])

    if world is None:
        wsrc = src.get("world") if isinstance(src.get("world"), dict) else {}
        world = World(project_id=tenant.project_id, name=str(wsrc.get("name") or "Imported world")[:120],
                      lore=[e for e in lore if e.content.strip()],
                      cast=list(dict.fromkeys(m.template_id for m in cast.values()
                                              if m.template_id and m.tier == "side")),
                      extra={"imported_from": {"spec": SPEC, "world": wsrc}})
        report["created"].append(f"world {world.name}")
    else:
        held = {e.id for e in layers.composed(tenant, world).lore}
        for e in lore:
            if e.id not in held:
                report["warnings"].append(f"fact {e.name or e.id} isn't in {world.name}'s lore: who knows it is "
                                          f"kept, but the narrator won't see its text")
    if not data.get("secrets_included"):
        report["warnings"].append("the file is the player's view: facts only the narrator knew aren't in it")

    camp = Campaign(project_id=tenant.project_id, world_id=world.id, player_id=player.id,
                    player_ids=[player.id] + [pc.id for old, pc in others.items() if cast[pc.id].status == "active"],
                    name=(name or str(src.get("name") or "Imported campaign")).strip()[:120],
                    branched_from={"imported": SPEC, "campaign_id": src.get("id", ""),
                                   "state_revision": src.get("state_revision")})

    # Everything checked: write.
    if not player_id:
        cat.players.save(player)
        report["created"].append(f"player {player.name}")
    for pc in others.values():
        cat.players.save(pc)
        report["created"].append(f"player {pc.name}")
    for t in new_templates:
        cat.templates.save(t)
    if not world_id:
        cat.worlds.save(world)
    events.append(Event(type="campaign_imported", source="import",
                        payload={"spec": SPEC, "spec_version": version, "from_campaign": src.get("id", ""),
                                 "events": len(events)}))
    tenant.campaigns.create(camp, state, events)
    report.update(campaign_id=camp.id, world_id=world.id, player_id=player.id, members=len(cast), events=len(events))
    return report
