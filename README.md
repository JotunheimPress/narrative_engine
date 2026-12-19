# narrative_engine

A self-hosted **storyteller for RPG campaigns and character chats**: worlds, scenarios, characters, campaigns and
their memory, behind an HTTP API, with a small browser page of its own (*Rhapsode*). [Whimsy](https://github.com/JotunheimPress/whimsy)
is the full player's frontend over it. Everything runs on your own machine: text comes from a local model through
[Pantheon AI Ecosystem](https://github.com/JotunheimPress/ai_ecosystem), images from ComfyUI.

## Running

It needs Pantheon AI Ecosystem (the `stack` command, its text backend and its database) and Podman. Once:

```bash
stack install postgres                         # if the database isn't installed yet
stack db add narrative_engine --in jotunheim   # writes postgres/clients/narrative_engine.env
```

Then:

```bash
./run-podman.sh              # build (first run) + start: http://localhost:7866
./run-podman.sh --rebuild    # after any code change (the code is baked into the image)
```

## Architecture

Runs as a Podman container on the shared `ai-net` network.

| Component | Role |
|-----------|------|
| this app (`:7866`) | the API (`/api/v1`, contract in `openapi/v1.json`) and the page |
| Oracle / KoboldCPP | LLM text generation |
| ComfyUI (`:8188`) | image generation |
| PostgreSQL | worlds, scenarios, campaigns, chats |
| npc_maker (`npc_maker:7865`, `NPC_MAKER_URL`) | characters and portraits, for a project moved there |

The page's own user data (`data/sessions`, `data/scenarios`, `data/characters`) is stored under `data/` and is
git-ignored. See [`CLAUDE.md`](CLAUDE.md) for internals.

### Characters from npc_maker

A project's characters can live in [npc_maker](https://github.com/JotunheimPress/npc_maker), the shared
character and portrait maker, instead of here. Nothing changes for a project until it is moved:

```bash
GET  /api/v1/projects/{project}/templates/source                   # {source, moved, left}
POST /api/v1/projects/{project}/templates/move-to-npc-maker?dry_run=true
```

A moved project needs the client to send the user's jp-auth access token for the project
(`Authorization: Bearer …`); narrative_engine passes it on to npc_maker, which checks it. Changing a
character without one is refused; reading works from narrative_engine's copy. npc_maker is reached at
`NPC_MAKER_URL` (default `http://npc_maker:7865` on `ai-net`). Details: `CLAUDE.md` → *Characters from
npc_maker*.

### Campaign API: the GM's controls and the player's help

`/api/v1/projects/{project}/campaigns/{id}/…` (spec in `openapi/v1.json`) gives a GM, as for
[Mythwarden](https://github.com/JotunheimPress/mythwarden):

- **Drafts:** `turn` with `draft: true` keeps the turn for the GM; `drafts/{id}/approve` commits it
  with the GM's edits and only the changes they accept, `drafts/{id}/reject` drops it.
- **GM narration:** `narration` commits text the GM wrote.
- **NPCs the GM voices:** cast actions `hold` and `release`; the narrator never writes a held NPC.
- **A core AI for the scene:** promote a present side character to `core`, and turns go to them,
  from their own prompt, until the scene changes or they leave. `mode: "narrate"` asks the narrator.
- **Branches of their own:** `branch` takes its own `scenario_id` and `player_id`.
- **Help for the player:** `assist` (`write` for me, or `suggest` three moves) and `recap`, built
  only from what the player has seen.

## License

MIT, see [LICENSE](LICENSE).
