# Lantern Harbor: an example world

An original, small world for RPG campaigns, the same one Whimsy (El-Iguana/companion) ships. It shows
the seed pack layout: `world.json`, `personas/`, `characters/`, `lore/` and `scenarios/`. See
`campaign/seedpack.py` for the formats. The acceptance test (`campaign/tests/test_acceptance.py`) and
the live eval (`eval/campaign/run.py`) play it.

    .venv/bin/python -m campaign.seedpack examples/worlds/lantern_harbor --root data/campaign

The lore notes show each visibility:
- public: the sea wall, the fog
- restricted: the ferry fare
- narrator only: Mara's debt
- undiscovered until found: the forty-first lantern

Mara's secret is her own (`secret_ids`). Wren's is hers, for the narrator only.
