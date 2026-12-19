"""What any chat store must do (chat/ports.py). Run on files and, with NE_PG_LIVE=1, on Postgres
(chat/tests/test_store.py): subclass with `tenant(project_id)`."""
from __future__ import annotations

import threading

from campaign.ports import CampaignError, NotFound, RevisionClash
from chat.models import Chat, ChatMessage, MemoryFact, Pairing, chat_owner, pair_owner


def vec(*xs) -> bytes:
    import array
    return array.array("f", xs).tobytes()


class ChatStoreContract:
    def setUp(self):
        super().setUp()
        self.store = self.tenant("local").chats

    def new(self, **kw):
        return self.store.create(Chat(template_id=kw.pop("template_id", "t1"), player_id="p1", **kw))

    def test_a_new_chat_is_at_revision_1_and_reads_back_whole(self):
        chat = self.new(title="Tea", messages=[ChatMessage(role="char", content="Hello, \u0000you.")])
        self.assertEqual((chat.revision, chat.project_id), (1, "local"))
        back = self.store.load(chat.id)
        self.assertEqual(back, chat)
        self.assertEqual(back.messages[0].content, "Hello, \u0000you.")
        with self.assertRaises(CampaignError):
            self.store.create(chat)

    def test_a_save_counts_up_and_a_stale_one_is_refused(self):
        chat = self.new()
        chat.messages.append(ChatMessage(role="user", content="Hi"))
        two = self.store.save(chat, expected_revision=1)
        self.assertEqual(two.revision, 2)
        self.assertEqual(two.created_at, chat.created_at)
        self.assertEqual([m.content for m in self.store.load(chat.id).messages], ["Hi"])
        with self.assertRaises(RevisionClash):
            self.store.save(chat, expected_revision=1)
        with self.assertRaises(NotFound):
            self.store.save(Chat(), expected_revision=1)

    def test_two_saves_from_one_read_let_only_one_through(self):
        chat = self.new()
        results = []

        def one(text):
            c = chat.model_copy(deep=True)
            c.title = text
            try:
                results.append(self.store.save(c, expected_revision=1).title)
            except RevisionClash:
                results.append("clash")
        ts = [threading.Thread(target=one, args=(f"t{i}",)) for i in range(4)]
        [t.start() for t in ts], [t.join() for t in ts]
        self.assertEqual(results.count("clash"), 3)
        self.assertEqual(self.store.load(chat.id).revision, 2)

    def test_the_list_is_newest_change_first(self):
        a, b = self.new(title="a"), self.new(title="b")
        self.store.save(a, 1)
        self.assertEqual([c.title for c in self.store.list()], ["a", "b"])

    def test_a_deleted_chat_takes_its_recall_rows_and_nothing_else(self):
        chat, other = self.new(), self.new()
        self.store.recall_add(chat_owner(chat.id), "turn", [{"key": "k", "vector": vec(1, 0), "meta": {"at": 1}}])
        self.store.recall_add(chat_owner(other.id), "turn", [{"key": "k", "vector": vec(0, 1), "meta": {}}])
        self.assertTrue(self.store.delete(chat.id))
        self.assertFalse(self.store.delete(chat.id))
        self.assertIsNone(self.store.load(chat.id))
        self.assertEqual(self.store.recall_rows(chat_owner(chat.id), "turn"), [])
        self.assertEqual(len(self.store.recall_rows(chat_owner(other.id), "turn")), 1)

    def test_bad_ids_find_nothing(self):
        self.assertIsNone(self.store.load("../x"))
        self.assertFalse(self.store.delete("../x"))

    def test_a_pairing_starts_empty_and_saves_by_revision(self):
        p = self.store.pairing("t1", "p1")
        self.assertEqual((p.revision, p.relationship.trust, p.memory.facts), (0, 0.0, []))
        p.relationship.trust = 12.5
        p.memory.facts.append(MemoryFact(text="She likes rain."))
        one = self.store.save_pairing(p, expected_revision=0)
        self.assertEqual(one.revision, 1)
        back = self.store.pairing("t1", "p1")
        self.assertEqual((back.relationship.trust, back.memory.facts[0].text), (12.5, "She likes rain."))
        with self.assertRaises(RevisionClash):
            self.store.save_pairing(p, expected_revision=0)
        self.assertEqual(self.store.save_pairing(back, 1).revision, 2)
        self.assertEqual(self.store.pairing("t1", "p2").revision, 0)            # another player character

    def test_two_first_saves_of_a_pairing_let_only_one_through(self):
        results = []

        def one(trust):
            try:
                self.store.save_pairing(Pairing(template_id="t9", player_id="p1", relationship={"trust": trust}), 0)
                results.append(trust)
            except RevisionClash:
                results.append("clash")
        ts = [threading.Thread(target=one, args=(float(i),)) for i in range(4)]
        [t.start() for t in ts], [t.join() for t in ts]
        self.assertEqual(results.count("clash"), 3)
        self.assertEqual(self.store.pairing("t9", "p1").revision, 1)

    def test_dropping_a_template_takes_its_chats_pairings_and_recall(self):
        mine, kept = self.new(template_id="t1"), self.new(template_id="t2")
        self.store.save_pairing(Pairing(template_id="t1", player_id="p1"), 0)
        self.store.save_pairing(Pairing(template_id="t2", player_id="p1"), 0)
        for owner in (pair_owner("t1", "p1"), pair_owner("t2", "p1"), chat_owner(mine.id)):
            self.store.recall_add(owner, "turn", [{"key": "k", "vector": vec(1), "meta": {}}])
        self.assertEqual(self.store.drop_template("t1"), 1)
        self.assertIsNone(self.store.load(mine.id))
        self.assertIsNotNone(self.store.load(kept.id))
        self.assertEqual(self.store.pairing("t1", "p1").revision, 0)
        self.assertEqual(self.store.pairing("t2", "p1").revision, 1)
        self.assertEqual(self.store.recall_rows(pair_owner("t1", "p1"), "turn"), [])
        self.assertEqual(self.store.recall_rows(chat_owner(mine.id), "turn"), [])
        self.assertEqual(len(self.store.recall_rows(pair_owner("t2", "p1"), "turn")), 1)

    def test_dropping_a_player_takes_their_chats_pairings_and_recall(self):     # WHIMSY_FRONTEND_PLAN.md S-4
        mine = self.store.create(Chat(template_id="t1", player_id="p2"))
        also = self.store.create(Chat(template_id="t2", player_id="p2"))
        kept = self.new(template_id="t1")                                         # p1's
        for t_, p_ in (("t1", "p2"), ("t2", "p2"), ("t1", "p1"), ("t1", "xp2")):
            self.store.save_pairing(Pairing(template_id=t_, player_id=p_), 0)
        owners = (pair_owner("t1", "p2"), pair_owner("t2", "p2"), pair_owner("t1", "p1"), pair_owner("t1", "xp2"),
                  chat_owner(mine.id), chat_owner(kept.id))
        for owner in owners:
            self.store.recall_add(owner, "turn", [{"key": "k", "vector": vec(1), "meta": {}}])
        self.assertEqual(self.store.drop_player("p2"), 2)
        self.assertEqual((self.store.load(mine.id), self.store.load(also.id)), (None, None))
        self.assertIsNotNone(self.store.load(kept.id))
        self.assertEqual([p.key for p in self.store.pairings()], ["t1__p1", "t1__xp2"])
        self.assertEqual([len(self.store.recall_rows(o, "turn")) for o in owners], [0, 0, 1, 1, 0, 1])
        self.assertEqual(self.tenant("elsewhere").chats.drop_player("p1"), 0)
        self.assertIsNotNone(self.store.load(kept.id))

    def test_recall_rows_add_replace_and_drop_by_key(self):
        o = pair_owner("t1", "p1")
        self.store.recall_add(o, "turn", [{"key": "a", "vector": vec(1, 2), "meta": {"text": "x"}},
                                          {"key": "b", "vector": vec(3), "meta": {}}])
        self.store.recall_add(o, "turn", [{"key": "a", "vector": vec(5), "meta": {"text": "y"}}])
        self.store.recall_add(o, "fact", [{"key": "a", "vector": vec(9), "meta": {}}])
        rows = self.store.recall_rows(o, "turn")
        self.assertEqual([(r["key"], r["vector"], r["meta"]) for r in rows],
                         [("a", vec(5), {"text": "y"}), ("b", vec(3), {})])
        self.store.recall_drop(o, "turn", ["a"])
        self.assertEqual([r["key"] for r in self.store.recall_rows(o, "turn")], ["b"])
        self.assertEqual(len(self.store.recall_rows(o, "fact")), 1)

    def test_two_projects_share_nothing(self):
        chat = self.new()
        self.store.save_pairing(Pairing(template_id="t1", player_id="p1"), 0)
        self.store.recall_add(pair_owner("t1", "p1"), "turn", [{"key": "k", "vector": vec(1), "meta": {}}])
        other = self.tenant("elsewhere").chats
        self.assertIsNone(other.load(chat.id))
        self.assertEqual(other.list(), [])
        self.assertEqual(other.pairing("t1", "p1").revision, 0)
        self.assertEqual(other.recall_rows(pair_owner("t1", "p1"), "turn"), [])
        self.assertEqual(other.drop_template("t1"), 0)
        self.assertIsNotNone(self.store.load(chat.id))

    # ---- for the project file (S-11) ----
    def test_pairings_lists_every_stored_pairing_of_this_project(self):
        self.store.save_pairing(Pairing(template_id="t2", player_id="p1", relationship={"trust": 3.0}), 0)
        self.store.save_pairing(Pairing(template_id="t1", player_id="p2"), 0)
        self.tenant("elsewhere").chats.save_pairing(Pairing(template_id="t3", player_id="p1"), 0)
        self.store.pairing("t4", "p1")                                          # never saved
        self.assertEqual([(p.key, p.revision) for p in self.store.pairings()], [("t1__p2", 1), ("t2__p1", 1)])
        self.assertEqual(self.store.pairings()[1].relationship.trust, 3.0)

    def test_a_restored_pairing_keeps_its_revision_and_is_never_written_over(self):
        p = Pairing(template_id="t1", player_id="p1", project_id="elsewhere", revision=5, updated_at="2026-01-02",
                    memory={"summary": "They met in the rain."})
        back = self.store.restore_pairing(p)
        self.assertEqual(back, p.model_copy(update={"project_id": "local"}))
        self.assertEqual(self.store.pairing("t1", "p1"), back)
        with self.assertRaises(CampaignError):
            self.store.restore_pairing(Pairing(template_id="t1", player_id="p1", memory={"summary": "Other"}))
        self.assertEqual(self.store.pairing("t1", "p1").memory.summary, "They met in the rain.")
        self.assertEqual(self.store.save_pairing(back, 5).revision, 6)

    def test_deleting_a_pairing_takes_its_recall_rows_and_nothing_else(self):
        self.store.save_pairing(Pairing(template_id="t1", player_id="p1"), 0)
        self.store.save_pairing(Pairing(template_id="t1", player_id="p2"), 0)
        for owner in (pair_owner("t1", "p1"), pair_owner("t1", "p2")):
            self.store.recall_add(owner, "turn", [{"key": "k", "vector": vec(1), "meta": {}}])
        self.assertTrue(self.store.delete_pairing("t1", "p1"))
        self.assertFalse(self.store.delete_pairing("t1", "p1"))
        self.assertEqual(self.store.pairing("t1", "p1").revision, 0)
        self.assertEqual(self.store.recall_rows(pair_owner("t1", "p1"), "turn"), [])
        self.assertEqual(self.store.pairing("t1", "p2").revision, 1)
        self.assertEqual(len(self.store.recall_rows(pair_owner("t1", "p2"), "turn")), 1)

    def test_a_chat_from_a_newer_engine_is_refused(self):
        chat = self.new()
        self.store.save(chat.model_copy(update={"schema_version": 99}), 1)
        with self.assertRaises(CampaignError):
            self.store.load(chat.id)
