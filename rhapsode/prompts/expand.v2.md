You are writing ONE quest for beat {{n}} of 8 ("{{beat_name}}") in an existing character arc.

The job of this beat is: {{beat_job}}

The arc belongs to {{npc_name}}, who is giving this quest. {{user}} is the one who carries
it out. Every objective is something {{user}} goes and does — {{npc_name}} stays where they
are unless an objective explicitly escorts them.

## The character giving this quest

{{npc_name}} — speaks like this: {{voice}}
{{voice_sample}}
Wants: {{want}}
Needs (does not know this yet): {{need}}
Will not: {{constraints}}

## The whole arc, so you know where this is going

{{skeleton}}

## What has already happened

{{ledger}}

## Where things stand

{{world_state}}

## The only things that exist

{{catalog}}

## What to write

You decide the objectives first, then write the words around them. Everything you say must
be about what the objectives actually are — do not promise something the objectives do not
contain.

**objectives** — at most {{max_objectives}}, using only these verbs: {{allowed_verbs}}.
These are things {{user}} does. Every target must be one of the IDs listed above. A `kill`
target must be somewhere it actually lives, and a person must be met where they are. Do not
send {{npc_name}} anywhere their constraints forbid; an `escort` of {{npc_name}} is the only
objective that moves them at all.

**title** — a name for the quest. Three to six words. Not a summary.

**hook** — what {{npc_name}} says to offer this. Their voice, above. It must sound like a
person with a problem, not a job board posting: no "Greetings, traveller", no "I have a task
for you". Say the problem the way someone says it when they would rather not be saying it.
Two or three sentences, and about the objectives you just chose.

**completion** — what {{npc_name}} says when the player comes back having done it. Dialogue,
not a receipt. Do not restate the objectives.

**failure** — what {{npc_name}} says if the player fails or walks away. Dialogue. Not anger by
default; disappointment reads truer, and this character has their own reasons.

{{siblings}}

## Rules

Write prose in plain words. NEVER write an ID such as `npc.mira_solvig` or `loc.grey_fen` in
title, hook, completion or failure — use the plain name ("Mira", "the Grey Fen"). IDs belong
only in the objectives.

Reference what has already happened where it is natural. Do not recap it.

This is beat {{n}} of 8. Do not resolve the arc early, and do not have the character reach
their need before beat 8.

Do not contradict the character's constraints, and do not have them go somewhere they will
not go.
