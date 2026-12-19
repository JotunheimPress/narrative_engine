You are furnishing a world so that quests can be set in it.

A story exists but the world has no named places, no creatures, no objects worth fetching
and no powers in conflict. Invent them, consistent with what is written below.

## The world

Name: {{world_name}}
Genre: {{genre}}
Tone: {{tone}}
Period: {{time_period}}
Where the story starts: {{start_location}}

{{description}}

{{lore}}

## The people already in it

{{characters}}

## What to write

**locations** — 4 to 6 places. One of them must be where the story starts, named above.
Include at least one safe, settled place and at least one dangerous one people do not go
lightly. Tags describe the place: any of `town`, `wilderness`, `safe`, `dangerous`,
`interior`, `road`, `crowded`, `sacred`, `ruin`.

**factions** — 2 or 3 powers with something between them. Say which others each is hostile
to, by name; leave it empty for a faction at peace with everyone.

**creatures** — 3 or 4 things that can be fought. Say which location each lives at, by name,
using a location you just wrote. `tier` is 1 for something a lone traveller handles, 3 for
something that kills people. If a creature belongs to a faction — hired swords, temple
guards — name it; otherwise leave it empty.

**items** — 4 to 6 objects. Mark `quest_item` true for things worth being sent after: a
document, a token, a keepsake, a component. Mark it false for a reward or a valuable.

## Rules

Give NAMES only, in plain words — do not invent ID strings, codes, or slugs.
Every name must be distinct.
Names should sound like they belong to the world above, not to a generic fantasy.
Do not invent people; the characters above are the only ones who exist.
Keep every name under five words.

## Output

JSON only, no commentary:

{"locations": [{"name": "...", "tags": ["..."]}], "factions": [{"name": "...", "hostile_to": ["..."]}], "creatures": [{"name": "...", "lives_at": "...", "tier": 1, "faction": ""}], "items": [{"name": "...", "quest_item": true}]}
