"""S-2 of WHIMSY_CHAT_PLAN.md: chats made, read, edited and cleared through the API. Ported from
companion's tests/test_messages.py and the opening-scene and style parts of test_batch1.py and
test_batch3.py; chat/tests/test_on_pg.py runs them again on Postgres."""
from __future__ import annotations

import unittest

from campaign.tests import test_api as base
from campaign.tests.test_narrator import StubModel
from chat.models import ChatMessage, Pairing, chat_owner, pair_owner
from chat.tests.store_contract import vec


EMOTION_ASK, INTIMACY_ASK = "You are an emotion classifier", "Read the passage and identify the MOST explicit"


def reads(model, prompt):
    """The answer to a turn's emotion or intimacy read (S-6), else None. Each prompt is kept."""
    if prompt.startswith(EMOTION_ASK):
        model.feel_prompts.append(prompt)
        return model.feel
    if prompt.startswith(INTIMACY_ASK):
        model.act_prompts.append(prompt)
        return model.act
    return None


def with_reads(model):
    """`model` answering the reads: "neutral" (nothing moves) and tier "0" until a test says otherwise."""
    model.feel, model.feel_prompts, model.act, model.act_prompts = "neutral", [], "0", []
    return model


class ChatModel(StubModel):
    def __init__(self):
        super().__init__()
        with_reads(self)

    async def generate_answer(self, prompt, params):
        read = reads(self, prompt)
        return read if read is not None else await super().generate_answer(prompt, params)


class ChatApiBase(base.ApiBase):
    def setUp(self):
        super().setUp()
        self.model = ChatModel()

    def tenant(self):
        return base.open_tenant(self.root, "local")          # looked up here, so test_on_pg can swap it

    def template(self, **kw):
        body = {"name": "Mira", "first_line": "You're late, {{user}}.", **kw}
        return self.post("/templates", body, 201).json()

    def player(self, **kw):
        return self.post("/players", {"name": "Eli", "guard": False, **kw}, 201).json()

    def scenario(self, opening=(), **preset):
        body = {"name": "Heist", "opening": [{"kind": k, "text": x} for k, x in opening],
                "extra": {"preset": preset} if preset else {}}
        return self.post("/scenarios", body, 201).json()

    def chat(self, status=201, **body):
        r = self.post("/chats", body, status)
        return r.json()

    def stored(self, chat_id):
        return self.tenant().chats.load(chat_id)

    def mark(self, chat):
        return self.tenant().chats.pairing(chat.template_id, chat.player_id).memory.swept_sessions.get(chat.id)


class Opening(ChatApiBase):
    def setUp(self):
        super().setUp()
        self.mira, self.eli = self.template(), self.player()

    def start(self, **kw):
        return self.chat(template_id=self.mira["id"], player_id=kw.pop("player_id", self.eli["id"]), **kw)

    def test_a_chat_opens_with_the_cards_greeting_in_the_players_name(self):
        c = self.start()
        self.assertEqual([(m["role"], m["content"]) for m in c["messages"]], [("char", "You're late, Eli.")])
        self.assertEqual((c["title"], c["revision"], c["scenario_id"], c["relationship"]), ("Mira", 1, "", None))

    def test_a_greeting_by_index_then_the_first_that_isnt_empty_then_a_generic_one(self):
        t = self.template(first_line="", extra={"card": {"alternate_greetings": ["", "Oh, it's {{user}}."]}})
        pick = lambda i: self.chat(template_id=t["id"], player_id=self.eli["id"], greeting_index=i)["messages"][0]["content"]
        self.assertEqual(pick(2), "Oh, it's Eli.")
        self.assertEqual(pick(0), "Oh, it's Eli.")                 # empty: the first that isn't
        self.assertEqual(pick(9), "Oh, it's Eli.")
        both = self.template(first_line="First.", extra={"card": {"alternate_greetings": ["Second."]}})
        pick = lambda i: self.chat(template_id=both["id"], player_id=self.eli["id"], greeting_index=i)["messages"][0]["content"]
        self.assertEqual((pick(0), pick(1)), ("First.", "Second."))
        bare = self.template(name="Tam", first_line="")
        self.assertEqual(self.chat(template_id=bare["id"], player_id=self.eli["id"])["messages"][0]["content"],
                         "*Tam looks up as you arrive, ready to talk.*")

    def test_without_a_player_the_projects_only_one_and_else_a_refusal(self):
        self.assertEqual(self.chat(template_id=self.mira["id"])["player_id"], self.eli["id"])
        self.player(name="Ash")
        r = self.post("/chats", {"template_id": self.mira["id"]}, 409)
        self.assertEqual(r.json()["type"], "urn:narrative-engine:problem:no-player")
        self.post("/chats", {"template_id": "nope", "player_id": self.eli["id"]}, 404)
        self.post("/chats", {"template_id": self.mira["id"], "player_id": "nope"}, 404)

    def test_new_chats_start_in_the_cards_style_and_with_the_players_guard(self):
        for start in ("story", "chat"):
            t = self.template(extra={"card": {"extensions": {"pantheon": {"writing": {"start_style": start}}}}})
            self.assertEqual(self.chat(template_id=t["id"], player_id=self.eli["id"])["options"]["style"], start)
        guarded = self.player(name="Ash", guard=True)
        self.assertTrue(self.chat(template_id=self.mira["id"], player_id=guarded["id"])["options"]["guard_user"])
        self.assertFalse(self.start()["options"]["guard_user"])

    def test_an_opening_scene_writes_its_messages_in_order(self):
        sc = self.scenario([("note_user", "Tip: use Narrate for the guards."),
                            ("narrator", "Rain hammers the dock, {{user}}."),
                            ("note_ai", "The cargo is stolen from {{char}}'s own brother.")],
                           scenario_note="ignored when there is a scene", trust=30, power_dynamic=-20)
        c = self.start(scenario_id=sc["id"])
        self.assertEqual([(m["role"], m["content"]) for m in c["messages"]], [
            ("system", "Tip: use Narrate for the guards."),
            ("narrator", "Rain hammers the dock, Eli."),
            ("char", "You're late, Eli."),
        ])
        self.assertEqual(c["memory"]["pinned"], ["Scenario setup, for the story to build toward (never state it "
                                                 "outright): The cargo is stolen from Mira's own brother."])
        self.assertEqual((c["scenario_id"], c["relationship"]["trust"], c["relationship"]["power_dynamic"],
                          c["relationship"]["social_acceptance"]), (sc["id"], 30.0, -20.0, None))
        self.assertEqual(c["relationship_summary"]["stage"], "Acquaintance")      # bond (0 + 30) / 2 = 15

    def test_a_char_line_in_the_scene_replaces_the_greeting(self):
        sc = self.scenario([("char", "*She waits.*")])
        self.assertEqual([(m["role"], m["content"]) for m in self.start(scenario_id=sc["id"])["messages"]],
                         [("char", "*She waits.*")])

    def test_a_scenario_without_a_scene_puts_its_note_before_the_greeting(self):
        sc = self.scenario(scenario_note="A storm.")
        self.assertEqual([m["content"] for m in self.start(scenario_id=sc["id"])["messages"]],
                         ["*A storm.*\n\nYou're late, Eli."])

    def test_a_scenarios_style_overrides_the_cards(self):
        self.assertEqual(self.start(scenario_id=self.scenario(style="story")["id"])["options"]["style"], "story")
        self.assertEqual(self.start(scenario_id=self.scenario(style="")["id"])["options"]["style"], "chat")

    def test_a_scenario_chats_own_recall_goes_when_it_is_cleared_or_cut_below_its_summary(self):
        c = self.start(scenario_id=self.scenario(trust=10)["id"])
        store = self.tenant().chats
        row = [{"key": "k", "vector": vec(1), "meta": {}}]
        chat = store.load(c["id"])
        chat.messages += [ChatMessage(role="user", content=f"m{i}") for i in range(4)]
        chat.memory.last_summarized_index, chat.memory.summary = 3, "s"
        chat = store.save(chat, chat.revision)
        store.recall_add(chat_owner(chat.id), "turn", row)
        self.post(f"/chats/{chat.id}/messages/{chat.messages[3].id}/truncate", {}, 200)      # keeps 4 > 3
        self.assertEqual(len(store.recall_rows(chat_owner(chat.id), "turn")), 1)
        self.post(f"/chats/{chat.id}/messages/{chat.messages[1].id}/truncate", {}, 200)      # below it
        self.assertEqual(store.recall_rows(chat_owner(chat.id), "turn"), [])
        store.recall_add(chat_owner(chat.id), "story", row)
        self.c.delete(self.base + f"/chats/{chat.id}/messages")
        self.assertEqual(store.recall_rows(chat_owner(chat.id), "story"), [])

    def test_a_missing_scenario_is_404(self):
        self.post("/chats", {"template_id": self.mira["id"], "player_id": self.eli["id"], "scenario_id": "x"}, 404)


class Messages(ChatApiBase):
    """companion's tests/test_messages.py: messages addressed by id; the summary's index and the
    pairing's fold mark move with what is removed."""

    def setUp(self):
        super().setUp()
        made = self.chat(template_id=self.template(name="Iris")["id"], player_id=self.player()["id"])
        store = self.tenant().chats
        c = store.load(made["id"])
        c.messages = [ChatMessage(role="char", content="hello")]
        for i in range(1, 7):
            c.messages.append(ChatMessage(role="user" if i % 2 else "char", content=f"m{i}",
                                          swipes=[] if i % 2 else [f"m{i}", f"m{i}-alt"]))
        c.memory.last_summarized_index, c.memory.summary = 4, "they talked"
        self.c0 = store.save(c, c.revision)
        p = store.pairing(c.template_id, c.player_id)
        p.memory.swept_sessions[c.id] = 5
        store.save_pairing(p, p.revision)
        self.url = f"/chats/{c.id}"

    def ids(self):
        return [m.id for m in self.c0.messages]

    def put(self, path, body, status):
        r = self.c.put(self.base + path, json=body)
        self.assertEqual(r.status_code, status, r.text)
        return r.json()

    def delete(self, path, status):
        r = self.c.delete(self.base + path)
        self.assertEqual(r.status_code, status, r.text)
        return r.json()

    def test_edit_a_players_message(self):
        self.put(f"{self.url}/messages/{self.ids()[1]}", {"content": "  changed "}, 200)
        self.assertEqual(self.stored(self.c0.id).messages[1].content, "changed")

    def test_edit_a_reply_edits_the_take_shown(self):
        m = self.put(f"{self.url}/messages/{self.ids()[2]}", {"content": "new"}, 200)["message"]
        self.assertEqual((m["content"], m["swipes"]), ("new", ["new", "m2-alt"]))

    def test_edit_refuses_empty(self):
        self.put(f"{self.url}/messages/{self.ids()[1]}", {"content": "  "}, 400)

    def test_delete_before_the_summary_shifts_both_indices(self):
        self.delete(f"{self.url}/messages/{self.ids()[2]}", 200)
        c = self.stored(self.c0.id)
        self.assertEqual((len(c.messages), c.memory.last_summarized_index, self.mark(c)), (6, 3, 4))

    def test_delete_after_the_marks_leaves_them(self):
        self.delete(f"{self.url}/messages/{self.ids()[6]}", 200)
        c = self.stored(self.c0.id)
        self.assertEqual((c.memory.last_summarized_index, self.mark(c)), (4, 5))

    def test_delete_refuses_the_greeting(self):
        self.delete(f"{self.url}/messages/{self.ids()[0]}", 400)

    def test_truncate_above_the_summary_keeps_it(self):
        r = self.post(f"{self.url}/messages/{self.ids()[4]}/truncate", {}, 200).json()
        c = self.stored(self.c0.id)
        self.assertEqual((r["removed"], len(c.messages), c.memory.summary, self.mark(c)), (2, 5, "they talked", 5))

    def test_truncate_below_the_summary_resets_it(self):
        r = self.post(f"{self.url}/messages/{self.ids()[1]}/truncate", {}, 200).json()
        c = self.stored(self.c0.id)
        self.assertEqual((r["removed"], c.memory.summary, c.memory.last_summarized_index, self.mark(c)),
                         (5, "", 0, 2))

    def test_an_unknown_message_is_404(self):
        self.put(f"{self.url}/messages/nope", {"content": "x"}, 404)
        self.delete(f"{self.url}/messages/nope", 404)
        self.post(f"{self.url}/messages/nope/truncate", {}, 404)
        self.put("/chats/nope/messages/x", {"content": "x"}, 404)

    def test_clear_keeps_the_opening_and_drops_the_fold_mark(self):
        c = self.delete(f"{self.url}/messages", 200)
        self.assertEqual(([m["content"] for m in c["messages"]], c["memory"]["summary"],
                          c["memory"]["last_summarized_index"]), (["hello"], "", 0))
        self.assertIsNone(self.mark(self.stored(self.c0.id)))

    def test_swipe_shows_another_take_of_the_last_reply(self):
        c = self.put(f"{self.url}/swipe", {"swipe_index": 1}, 200)
        self.assertEqual((c["messages"][6]["content"], c["messages"][6]["swipe_index"]), ("m6-alt", 1))
        c = self.put(f"{self.url}/swipe", {"swipe_index": 7}, 200)
        self.assertEqual(c["messages"][6]["content"], "m6-alt")             # out of range: unchanged

    def test_options_change_one_at_a_time_and_style_is_checked(self):
        r = self.c.patch(self.base + f"{self.url}/options", json={"style": "story"})
        self.assertEqual(r.json(), {"allow_side_characters": True, "style": "story", "suggest_actions": False,
                                    "guard_user": False, "reply_length": ""})
        self.assertEqual(self.c.patch(self.base + f"{self.url}/options", json={"guard_user": True}).json()["style"],
                         "story")
        self.assertEqual(self.c.patch(self.base + f"{self.url}/options", json={"style": "poem"}).status_code, 400)
        for length, status in (("short", 200), ("epic", 400), ("", 200)):
            self.assertEqual(self.c.patch(self.base + f"{self.url}/options", json={"reply_length": length}).status_code, status)

    def test_an_edit_made_while_a_turn_saved_lands_on_the_newer_chat(self):
        from chat import service
        t, real = self.tenant(), None
        store = t.chats
        real = store.save
        calls = []

        def racing(chat, expected):
            if not calls:                                # a turn saves first, between the read and this save
                calls.append(1)
                fresh = store.load(chat.id)
                fresh.messages.append(ChatMessage(role="user", content="sent meanwhile"))
                real(fresh, fresh.revision)
            return real(chat, expected)
        store.save = racing
        service.edit_message(t, self.c0.id, self.ids()[1], "edited")
        c = store.load(self.c0.id)
        self.assertEqual((c.messages[1].content, c.messages[-1].content), ("edited", "sent meanwhile"))

    def test_the_list_pages_summaries_and_delete_takes_the_mark_and_recall(self):
        self.tenant().chats.recall_add(chat_owner(self.c0.id), "turn", [{"key": "k", "vector": vec(1), "meta": {}}])
        page = self.c.get(self.base + "/chats?limit=1").json()
        self.assertEqual((page["items"][0]["messages"], page["next_cursor"]), (7, None))
        self.assertEqual(set(page["items"][0]), {"id", "title", "template_id", "player_id", "scenario_id",
                                                 "updated_at", "messages", "last"})
        self.delete(self.url, 200)
        self.delete(self.url, 404)
        self.assertIsNone(self.mark(self.c0))
        self.assertEqual(self.tenant().chats.recall_rows(chat_owner(self.c0.id), "turn"), [])

    def test_deleting_the_template_deletes_its_chats_and_pairing(self):
        self.delete(f"/templates/{self.c0.template_id}", 200)
        self.assertIsNone(self.stored(self.c0.id))
        self.assertEqual(self.tenant().chats.pairing(self.c0.template_id, self.c0.player_id).revision, 0)


class Settings(ChatApiBase):
    def test_companions_defaults_then_changes_within_bounds(self):
        s = self.c.get(self.base + "/chat-settings").json()
        self.assertEqual((s["summarize_after"], s["keep_recent"], s["summary_max_tokens"], s["recall_top_k"],
                          s["auto_facts_max_new"], s["recall_enabled"], s["longterm_consolidate"]),
                         (24, 12, 400, 4, 3, True, True))
        s = self.c.patch(self.base + "/chat-settings", json={"summarize_after": 30}).json()
        self.assertEqual((s["summarize_after"], s["keep_recent"]), (30, 12))
        self.assertEqual(self.c.get(self.base + "/chat-settings").json()["summarize_after"], 30)
        self.assertEqual(self.c.patch(self.base + "/chat-settings", json={"summarize_after": 5}).status_code, 422)


class PlayerInUse(ChatApiBase):
    """The persona in use, `chat-settings.default_player_id` (WHIMSY_FRONTEND_PLAN.md S-5, D-6)."""

    def use(self, player_id, status=200):
        r = self.c.patch(self.base + "/chat-settings", json={"default_player_id": player_id})
        self.assertEqual(r.status_code, status, r.text)
        return r.json()

    def test_a_new_chat_takes_the_one_in_use(self):
        mira, eli, wren = self.template(), self.player(), self.player(name="Wren")
        r = self.post("/chats", {"template_id": mira["id"]}, 409)
        self.assertEqual(r.json()["type"], "urn:narrative-engine:problem:no-player")
        self.assertEqual(self.use(wren["id"])["default_player_id"], wren["id"])
        self.assertEqual(self.chat(template_id=mira["id"])["player_id"], wren["id"])
        self.assertEqual(self.chat(template_id=mira["id"], player_id=eli["id"])["player_id"], eli["id"])  # named wins
        self.use("")
        self.post("/chats", {"template_id": mira["id"]}, 409)

    def test_only_a_player_of_the_project(self):
        mira, eli = self.template(), self.player()
        r = self.use("nobody", 400)
        self.assertEqual(r["type"], "urn:narrative-engine:problem:refused")
        self.assertEqual(self.c.get(self.base + "/chat-settings").json()["default_player_id"], "")
        self.use(eli["id"])
        self.assertEqual(self.c.patch(self.base + "/chat-settings", json={"summarize_after": 30}).json()
                         ["default_player_id"], eli["id"])                    # other changes keep it

    def test_a_default_whose_player_went_falls_back(self):
        mira, eli, wren = self.template(), self.player(), self.player(name="Wren")
        self.use(wren["id"])
        self.tenant().catalog.players.delete(wren["id"])                   # behind the API's back
        self.assertEqual(self.chat(template_id=mira["id"])["player_id"], eli["id"])     # the only one left


class DeletePlayer(ChatApiBase):
    """Deleting a player character leaves nothing behind (WHIMSY_FRONTEND_PLAN.md S-4, D-5)."""

    def test_their_chats_pairings_and_marks_go(self):
        mira, eli, wren = self.template(), self.player(), self.player(name="Wren")
        gone = self.chat(template_id=mira["id"], player_id=wren["id"])
        kept = self.chat(template_id=mira["id"], player_id=eli["id"])
        self.c.put(f"{self.base}/pairings/{mira['id']}/{wren['id']}/default", json={"trust": 20})
        self.c.put(f"{self.base}/pairings/{mira['id']}/{eli['id']}/default", json={"trust": 30})
        sc = self.post("/scenarios", {"name": "Heist", "player_id": wren["id"]}, 201).json()
        other = self.post("/scenarios", {"name": "Tea", "player_id": eli["id"]}, 201).json()
        self.c.patch(self.base + "/chat-settings", json={"default_player_id": wren["id"], "intimacy": True})
        self.assertEqual(self.c.delete(f"{self.base}/players/{wren['id']}").json(), {"ok": True})
        self.assertEqual(self.c.get(f"{self.base}/players/{wren['id']}").status_code, 404)
        self.assertEqual(self.c.get(f"{self.base}/chats/{gone['id']}").status_code, 404)
        self.assertEqual(self.c.get(f"{self.base}/chats/{kept['id']}").status_code, 200)
        self.assertEqual([p.key for p in self.tenant().chats.pairings()], [f"{mira['id']}__{eli['id']}"])
        s = self.c.get(self.base + "/chat-settings").json()
        self.assertEqual((s["default_player_id"], s["intimacy"]), ("", True))
        self.assertEqual(self.c.get(f"{self.base}/scenarios/{sc['id']}").json()["player_id"], "")
        self.assertEqual(self.c.get(f"{self.base}/scenarios/{other['id']}").json()["player_id"], eli["id"])

    def test_a_player_in_a_campaign_is_kept(self):
        camp, mara, tom, world, player, sc = self.start()
        chat = self.chat(template_id=mara["id"], player_id=player["id"])
        r = self.c.delete(f"{self.base}/players/{player['id']}")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["type"], "urn:narrative-engine:problem:refused")
        self.assertIn("in 1 campaign(s)", r.json()["detail"])
        self.assertEqual(self.c.get(f"{self.base}/players/{player['id']}").status_code, 200)
        self.assertEqual(self.c.get(f"{self.base}/chats/{chat['id']}").status_code, 200)
        self.c.delete(f"{self.base}/campaigns/{camp}")
        self.assertEqual(self.c.delete(f"{self.base}/players/{player['id']}").json(), {"ok": True})
        self.assertEqual(self.c.get(f"{self.base}/chats/{chat['id']}").status_code, 404)


class ChatList(ChatApiBase):
    """The rows Whimsy's chat list and rail show (WHIMSY_FRONTEND_PLAN.md S-6, D-7)."""

    def rows(self, query=""):
        return self.c.get(self.base + "/chats" + query).json()

    def add(self, chat_id, *messages):
        chats = self.tenant().chats
        chat = chats.load(chat_id)
        chat.messages.extend(ChatMessage(role=r, content=c) for r, c in messages)
        chats.save(chat, chat.revision)

    def test_each_row_has_the_start_of_the_newest_message(self):
        mira, eli = self.template(), self.player()
        chat = self.chat(template_id=mira["id"], player_id=eli["id"])
        self.assertEqual(self.rows()["items"][0]["last"], {"role": "char", "text": "You're late, Eli."})
        self.add(chat["id"], ("user", "x" * 250), ("system", "Only you see this."))
        row = self.rows()["items"][0]
        self.assertEqual(row["last"], {"role": "user", "text": "x" * 200})     # notes skipped, cut to 200
        self.assertEqual(row["messages"], 3)
        empty = self.tenant().chats.load(chat["id"])
        empty.messages = [ChatMessage(role="system", content="A note.")]
        self.tenant().chats.save(empty, empty.revision)
        self.assertIsNone(self.rows()["items"][0]["last"])

    def test_one_characters_chats_and_pages_over_them(self):
        mira, tom, eli = self.template(), self.template(name="Tom"), self.player()
        mine = {self.chat(template_id=mira["id"], player_id=eli["id"])["id"] for _ in range(3)}
        self.chat(template_id=tom["id"], player_id=eli["id"])
        self.assertEqual(len(self.rows()["items"]), 4)
        first = self.rows(f"?template_id={mira['id']}&limit=2")
        rest = self.rows(f"?template_id={mira['id']}&limit=2&cursor={first['next_cursor']}")
        self.assertEqual({r["id"] for r in first["items"] + rest["items"]}, mine)
        self.assertIsNone(rest["next_cursor"])
        self.assertEqual(self.rows("?template_id=nobody")["items"], [])


class ContextWindow(ChatApiBase):
    """A project's own context window (WHIMSY_FRONTEND_PLAN.md S-2, D-2): it lowers the app's (8192 here),
    never raises it, and every route that budgets a prompt or starts a memory job uses it."""

    def limit(self, n, status=200):
        r = self.c.patch(self.base + "/chat-settings", json={"context_limit": n})
        self.assertEqual(r.status_code, status, r.text)

    def test_zero_or_4096_to_131072(self):
        self.assertEqual(self.c.get(self.base + "/chat-settings").json()["context_limit"], 0)
        for n in (4096, 131072, 0):
            self.limit(n)
        for n in (3000, 4095, 131073, -1):
            self.limit(n, 422)
        self.assertEqual(self.c.get(self.base + "/chat-settings").json()["context_limit"], 0)

    def windows(self):
        """The window each route passed, by route."""
        from unittest import mock
        from campaign import service as campaign_service
        from chat import service as chat_service
        seen = {}

        def spy(module, name, pos=None, key=None):
            real = getattr(module, name)

            def call(*a, **kw):
                seen[name if module is campaign_service else "chat." + name] = kw[key] if key else a[pos]
                return real(*a, **kw)
            p = mock.patch.object(module, name, call)
            p.start()
            self.addCleanup(p.stop)
        spy(campaign_service, "preview", pos=4)
        spy(campaign_service, "debug", pos=2)
        spy(campaign_service, "turn", pos=5)
        spy(campaign_service, "rebuild_memory", pos=3)
        spy(chat_service, "turn", pos=4)
        spy(chat_service, "narrate", key="context_tokens")
        spy(chat_service, "sweep", pos=3)

        camp, *_ = self.start()
        self.post(f"/campaigns/{camp}/preview", {"input": "I look around."}, 200)
        self.c.get(f"{self.base}/campaigns/{camp}/debug")
        self.post(f"/campaigns/{camp}/turn", {"input": "I look around."}, 200)
        self.post(f"/campaigns/{camp}/memory/rebuild", {"dry_run": True})
        mira, eli = self.template(), self.player()
        chat = self.chat(template_id=mira["id"], player_id=eli["id"])
        self.post(f"/chats/{chat['id']}/turn", {"text": "Hello."}, 200)
        self.post(f"/chats/{chat['id']}/narrate", {}, 200)
        self.post(f"/chats/{chat['id']}/sweep", {})
        return seen

    def test_a_lower_limit_is_used_everywhere(self):
        self.limit(4096)
        seen = self.windows()
        self.assertEqual(set(seen), {"preview", "debug", "turn", "rebuild_memory", "chat.turn", "chat.narrate",
                                     "chat.sweep"})
        self.assertEqual(set(seen.values()), {4096}, seen)

    def test_no_limit_or_a_higher_one_is_the_apps(self):
        for n in (0, 16384):
            self.limit(n)
            self.assertEqual(set(self.windows().values()), {8192})

    def test_other_projects_keep_the_apps(self):
        self.limit(4096)
        self.base = "/api/v1/projects/other"
        self.assertEqual(set(self.windows().values()), {8192})


if __name__ == "__main__":
    unittest.main()
