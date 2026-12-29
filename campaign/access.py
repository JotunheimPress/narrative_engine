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
    "campaign_story": {"gets": "what the storyteller has revealed (story.revealed)",
                       "args": {"secrets": False, "player_id": VIEWER}},
    "campaign_timeline": {"gets": "the events that have passed and their character may know (timeline.told)",
                          "args": {"secrets": False, "player_id": VIEWER}},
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
    "gm_narration", "mark_event", "move_campaign", "import_adventure", "import_players", "import_project", "import_seed_pack", "import_template",
    "hub_add", "hub_item", "hub_update", "import_whimsy_cast", "import_world_info", "keep_checkpoint", "list_campaigns", "list_chats", "list_checkpoints",
    "list_drafts", "list_hub_items", "list_hub_updates", "offer_moves", "list_campaign_members", "list_packs", "list_player", "list_scenario", "list_summaries", "list_template", "list_world",
    "move_templates_to_npc_maker", "preview_turn", "rebuild_memory", "reject_draft", "remove_campaign_member",
    "remove_campaign_player", "replace_player",
    "replace_scenario", "replace_template", "replace_world", "restore_summary", "rollback_campaign",
    "set_campaign_member", "set_campaign_options", "set_chat_memory", "set_pairing_context", "set_pairing_default", "set_pairing_memory",
    "set_scenario_pack", "settle_drift", "sweep_chat", "swipe_chat", "template_npc", "templates_source",
    "template_hub_item", "truncate_chat", "unmark_scenario_pack", "world_hub_item",
})


# --------------------------------------------------------------------------
# Who may call each route when a caller is required (NE_REQUIRE_CALLER=1; SEVERAL_PLAYERS_PLAN.md S-9, jp-parent
# docs/spec-shared-auth.md "Who may do what"). A rule names the project roles that pass it; anyone else gets 404.
# --------------------------------------------------------------------------
ROLES_FOR = {
    "public": frozenset(),
    "catalog-read": frozenset({"owner", "editor", "tester", "viewer"}),
    "catalog-change": frozenset({"owner", "editor"}),
    "create": frozenset({"owner", "editor", "tester"}),
    "campaigns": frozenset({"owner", "editor", "tester", "viewer", None}),   # anyone in the project: their own (D-50)
    "gm": frozenset(),                   # the campaign's GM (campaign/members.py), whatever their project role
    "player": frozenset(),               # its GM or players: a player for their own character
    "chat": frozenset({"owner", "editor", "tester"}),          # Whimsy's chats: the project's own user (D-45)
}
_RULE_OPS = {
    "public": {"health"},
    "catalog-read": {"templates_source", "template_npc", "list_template", "get_template", "list_player", "get_player",
                     "list_world", "get_world", "list_scenario", "get_scenario", "export_adventure", "list_packs",
                     "export_project", "export_world_info", "hub_item", "list_hub_items",
                     "list_hub_updates"},
    "catalog-change": {"move_templates_to_npc_maker", "create_template", "replace_template", "delete_template",
                       "create_player", "replace_player", "delete_player", "create_world", "replace_world",
                       "delete_world", "create_scenario", "replace_scenario", "delete_scenario", "import_seed_pack",
                       "import_adventure", "set_scenario_pack", "unmark_scenario_pack", "delete_adventure_import",
                       "import_project", "import_world_info", "import_template", "import_players",
                       "world_hub_item", "template_hub_item", "hub_add", "hub_update"},
    "create": {"create_campaign", "import_whimsy_cast"},
    "campaigns": {"list_campaigns"},
    "gm": {"list_campaign_members", "set_campaign_member", "remove_campaign_member", "add_campaign_player", "remove_campaign_player", "get_campaign", "delete_campaign", "debug_campaign",
           "preview_turn", "gm_narration", "offer_moves", "list_drafts", "get_draft", "approve_draft", "reject_draft", "change_cast",
           "change_scene", "settle_drift", "list_checkpoints", "keep_checkpoint", "list_summaries", "restore_summary",
           "rebuild_memory", "mark_event", "move_campaign", "set_campaign_options", "rollback_campaign", "branch_campaign", "export_campaign"},
    "player": set(PLAYER),
    "chat": {"get_chat_settings", "change_chat_settings", "get_pairing", "set_pairing_context", "set_pairing_default",
             "clear_pairing_default", "set_pairing_memory", "get_chat_memory", "set_chat_memory", "sweep_chat",
             "list_chats", "create_chat", "get_chat", "delete_chat", "change_chat_options", "clear_chat",
             "edit_chat_message", "delete_chat_message", "truncate_chat", "swipe_chat", "chat_turn", "chat_narrate",
             "chat_draft", "chat_suggest"},
}
RULES = {op: rule for rule, ops in _RULE_OPS.items() for op in ops}
CAMPAIGN_RULES = frozenset({"gm", "player"})     # decided by the campaign's members, not a project role


def problems(operation_ids: Iterable[str]) -> List[str]:
    """What is wrong with the lists for an app serving these operation ids: [] when every one is placed once,
    and has one rule (`RULES`)."""
    out = []
    for op in sorted(set(operation_ids)):
        n = (op in PLAYER) + (op in PUBLIC) + (op in NOT_PLAYER)
        if n == 0:
            out.append(f"{op}: not placed in campaign/access.py")
        elif n > 1:
            out.append(f"{op}: placed in more than one list")
        rules = sum(op in ops for ops in _RULE_OPS.values())
        if rules != 1:
            out.append(f"{op}: {'no rule' if not rules else 'more than one rule'} in campaign/access.py")
    return out
