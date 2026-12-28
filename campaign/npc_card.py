"""A template as an npc_maker card and back (NPC_MAKER_TEMPLATES_PLAN.md S-1, D-4).

`card_from_template` writes the card npc_maker stores: the card fields an editor shows (as an adventure pack
writes them, `adventure.template_out`), Whimsy's in `extensions.whimsy`, and the whole template in
`extensions.narrative_engine`, so nothing narrative_engine keeps is lost even where npc_maker's card model has
no place for it. The portrait isn't in the card: npc_maker keeps it apart (`…/portrait`).

`template_from_npc` reads one back. npc_maker may store a card slightly differently from how it was sent (its
model keeps only the fields it knows), so a field is taken from the card only when it changed since the card
narrative_engine last saw (`base_card`), that is, when someone edited it in npc_maker. Everything else comes
from the stored template. A card with no history here (made in npc_maker) is read as a card, over its
`extensions.narrative_engine` template when it has one.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from bifrost.hub.item import ID as HUB_ID

from campaign import adventure, convert
from campaign.hub_out import KEY as HUB
from campaign.models import Template

KEY = "narrative_engine"
VERSION = 1
# The template fields a card carries: an edit in npc_maker to one of these wins.
CARD_FIELDS = ("name", "description", "personality", "example_dialogue", "first_line", "pronouns", "lore",
               "people", "aliases", "role", "speech_style", "goals", "secret_ids", "agency", "relationships",
               "groups", "seed_id")
_NOT_STORED = {"id", "project_id", "image", "created_at", "updated_at"}


def card_from_template(t: Template) -> Dict[str, Any]:
    """The card for npc_maker: V2 field names, no id and no image."""
    card = {k: v for k, v in adventure.template_out(t).items() if k not in ("id", "image")}
    ext = dict(card.get("extensions") or {})
    ext[KEY] = {"v": VERSION, "template": t.model_dump(mode="json", exclude=_NOT_STORED)}
    card["extensions"] = ext
    return card


def _read(card: Dict[str, Any]) -> Template:
    """A card as a template, without our own extension (it isn't the card's to say)."""
    plain = dict(card)
    ext = dict(plain.get("extensions") or {}) if isinstance(plain.get("extensions"), dict) else {}
    ext.pop(KEY, None)
    plain["extensions"] = ext
    t = convert.template_from_card({k: v for k, v in plain.items() if k not in ("image", "id")})
    book = card.get("character_book") if isinstance(card.get("character_book"), dict) else {}
    t.lore = [e for e in adventure._lore_in(book.get("entries")) if e.content.strip()]
    return t


def stored(card: Dict[str, Any]) -> Optional[Template]:
    """The template kept in a card's `extensions.narrative_engine`, if it is one this version can read."""
    ext = card.get("extensions") if isinstance(card.get("extensions"), dict) else {}
    block = ext.get(KEY) if isinstance(ext.get(KEY), dict) else {}
    if block.get("v") != VERSION or not isinstance(block.get("template"), dict):
        return None
    try:
        return Template.model_validate(block["template"])
    except ValueError:
        return None


def template_from_npc(card: Dict[str, Any], template_id: str, image: Optional[str] = None,
                      base_card: Optional[Dict[str, Any]] = None, base: Optional[Template] = None) -> Template:
    """The template an npc_maker card is now. `base`/`base_card`: the template and the card as npc_maker
    returned it when narrative_engine last wrote or read it; without them, the card's own stored template."""
    now = _read(card)
    if base is None:
        base = stored(card)
        base_card = card_from_template(base) if base is not None else None
    if base is None:
        out = now
    else:
        before = _read(base_card) if base_card is not None else _read(card_from_template(base))
        fields = {f: getattr(now, f) for f in CARD_FIELDS if getattr(now, f) != getattr(before, f)}
        extra = dict(base.extra or {})
        if (now.extra or {}).get("card") != (before.extra or {}).get("card"):
            extra["card"] = (now.extra or {}).get("card")
            if extra["card"] is None:
                extra.pop("card")
        out = base.model_copy(update={**fields, "extra": extra})
    return _from_hub(out, card, base_card).model_copy(update={"id": template_id, "image": image})


def _hub_in(card: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    ext = (card or {}).get("extensions")
    h = ext.get(HUB) if isinstance(ext, dict) else None
    ok = isinstance(h, dict) and isinstance(h.get("id"), str) and type(h.get("version")) is int
    return {"id": h["id"], "version": h["version"], "source": str(h.get("source") or "")} if ok else {}


def _from_hub(t: Template, card: Dict[str, Any], base_card: Optional[Dict[str, Any]]) -> Template:
    """A character npc_maker added from a content hub says so in the card's `extensions.hub`: `extra.hub` here
    (campaign/hub_in.py), so the secrets that wait for them find them. Ours stays unless the card's changed."""
    now, have = _hub_in(card), (t.extra or {}).get(HUB)
    if not now or (isinstance(have, dict) and have.get("id") and now == _hub_in(base_card)):
        return t
    kept = {k: v for k, v in have.items() if k != "content"} if isinstance(have, dict) else {}
    # Their own lore names who knows it by hub id, which npc_maker leaves as it is: those wait too (D-10).
    lore, waits = [e.model_copy(deep=True) for e in t.lore], {}
    for e in lore:
        if left := [a for a in dict.fromkeys(e.access) if HUB_ID.fullmatch(a)]:
            waits[e.id] = left
            e.access = [a for a in e.access if a not in left]
    kept.pop("waiting", None)
    return t.model_copy(update={"extra": {**(t.extra or {}), HUB: {**kept, **now, **({"waiting": {"lore": waits}} if waits
                                                                                      else {})}},
                                "lore": lore, "seed_id": t.seed_id or now["id"]})
