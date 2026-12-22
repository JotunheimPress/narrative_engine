"""What any implementation of campaign/ports.py's stores must do. Run by test_core.py on files and by
test_pg.py on Postgres: subclass with `store`, `tenant(project_id)` and `module` (the one holding
KEEP_CHECKPOINTS)."""
from __future__ import annotations

from unittest import mock

from campaign.models import Campaign, CampaignMember, CharacterKnowledge, Draft, DraftChange, Event, Template, World, WorldState
from campaign.ports import CampaignError, Refused, RevisionClash


class StoreContract:
    def new(self, **state):
        camp = Campaign(name="Test", world_id="w", scenario_id="s", player_id="p")
        return camp, self.store.create(camp, WorldState(**state))

    def test_a_new_campaign_starts_at_revision_1_with_one_event(self):
        camp, state = self.new(date="1995-10-14", location="Caer Wenallt")
        self.assertEqual((state.state_revision, state.campaign_id), (1, camp.id))
        events = self.store.read_events(camp.id)
        self.assertEqual([(e.type, e.seq, e.revision, e.world_time) for e in events],
                         [("campaign_created", 1, 1, "1995-10-14")])
        self.assertEqual(self.store.load_campaign(camp.id).state_revision, 1)
        with self.assertRaises(CampaignError):
            self.store.create(camp, WorldState())

    def test_commits_count_up_and_a_stale_one_is_refused(self):
        camp, s1 = self.new()
        s2 = self.store.commit(camp.id, [Event(type="player_action", source="player"),
                                         Event(type="narration", source="model")],
                               s1.model_copy(update={"location": "the library"}), expected_revision=1)
        self.assertEqual(s2.state_revision, 2)
        self.assertEqual(self.store.load_state(camp.id).location, "the library")
        with self.assertRaises(RevisionClash):
            self.store.commit(camp.id, [Event(type="narration")], s1, expected_revision=1)
        self.assertEqual([e.seq for e in self.store.read_events(camp.id)], [1, 2, 3])
        self.assertEqual([e.seq for e in self.store.read_events(camp.id, upto_revision=1)], [1])

    def test_checkpoints_keep_the_state_of_a_revision(self):
        camp, s1 = self.new(location="hall")
        self.assertEqual(self.store.checkpoint(camp.id, label="Arrival"), 1)
        self.store.commit(camp.id, [Event(type="narration")], s1.model_copy(update={"location": "lake"}), 1)
        self.assertEqual(self.store.checkpoints(camp.id), [1, 2])               # every commit keeps one
        self.assertEqual(self.store.checkpoint_list(camp.id)[1],
                         {"revision": 1, "label": "Arrival", "pinned": True, "undone": False})
        self.assertEqual(self.store.load_checkpoint(camp.id, 1).location, "hall")
        self.assertEqual(self.store.load_state(camp.id).location, "lake")

    def test_old_checkpoints_go_unless_pinned(self):
        camp, s = self.new()
        self.store.checkpoint(camp.id, "start")
        with mock.patch.object(self.module, "KEEP_CHECKPOINTS", 3):
            for _ in range(6):
                s = self.store.commit(camp.id, [Event(type="narration")], s, s.state_revision)
        self.assertEqual(self.store.checkpoints(camp.id), [1, 5, 6, 7])

    def test_two_campaigns_share_nothing(self):
        a, sa = self.new()
        b, sb = self.new()
        self.store.commit(a.id, [Event(type="discovery")],
                          sa.model_copy(update={"knowledge": [CharacterKnowledge(character_id="nimue", fact_id="x")]}), 1)
        self.assertEqual(self.store.load_state(b.id).knowledge, [])
        self.assertEqual([e.type for e in self.store.read_events(b.id)], ["campaign_created"])
        self.assertEqual({c.id for c in self.store.list_campaigns()}, {a.id, b.id})
        self.assertTrue(self.store.delete(a.id))
        self.assertEqual([c.id for c in self.store.list_campaigns()], [b.id])

    def test_save_campaign_never_moves_the_revision(self):
        camp, _ = self.new()
        self.store.save_campaign(camp.model_copy(update={"name": "Renamed", "state_revision": 99}))
        c = self.store.load_campaign(camp.id)
        self.assertEqual((c.name, c.state_revision), ("Renamed", 1))

    def test_ids_cant_leave_the_campaigns_folder(self):
        for bad in ("../x", ".hidden", "a/b", ""):
            with self.assertRaises(CampaignError):
                self.store.load_state(bad)

    def _three(self):
        camp, s = self.new(location="hall")
        s = self.store.commit(camp.id, [Event(type="narration", payload={"text": "two"})],
                              s.model_copy(update={"location": "stair"}), 1)
        s = self.store.commit(camp.id, [Event(type="narration", payload={"text": "three"})],
                              s.model_copy(update={"location": "tower"}), 2)
        return camp, s

    def test_rollback_undoes_turns_without_deleting_them(self):
        camp, s = self._three()
        back = self.store.rollback(camp.id, 2, expected_revision=3)
        self.assertEqual((back.state_revision, back.location), (4, "stair"))
        self.assertEqual(len(self.store.read_events(camp.id)), 4)                # nothing deleted
        self.assertEqual([e.payload.get("text") for e in self.store.read_timeline(camp.id)
                          if e.type == "narration"], ["two"])
        self.assertTrue(next(c for c in self.store.checkpoint_list(camp.id) if c["revision"] == 3)["undone"])
        for bad in (0, 4, 9):
            with self.assertRaises(CampaignError):
                self.store.rollback(camp.id, bad, expected_revision=4)
        with self.assertRaises(CampaignError):                                 # 3 was undone
            self.store.rollback(camp.id, 3, expected_revision=4)
        with self.assertRaises(RevisionClash):
            self.store.rollback(camp.id, 1, expected_revision=3)

    def test_a_branch_starts_from_a_revision_and_leaves_the_original(self):
        camp, s = self._three()
        new = Campaign(name="What if", world_id="w", player_id="p")
        b = self.store.branch(camp.id, 2, new)
        self.assertEqual((b.state_revision, b.location), (3, "stair"))
        copied = self.store.read_events(new.id)
        self.assertEqual([e.type for e in copied], ["campaign_created", "narration", "branched"])
        self.assertEqual({e.campaign_id for e in copied}, {new.id})
        self.assertEqual(self.store.load_campaign(new.id).branched_from, {"campaign_id": camp.id, "revision": 2})
        self.assertEqual(self.store.load_state(camp.id).location, "tower")    # original untouched
        with self.assertRaises(CampaignError):
            self.store.branch(camp.id, 9, Campaign())

    # ---- drafts (#34) ----
    def _draft(self, camp, **kw):
        return Draft(campaign_id=camp.id, base_revision=1, input="I knock.",
                     segments=[{"speaker": "", "member_id": "", "text": "Nobody answers."}],
                     changes=[DraftChange(id="place:0", kind="place", summary="Place: the yard", item="the yard")],
                     generated={"raw": "Nobody answers."}, **kw)

    def test_members_are_kept_replaced_and_go_with_their_campaign(self):
        camp, _ = self.new()
        other, _ = self.new()
        self.assertEqual(self.store.members(camp.id), [])
        gm = self.store.save_member(CampaignMember(campaign_id=camp.id, account_id="a1", role="gm"))
        self.store.save_member(CampaignMember(campaign_id=camp.id, account_id="a2", role="player", player_id="p"))
        self.store.save_member(gm.model_copy(update={"removed_at": "2026-12-22T00:00:00Z"}))   # replaced, not added
        rows = sorted(self.store.members(camp.id), key=lambda m: m.account_id)
        self.assertEqual([(m.account_id, m.role, m.player_id, m.removed_at) for m in rows],
                         [("a1", "gm", None, "2026-12-22T00:00:00Z"), ("a2", "player", "p", None)])
        self.assertEqual(self.store.members(other.id), [])                     # never another campaign's
        with self.assertRaises(CampaignError):
            self.store.members("nope")
        with self.assertRaises(CampaignError):
            self.store.save_member(CampaignMember(campaign_id="nope", account_id="a1", role="gm"))
        self.assertTrue(self.store.delete(camp.id))
        with self.assertRaises(CampaignError):
            self.store.members(camp.id)
        self.store.create(camp, WorldState())                                    # the same id again: none
        self.assertEqual(self.store.members(camp.id), [])

    def test_a_draft_is_kept_read_and_deleted(self):
        camp, s = self.new()
        d = self.store.save_draft(self._draft(camp))
        got = self.store.load_draft(camp.id, d.id)
        self.assertEqual(got.model_dump(), d.model_dump())
        self.assertEqual([x.id for x in self.store.list_drafts(camp.id)], [d.id])
        self.assertIsNone(self.store.load_draft(camp.id, "nope"))
        self.assertEqual(self.store.load_state(camp.id).state_revision, 1)        # a draft is no commit
        self.assertEqual([e.type for e in self.store.read_events(camp.id)], ["campaign_created"])
        self.assertTrue(self.store.delete_draft(camp.id, d.id))
        self.assertFalse(self.store.delete_draft(camp.id, d.id))
        self.assertEqual(self.store.list_drafts(camp.id), [])

    def test_one_open_draft_per_campaign(self):
        camp, _ = self.new()
        other, _ = self.new()
        d = self.store.save_draft(self._draft(camp))
        with self.assertRaises(Refused):
            self.store.save_draft(self._draft(camp))
        self.store.save_draft(d.model_copy(update={"input": "I knock again."}))     # the same one, replaced
        self.assertEqual([x.input for x in self.store.list_drafts(camp.id)], ["I knock again."])
        self.store.save_draft(self._draft(other))                                   # another campaign's is fine
        self.assertEqual(len(self.store.list_drafts(other.id)), 1)
        self.assertIsNone(self.store.load_draft(other.id, d.id))                    # never another's
        self.assertFalse(self.store.delete_draft(other.id, d.id))
        with self.assertRaises(CampaignError):
            self.store.save_draft(Draft(campaign_id="no-such-campaign"))

    def test_drafts_go_with_their_campaign_and_stay_through_rollback_and_branch(self):
        camp, s = self._three()
        d = self.store.save_draft(self._draft(camp))
        self.store.rollback(camp.id, 2, expected_revision=3)
        self.assertEqual([x.id for x in self.store.list_drafts(camp.id)], [d.id])
        new = Campaign(name="What if", world_id="w", player_id="p")
        self.store.branch(camp.id, 2, new)
        self.assertEqual(self.store.list_drafts(new.id), [])
        self.assertTrue(self.store.delete(camp.id))
        self.assertEqual(self.store.list_drafts(camp.id), [])
        self.store.create(camp, WorldState())                                        # same id again: no old draft
        self.assertEqual(self.store.list_drafts(camp.id), [])

    # ---- recall (WHIMSY_PARITY_PLAN.md D-5) ----
    def test_recall_rows_are_kept_by_kind_replaced_by_key_and_dropped(self):
        camp, _ = self.new()
        other, _ = self.new()
        v = bytes(range(16))
        self.store.recall_add(camp.id, "lore", [{"key": "a", "vector": v, "meta": {"text": "Ä \"x\""}},
                                                {"key": "b", "vector": v[::-1], "meta": {}}])
        self.store.recall_add(camp.id, "turn", [{"key": "a", "vector": v, "meta": {"seq": 3}}])
        self.store.recall_add(camp.id, "lore", [{"key": "a", "vector": v[:8], "meta": {"text": "new"}}])   # replaced
        self.assertEqual(self.store.recall_rows(camp.id, "lore"),
                         [{"key": "a", "vector": v[:8], "meta": {"text": "new"}}, {"key": "b", "vector": v[::-1], "meta": {}}])
        self.assertEqual(self.store.recall_rows(other.id, "lore"), [])
        self.store.recall_drop(camp.id, "lore", ["b", "missing"])
        self.assertEqual([r["key"] for r in self.store.recall_rows(camp.id, "lore")], ["a"])
        self.assertEqual([r["meta"] for r in self.store.recall_rows(camp.id, "turn")], [{"seq": 3}])
        self.store.recall_add(camp.id, "lore", [])
        self.store.recall_drop(camp.id, "lore", [])

    def test_recall_rows_go_with_their_campaign(self):
        camp, _ = self.new()
        self.store.recall_add(camp.id, "lore", [{"key": "a", "vector": b"1234", "meta": {}}])
        self.assertTrue(self.store.delete(camp.id))
        self.store.create(camp, WorldState())                                        # same id again: nothing kept
        self.assertEqual(self.store.recall_rows(camp.id, "lore"), [])

    def test_a_tenant_keeps_each_kind_in_its_project(self):
        a = self.tenant("spire")
        b = self.tenant("other")
        t = a.catalog.templates.save(Template(name="Mara"))
        a.catalog.worlds.save(World(name="Harbor", cast=[t.id]))
        self.assertEqual(a.catalog.templates.get(t.id).name, "Mara")
        self.assertIsNone(b.catalog.templates.get(t.id))
        self.assertEqual(b.catalog.worlds.list(), [])
        self.assertIsNone(a.catalog.templates.get("../x"))
        self.assertTrue(a.catalog.templates.delete(t.id))
        self.assertFalse(a.catalog.templates.delete(t.id))
        with self.assertRaises(CampaignError):
            self.tenant("../escape")
