"""Which `/api/v1` routes a player who isn't the campaign's author may reach (#35, PLAYER_VIEW_PLAN.md D-9).

One list for the whole API, by operation id. `PLAYER` routes answer a player only with what their character
may see, **in the form its entry names** (`args`: the query or body values a player's call must have; another
value is the GM's form of the route), and `campaign/tests/test_secrecy.py` calls every one of them that way. `PUBLIC` is about the app
and carries no project's data. Every other route is named in `NOT_PLAYER`. A route in none of them, or in more
than one, fails the route walk in that test, so a new route has to be placed before it ships.

There is no auth here yet: these lists say what is safe for a player, and jp-parent `docs/spec-shared-auth.md`
S-5 turns them into the rule each route enforces. Until then `get_campaign` is the author's and the GM's view,
and a client shows a player `campaign_player_view`.
"""
from __future__ import annotations

from typing import Iterable, List

# operation id -> what a player gets from it, and the values a player's call must have. Auth S-5 enforces `args`:
# a player's `play_turn` without `view: "player"`, or `campaign_scenario` with `secrets`, is the GM's and refused.
# `player_id: VIEWER` (#6, D-12): the player character whose answer it is; with one player it may be left out.
VIEWER = "<player_id>"
PLAYER = {
    "campaign_player_view": {"gets": "the player view (campaign/player_view.py)", "args": {"player_id": VIEWER}},
    "play_turn": {"gets": "the player's `done`; no live text, `update` or reasons",
                  "args": {"view": "player", "player_id": VIEWER}},
    "assist_player": {"gets": "Write for me and suggestions, from the player's context", "args": {"player_id": VIEWER}},
    "write_for_me": {"gets": "Write for me, streamed, from the player's context; errors in a player's words",
                     "args": {"view": "player", "player_id": VIEWER}},
    "recap_campaign": {"gets": "a recap made only from the player's events", "args": {"player_id": VIEWER}},
    "campaign_scenario": {"gets": "the kept scenario as its player may see it (export._PLAYER_FIELDS)",
                          "args": {"secrets": False}},
}
PUBLIC = frozenset({"health"})
NOT_PLAYER = frozenset({
    "add_campaign_player", "approve_draft", "branch_campaign", "change_cast", "change_chat_options", "change_chat_settings", "change_scene",
    "chat_draft", "chat_narrate", "chat_suggest", "chat_turn", "clear_chat", "clear_pairing_default",
    "create_campaign", "create_chat", "create_player", "create_scenario", "create_template", "create_world",
    "debug_campaign", "delete_adventure_import", "delete_campaign", "delete_chat", "delete_chat_message",
    "delete_player", "delete_scenario", "delete_template", "delete_world", "edit_chat_message", "export_adventure",
    "export_campaign", "export_project", "export_world_info", "get_campaign", "get_chat", "get_chat_memory",
    "get_chat_settings", "get_draft", "get_pairing", "get_player", "get_scenario", "get_template", "get_world",
    "gm_narration", "import_adventure", "import_players", "import_project", "import_seed_pack", "import_template",
    "import_whimsy_cast", "import_world_info", "keep_checkpoint", "list_campaigns", "list_chats", "list_checkpoints",
    "list_drafts", "list_packs", "list_player", "list_scenario", "list_summaries", "list_template", "list_world",
    "move_templates_to_npc_maker", "preview_turn", "rebuild_memory", "reject_draft", "remove_campaign_player", "replace_player",
    "replace_scenario", "replace_template", "replace_world", "restore_summary", "rollback_campaign",
    "set_campaign_options", "set_chat_memory", "set_pairing_context", "set_pairing_default", "set_pairing_memory",
    "set_scenario_pack", "settle_drift", "sweep_chat", "swipe_chat", "template_npc", "templates_source",
    "truncate_chat", "unmark_scenario_pack",
})


def problems(operation_ids: Iterable[str]) -> List[str]:
    """What is wrong with the lists for an app serving these operation ids: [] when every one is placed once."""
    out = []
    for op in sorted(set(operation_ids)):
        n = (op in PLAYER) + (op in PUBLIC) + (op in NOT_PLAYER)
        if n == 0:
            out.append(f"{op}: not placed in campaign/access.py")
        elif n > 1:
            out.append(f"{op}: placed in more than one list")
    return out
