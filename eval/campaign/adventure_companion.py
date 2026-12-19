"""Does companion take an adventure pack made here? Run with companion's own venv, from its checkout:

    cd ../companion && .venv/bin/python ../narrative_engine/eval/campaign/adventure_companion.py PACK.zip

Reads and imports the pack into a throwaway companion library, starts the scenario's state the way a new
campaign does, and prints what came in. Exits non-zero on any refusal (WHIMSY_PARITY_PLAN.md S-23).
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))
from models.schema import CharacterCard, Persona, RelationshipPreset, World  # noqa: E402
from services import adventure_io as aio, campaign_store as store  # noqa: E402


def main(pack_path: str) -> None:
    lib = Path(tempfile.mkdtemp())
    pack = aio.read_pack(Path(pack_path))
    r = aio.import_pack(lib, pack)
    sc = RelationshipPreset.model_validate_json((lib / "presets" / f"{r['scenario_id']}.json").read_text())
    world = World.model_validate_json((lib / "worlds" / f"{r['world_id']}.json").read_text())
    cards = [CharacterCard.model_validate_json(f.read_text()) for f in (lib / "characters").glob("*.json")]
    persona = (Persona.model_validate_json((lib / "personas" / f"{r['persona_id']}.json").read_text())
               if r.get("persona_id") else None)
    _, start = store.initial_state(sc)
    print(json.dumps({"import": r, "world_cast": len(world.cast), "lore": len(world.lore),
                      "cards": sorted(c.name for c in cards), "persona": persona.name if persona else "",
                      "persona_secrets": len(persona.secrets) if persona else 0,
                      "scenario_persona_ok": sc.persona_id == r.get("persona_id", ""),
                      "present_at_start": len(start["present"])}, indent=1))


if __name__ == "__main__":
    main(sys.argv[1])
