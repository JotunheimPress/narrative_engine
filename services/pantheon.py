"""Pantheon -> Rhapsode: import companions, personas and presets as Rhapsode characters.

Pantheon's library for one user is mounted read-only at PANTHEON_DIR (see run-podman.sh):
    characters/<id>.json   CharacterCard  -> an NPC
    personas/<id>.json     Persona        -> a player character (is_player)
    presets/<id>.json      RelationshipPreset -> an NPC's seed_relationship

An import is a copy: the Rhapsode character carries a `pantheon` link (source kind + id,
the chosen preset, and a hash of what was last written). "Update from Pantheon" rewrites
only the fields Pantheon owns — the keys `owned_fields` returns — and keeps everything
Rhapsode-only (role, quest-giver fields, location, faction, portrait prompt).

The hash tells two things apart:
    source changed  — Pantheon's mapped fields differ from what the last sync wrote;
    edited here     — the Rhapsode copy differs from what the last sync wrote (an update
                      would overwrite those edits).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

PANTHEON_DIR = Path(os.environ.get("PANTHEON_DIR", "/app/data/pantheon"))

KINDS = {"card": "characters", "persona": "personas"}


def available() -> bool:
    return (PANTHEON_DIR / "characters").is_dir() or (PANTHEON_DIR / "personas").is_dir()


def _read_dir(sub: str) -> dict[str, dict]:
    out: dict[str, dict] = {}
    d = PANTHEON_DIR / sub
    if not d.is_dir():
        return out
    for f in d.glob("*.json"):
        try:
            data = json.loads(f.read_text())
        except Exception:
            continue
        if isinstance(data, dict) and data.get("id"):
            out[data["id"]] = data
    return out


def library() -> dict[str, dict[str, dict]]:
    """Everything mounted, keyed by id: {"card": {...}, "persona": {...}, "preset": {...}}."""
    return {"card": _read_dir("characters"), "persona": _read_dir("personas"),
            "preset": _read_dir("presets")}


# ---------------------------------------------------------------------------
# Mapping
# ---------------------------------------------------------------------------

def _macros(text: str, name: str) -> str:
    """Pantheon cards speak in {{char}}/{{user}}; Rhapsode prompts don't expand them."""
    text = re.sub(r"\{\{\s*char\s*\}\}", name, text or "", flags=re.I)
    return re.sub(r"\{\{\s*user\s*\}\}", "the player", text, flags=re.I).strip()


def _examples(mes_example: str, name: str) -> str:
    """Example dialogue becomes the character's Voice: drop <START> markers, keep the lines."""
    text = re.sub(r"<START>", "", mes_example or "", flags=re.I)
    lines = [ln.strip() for ln in _macros(text, name).splitlines() if ln.strip()]
    return " / ".join(lines)


def _portrait(card: dict) -> str | None:
    """The picture Pantheon shows for the card: its portrait choice, then any fallback."""
    src = card.get("portrait_source") or ""
    sprite = (card.get("expressions") or {}).get(card.get("portrait_sprite") or "neutral")
    order = {"image": [card.get("image")], "sprite": [sprite], "vrm": [card.get("vrm_still")]}.get(src, [])
    order += [card.get("image"), sprite, card.get("vrm_still")]
    return next((p for p in order if p), None)


def seed_from_preset(preset: dict) -> dict:
    keys = ("power_dynamic", "social_acceptance", "affection", "trust", "attraction",
            "tension", "emotional_intimacy", "physical_willingness")
    seed = {k: float(preset.get(k, 50.0 if k == "social_acceptance" else 0.0)) for k in keys}
    seed.update(id=preset["id"], name=preset.get("name", "Preset"),
                description=preset.get("description", ""),
                scenario_note=preset.get("scenario_note", ""))
    return seed


def map_card(card: dict, preset: dict | None) -> dict:
    """Pantheon-owned fields of an NPC built from a card. Absent keys stay Rhapsode's."""
    name = card.get("name") or "Character"
    out: dict[str, Any] = {"name": name, "description": _macros(card.get("description", ""), name)}
    if card.get("pronouns"):
        out["description"] = f"{out['description']}\nPronouns: {card['pronouns']}".strip()
        out["pronouns"] = card["pronouns"]     # what the relationship text uses
    if card.get("personality"):
        out["personality"] = _macros(card["personality"], name)
    if card.get("mes_example"):
        out["speaking_style"] = _examples(card["mes_example"], name)
    if card.get("appearance"):
        out["appearance"] = card["appearance"].strip()
    img = _portrait(card)
    if img:
        out["image"] = img
    if preset:
        out["seed_relationship"] = seed_from_preset(preset)
    elif (card.get("power_dynamic") or 0) != 0 or (card.get("social_acceptance", 50) or 0) != 50:
        out["seed_relationship"] = seed_from_preset({
            "id": f"card:{card['id']}", "name": f"{name} (card default)",
            "power_dynamic": card.get("power_dynamic", 0.0),
            "social_acceptance": card.get("social_acceptance", 50.0)})
    return out


def map_persona(persona: dict) -> dict:
    """Pantheon-owned fields of a player character built from a persona."""
    parts = [persona.get("title", ""), persona.get("description", ""), persona.get("background", "")]
    if persona.get("title"):
        parts[0] = f"Title: {persona['title']}"
    out: dict[str, Any] = {"name": persona.get("name") or "You",
                           "description": "\n\n".join(p.strip() for p in parts if p and p.strip())}
    if persona.get("image"):
        out["image"] = persona["image"]
    return out


def mapped(kind: str, source: dict, preset: dict | None) -> dict:
    return map_card(source, preset) if kind == "card" else map_persona(source)


def digest(fields: dict) -> str:
    return hashlib.sha256(json.dumps(fields, sort_keys=True, default=str).encode()).hexdigest()


def local_owned(char: dict, keys) -> dict:
    """The copy's current values for the given Pantheon-owned keys, comparable to mapped()."""
    out = {}
    for k in keys:
        v = char.get(k)
        if k == "seed_relationship" and isinstance(v, dict):
            v = {kk: v.get(kk) for kk in ("id", "name", "description", "scenario_note",
                 "power_dynamic", "social_acceptance", "affection", "trust", "attraction",
                 "tension", "emotional_intimacy", "physical_willingness")}
            v = {kk: (float(x) if isinstance(x, (int, float)) else x) for kk, x in v.items()}
        out[k] = v
    return out


def state(char: dict, fields: dict, *, seed: bool = True) -> dict:
    """How a Rhapsode copy relates to Pantheon now.

    source_changed — Pantheon's mapping differs from what the last sync wrote;
    edited_here    — the copy differs from what the last sync wrote;
    current        — the copy already matches Pantheon (nothing to update).
    """
    if not seed:
        fields = {k: v for k, v in fields.items() if k != "seed_relationship"}
    link = char.get("pantheon") or {}
    synced = link.get("synced_hash", "")
    owned = sorted(link.get("owned", []))
    keys = sorted(fields)
    there = local_owned(fields, keys)
    return {
        "source_changed": digest(there) != synced or owned != keys,
        "edited_here": digest(local_owned(char, owned)) != synced,
        "current": local_owned(char, keys) == there and set(owned) <= set(keys),
    }


def apply(char: dict, kind: str, source_id: str, preset_id: str, fields: dict,
          *, seed: bool = True) -> dict:
    """Write Pantheon's fields onto a character dict (new or existing) and relink it.

    A key that Pantheon owned last time but no longer has (an emptied example dialogue,
    a removed portrait) is cleared, so it doesn't linger. seed=False leaves the starting
    relationship alone — for an adventure already under way, where it no longer applies.
    """
    prev = set((char.get("pantheon") or {}).get("owned", []))
    if not seed:
        fields = {k: v for k, v in fields.items() if k != "seed_relationship"}
        prev.discard("seed_relationship")
    blank = {"speaking_style": "", "personality": "", "appearance": "", "image": None,
             "seed_relationship": None, "description": ""}
    for k in prev - set(fields):
        char[k] = blank.get(k)
    if "appearance" in fields and fields["appearance"] != char.get("appearance"):
        char["visual"] = None          # the visual builder would rebuild the old look on save
    char.update(fields)
    owned = sorted(fields)
    char["pantheon"] = {"kind": kind, "id": source_id, "preset_id": preset_id or "",
                        "owned": owned, "synced_hash": digest(local_owned(char, owned))}
    return char


def new_character(kind: str, source_id: str, preset_id: str, fields: dict) -> dict:
    char = {"id": source_id, "role": "protagonist" if kind == "persona" else "supporting",
            "is_player": kind == "persona"}
    return apply(char, kind, source_id, preset_id, fields)
