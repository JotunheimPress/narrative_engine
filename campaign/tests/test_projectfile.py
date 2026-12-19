"""A project as one file (WHIMSY_PARITY_PLAN.md S-24, Whimsy #134; WHIMSY_CHAT_PLAN.md S-11): a clean start
in another project, merged without overwriting; campaigns stay behind (chat D-30). Runs on Postgres too
(test_on_pg).

    .venv/bin/python -m unittest campaign.tests.test_projectfile
"""
from __future__ import annotations

import io
import json
import warnings
import zipfile

from campaign import projectfile as pf
from campaign.files import open_tenant
from campaign.ports import CampaignError
from campaign.tests.test_api import ApiBase


def zip_of(files: dict, infos: dict = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, body in files.items():
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_DEFLATED
            for k, v in (infos or {}).get(name, {}).items():
                setattr(info, k, v)
            zf.writestr(info, body if isinstance(body, (bytes, str)) else json.dumps(body))
    return buf.getvalue()


def unzip(data: bytes) -> dict:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return {n: zf.read(n) for n in zf.namelist()}


class Base(ApiBase):
    def setUp(self):
        super().setUp()
        self.here = open_tenant(self.root, "local")
        self.there = open_tenant(self.root, "elsewhere")

    def played(self):
        """A campaign with turns, a pinned checkpoint and a rollback (undone events stay in its log)."""
        cid, mara, tom, world, player, sc = self.start()
        self.model.tokens = ["Gulls cry over the pier."]
        self.post(f"/campaigns/{cid}/turn", {"input": "I wait."}, 200)
        kept = self.post(f"/campaigns/{cid}/checkpoints", {"label": "Before the vault"}, 201).json()["revision"]
        self.post(f"/campaigns/{cid}/turn", {"input": "I open the vault."}, 200)
        self.post(f"/campaigns/{cid}/rollback", {"revision": kept}, 200)
        self.post(f"/campaigns/{cid}/turn", {"input": "I leave it shut."}, 200)
        return cid

    def export(self, tenant=None) -> bytes:
        buf = io.BytesIO()
        self.manifest = pf.export_project(tenant or self.here, buf)
        return buf.getvalue()

    def into(self, tenant, data: bytes, dry_run=False) -> dict:
        return pf.import_file(tenant, pf.read_upload(data), dry_run)


class RoundTrip(Base):
    def test_the_catalog_comes_through_and_the_campaigns_stay_behind(self):
        self.played()
        data = self.export()
        self.assertEqual(self.manifest["counts"], {"templates": 2, "players": 1, "worlds": 1, "scenarios": 1,
                                                   "chat_settings": 0, "pairings": 0})
        self.assertEqual(json.loads(unzip(data)["manifest.json"]), self.manifest)
        self.assertEqual([n for n in unzip(data) if n.startswith("campaigns/")], [])
        r = self.into(self.there, data)
        self.assertEqual(r["added"], self.manifest["counts"])
        self.assertEqual((sum(r["skipped"].values()), r["left_out"]), (0, {"campaigns": 0}))
        for kind in pf.KINDS:
            mine, theirs = getattr(self.here.catalog, kind).list(), getattr(self.there.catalog, kind).list()
            self.assertEqual([x.model_dump(exclude={"project_id", "updated_at"}) for x in mine],    # saving stamps it
                             [x.model_dump(exclude={"project_id", "updated_at"}) for x in theirs], kind)
            self.assertTrue(all(x.project_id == "elsewhere" for x in theirs))
        self.assertEqual(self.there.campaigns.list_campaigns(), [])

    def test_nothing_is_overwritten(self):
        self.played()
        data = self.export()
        world = self.here.catalog.worlds.list()[0]
        self.here.catalog.worlds.save(world.model_copy(update={"name": "Renamed here"}))
        r = self.into(self.here, data)
        self.assertEqual(sum(r["added"].values()), 0)
        self.assertEqual(r["skipped"], self.manifest["counts"])
        self.assertEqual({(x["kind"], x["name"]) for x in r["skipped_items"]} >= {("worlds", "Lantern Harbor")}, True)
        self.assertEqual(self.here.catalog.worlds.get(world.id).name, "Renamed here")

    def test_what_is_missing_is_added_back(self):
        self.played()
        data = self.export()
        p = self.here.catalog.players.list()[0]
        self.here.catalog.players.delete(p.id)
        r = self.into(self.here, data)
        self.assertEqual((r["added"]["players"], sum(r["added"].values())), (1, 1))
        self.assertEqual(self.here.catalog.players.get(p.id).name, p.name)

    def test_a_dry_run_writes_nothing(self):
        self.played()
        r = self.into(self.there, self.export(), dry_run=True)
        self.assertEqual((r["added"]["templates"], r["dry_run"]), (2, True))
        self.assertEqual((self.there.catalog.worlds.list(), self.there.campaigns.list_campaigns()), ([], []))

    def test_a_failed_write_removes_what_it_added(self):
        self.played()
        data = self.export()
        worlds = self.there.catalog.worlds

        def boom(item):
            raise OSError("disk full")
        worlds.save = boom                                    # after the templates and players were added
        with self.assertRaises(OSError):
            self.into(self.there, data)
        for kind in pf.KINDS:
            self.assertEqual(getattr(self.there.catalog, kind).list(), [], kind)

    # snapshot and restore copy a campaign whole: the project file no longer does, the backup will (#99)
    def test_restore_refuses_a_campaign_already_there(self):
        cid = self.played()
        copy = pf.snapshot(self.here, cid)
        with self.assertRaises(CampaignError):
            self.here.campaigns.restore(copy)
        self.assertEqual(self.here.campaigns.read_events(cid), copy.events)

    def test_a_turn_committed_while_exporting_doesnt_tear_the_campaign(self):
        cid = self.played()
        store = self.here.campaigns
        kept = next(c["revision"] for c in store.checkpoint_list(cid) if c["pinned"])
        real, calls = store.load_state, []

        def load_state(c):                      # snapshot's read came before the turn; later reads see it
            calls.append(c)
            return store.load_checkpoint(c, kept) if len(calls) == 1 else real(c)
        store.load_state = load_state
        copy = pf.snapshot(self.here, cid)
        self.assertEqual(copy.events[-1].revision, kept)
        self.assertTrue(copy.checkpoints and max(copy.checkpoints) == kept)
        self.assertEqual(copy.campaign.state_revision, kept)

    def test_an_empty_project_goes_out_and_in(self):
        r = self.into(self.there, self.export())
        self.assertEqual((sum(r["added"].values()), sum(r["skipped"].values())), (0, 0))


class Refusals(Base):
    def files(self):
        self.played()
        return unzip(self.export())

    def refused(self, data: bytes, says: str):
        with self.assertRaises(pf.ProjectFileError) as cm:
            pf.read_upload(data)
        self.assertIn(says, str(cm.exception))

    def test_what_isnt_a_project_file(self):
        f = self.files()
        m = json.loads(f["manifest.json"])
        self.refused(b"not a zip", "not a readable zip file")
        self.refused(zip_of({k: v for k, v in f.items() if k != "manifest.json"}), "no manifest.json")
        self.refused(zip_of({**f, "manifest.json": {**m, "format": "whimsy_library"}}), "not a project file")
        self.refused(zip_of({**f, "manifest.json": [1]}), "not a project file")
        self.refused(zip_of({**f, "manifest.json": {**m, "version": pf.VERSION + 1}}), "newer version")
        self.refused(zip_of({**f, "manifest.json": {**m, "version": True}}), "no valid version")
        self.refused(zip_of({**f, "manifest.json": "{"}), "unreadable")

    def test_names_that_dont_belong(self):
        f = self.files()
        for name in ("../x.json", "/etc/passwd", "templates/.hidden.json", "templates/a\\b.json", "notes.txt",
                     "campaigns/x/recall/lore.json", "campaigns/x/checkpoints/a.json", "templates/a/b.json"):
            self.refused(zip_of({**f, name: "{}"}), "not part of a project file")
        dup = io.BytesIO()
        with zipfile.ZipFile(dup, "w") as zf:
            for n, b in f.items():
                zf.writestr(n, b)
            with warnings.catch_warnings():                                # the duplicate is the point
                warnings.simplefilter("ignore", UserWarning)
                zf.writestr("manifest.json", f["manifest.json"])
        self.refused(dup.getvalue(), "manifest.json: not part of a project file")

    def test_archives_that_could_do_harm(self):
        f = self.files()
        name = next(n for n in f if n.startswith("templates/"))
        self.refused(zip_of(f, {name: {"external_attr": 0o120777 << 16}}), "links aren't allowed")
        self.refused(zip_of({**f, "campaigns/zz/events.jsonl": " " * (2 * 1024 ** 2)}), "compressed too tightly")
        for limit, value, says in (("MAX_ENTRIES", 3, "too many files"), ("MAX_FILE", 100, "is too large"),
                                   ("MAX_TOTAL", 2000, "too large")):
            old = getattr(pf, limit)
            setattr(pf, limit, value)
            try:
                self.refused(zip_of(f), says)
            finally:
                setattr(pf, limit, old)

    def test_damaged_records_and_campaigns(self):
        f = self.files()
        name = next(n for n in f if n.startswith("worlds/"))
        world = json.loads(f[name])
        self.refused(zip_of({**f, name: {**world, "id": "other"}}), "not its file name")
        self.refused(zip_of({**f, name: {**world, "cast": "x"}}), name)
        self.refused(zip_of({**f, name: "{"}), name)

    def test_a_version_1_files_campaigns_are_counted_never_read(self):
        cid = self.played()
        old = {**self.files_v1(cid), f"campaigns/{cid}/events.jsonl": "not json", "campaigns/x/campaign.json": "{"}
        r = self.into(self.there, zip_of(old))
        self.assertEqual((r["added"]["worlds"], r["left_out"]), (1, {"campaigns": 2}))
        self.assertEqual(self.there.campaigns.list_campaigns(), [])

    def files_v1(self, cid) -> dict:
        """A file as v1 wrote it: the catalog, and each campaign's folder."""
        f = unzip(self.export())
        copy = pf.snapshot(self.here, cid)
        base = f"campaigns/{cid}"
        return {**f, "manifest.json": {**json.loads(f["manifest.json"]), "version": 1},
                f"{base}/campaign.json": copy.campaign.model_dump_json(),
                f"{base}/state.json": copy.state.model_dump_json(),
                f"{base}/events.jsonl": "".join(e.model_dump_json() + "\n" for e in copy.events)}


class Api(Base):
    def test_out_and_in_over_http(self):
        cid = self.played()
        out = self.c.get(f"{self.base}/export")
        self.assertEqual((out.status_code, out.headers["content-type"]), (200, "application/zip"))
        self.assertRegex(out.headers["content-disposition"], r'attachment; filename="narrative-engine-project-\d{4}-\d\d-\d\d\.zip"')
        there = "/api/v1/projects/elsewhere"
        r = self.c.post(f"{there}/imports/project?dry_run=true", content=out.content,
                        headers={"content-type": "application/zip"})
        self.assertEqual((r.status_code, r.json()["added"]["templates"]), (201, 2))
        self.assertEqual(self.c.get(f"{there}/templates").json()["items"], [])
        r = self.c.post(f"{there}/imports/project", content=out.content, headers={"content-type": "application/zip"})
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual(len(self.c.get(f"{there}/templates").json()["items"]), 2)
        self.assertEqual(self.c.get(f"{there}/campaigns/{cid}").status_code, 404)      # a clean start
        bad = self.c.post(f"{there}/imports/project", content=b"nope", headers={"content-type": "application/zip"})
        self.assertEqual(bad.status_code, 400)
        old = pf.MAX_UPLOAD
        pf.MAX_UPLOAD = 10
        try:
            r = self.c.post(f"{there}/imports/project", content=out.content, headers={"content-type": "application/zip"})
            self.assertEqual((r.status_code, r.json()["detail"]), (400, "the file is too large"))
        finally:
            pf.MAX_UPLOAD = old
