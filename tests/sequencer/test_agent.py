import hashlib
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from sequencer import agent_tools, handoff, native, packets, setup, worker
from sequencer.providers import Proof
from sequencer.store import Refused, Store, digest, now

PROJECT = "fixture"
MAILBOX = "native"
FROM = "sender@fixture.invalid"
TO = "recipient@fixture.invalid"
SUBJECT = "Fixture subject"
BODY = "Synthetic information."


def packet(delay=0):
    return {"schema": "sequencer-handoff/v1", "id": "case-1", "project": PROJECT,
            "campaign": "example", "prospect": "publisher-1", "recipient": TO,
            "mailbox": MAILBOX, "sender": FROM, "steps": [
                {"subject": SUBJECT, "body": BODY, "delay_seconds": 0},
                {"subject": SUBJECT, "body": "Follow-up fixture.", "delay_seconds": delay},
            ]}


def evidence(**kwargs):
    return {"provider_id": "provider-sent", "internet_id": "<sent@fixture.invalid>", "thread_id": "thread-1",
            "sent_at": now(), "sender": FROM, "recipient": TO, "subject": SUBJECT, "body": BODY,
            "sent_match_count": 1, "in_reply_to": None, "cc": [], "bcc": []} | kwargs


class AgentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "workspace.sqlite"
        self.profile = setup.native_profile(MAILBOX, FROM, "gmail", 3)
        setup.configure(self.path, PROJECT, self.profile)
        self.store = Store(self.path)
        self.addCleanup(self.store.db.close)

    def start(self, delay=0):
        p = packets.stage(self.store, PROJECT, packet(delay))
        packets.approve(self.store, PROJECT, p["id"], p["digest"], "local reviewer")
        self.store.campaign(PROJECT, "example", "active")
        return [s["slot"] for s in p["slots"]]

    def test_provider_neutral_setup_preserves_existing_native_binding(self):
        generic = setup.native_profile("external", "external@fixture.invalid", None, 5)
        setup.configure(self.path, PROJECT, generic)
        self.assertEqual(self.store.profile("external")["provider"], "agent")
        self.assertEqual(native.due(self.store, PROJECT, "external")["pending"], [])
        setup.configure(self.path, PROJECT, self.profile | {"provider": None})
        self.assertEqual(self.store.profile(MAILBOX)["provider"], "gmail")
        with self.assertRaises(Refused):
            setup.configure(self.path, PROJECT, generic | {"provider": "zoho"})

    def test_setup_is_rerunnable_without_overwriting_cap_or_identity(self):
        self.store.cap(MAILBOX, 0)
        result = setup.configure(self.path, PROJECT, self.profile)
        self.assertEqual(result["mode"], "native")
        self.assertEqual(self.store.profile(MAILBOX)["daily_cap"], 0)
        with self.assertRaises(Refused):
            setup.configure(self.path, "other", self.profile | {"sender": "other@fixture.invalid"})
        self.assertIsNone(self.store.db.execute("SELECT * FROM projects WHERE id='other'").fetchone())

    def test_packet_is_atomic_scoped_and_requires_exact_local_approval(self):
        data = packet()
        bad = data | {"steps": [data["steps"][0], {"garbage": True}]}
        with self.assertRaises(Refused):
            packets.stage(self.store, PROJECT, bad)
        for table in ("packets", "queue", "enrollments", "campaigns"):
            self.assertEqual(self.store.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
        result = packets.stage(self.store, PROJECT, data)
        self.assertTrue(packets.stage(self.store, PROJECT, data)["replayed"])
        with self.assertRaises(Refused):
            packets.stage(self.store, PROJECT, data | {"prospect": "different"})
        with self.assertRaises(Refused):
            packets.approve(self.store, PROJECT, result["id"], "bad-digest", "reviewer")
        self.store.campaign(PROJECT, "example", "active")
        self.assertIsNone(native.due(self.store, PROJECT, MAILBOX)["due"])
        self.store.project("neighbor")
        with self.assertRaises(Refused):
            packets.stage(self.store, "neighbor", data | {"project": "neighbor"})
        self.store.stage(result["enrollment"], 2, 0, SUBJECT, "Changed.")
        with self.assertRaises(Refused):
            packets.approve(self.store, PROJECT, result["id"], result["digest"], "reviewer")
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM decisions WHERE decision='approve'").fetchone()[0], 0)

    def test_native_sent_then_reply_stops_followup_and_export_is_opt_in(self):
        first, followup = self.start()
        self.assertEqual(native.due(self.store, PROJECT, MAILBOX)["due"]["slot"], first)
        self.assertEqual(native.claim(self.store, PROJECT, MAILBOX, first)["body"], BODY)
        with self.assertRaises(Refused):
            native.claim(self.store, PROJECT, MAILBOX, first)
        native.draft(self.store, PROJECT, MAILBOX, first, "provider-draft")
        due = native.due(self.store, PROJECT, MAILBOX)
        self.assertEqual(due["pending"][0]["provider_draft_id"], "provider-draft")
        self.assertIsNone(due["due"])
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM outcomes").fetchone()[0], 0)
        for bad in (evidence(body="Edited body"), evidence(sent_match_count=2), evidence(cc=[TO])):
            with self.assertRaises(Refused):
                native.sent(self.store, PROJECT, MAILBOX, first, bad)
        proof = evidence()
        native.sent(self.store, PROJECT, MAILBOX, first, proof)
        native.sent(self.store, PROJECT, MAILBOX, first, proof)
        due = native.due(self.store, PROJECT, MAILBOX)
        self.assertEqual(due["due"]["slot"], followup)
        self.assertEqual(due["threads"][0]["slot"], first)
        with self.assertRaises(Refused):
            native.claim(self.store, PROJECT, MAILBOX, followup)
        reply = {"provider_id": "actual-reply", "thread_id": "thread-1", "received_at": now(),
                 "sender": TO, "kind": "opt_out"}
        with self.assertRaises(Refused):
            native.reply(self.store, PROJECT, MAILBOX, first, reply | {"thread_id": "other"})
        native.reply(self.store, PROJECT, MAILBOX, first, reply)
        self.assertIsNone(native.due(self.store, PROJECT, MAILBOX)["due"])
        self.assertEqual(self.store.db.execute("SELECT value FROM suppressions").fetchone()[0], TO)
        bindings = [dict(project=PROJECT, workspace_id="hosted-workspace", project_id="hosted-project",
                         prospect_id="publisher-1", campaign_id="example", watch_id="watch", contact_id="contact",
                         contact_revision=str(uuid.uuid4()), association_revision=0,
                         recipient_sha256=hashlib.sha256(TO.encode()).hexdigest())]
        self.assertEqual(handoff.export(self.store, PROJECT, bindings)["events"], [])
        result = handoff.export(self.store, PROJECT, bindings, include_agent_attested=True)
        self.assertEqual({x["request"]["outcome"] for x in result["events"]}, {"contacted", "do_not_contact"})

    def test_review_existing_packet_after_first_observed_send(self):
        first, follow = self.start()
        native.claim(self.store, PROJECT, MAILBOX, first)
        native.sent(self.store, PROJECT, MAILBOX, first, evidence())
        packet_record = packets.read(self.store, PROJECT, "case-1")
        body = packet()["steps"][1]["body"]
        old = digest(FROM, TO, packet_record["enrollment"], 2, SUBJECT, body)
        db = self.store.db
        db.execute("INSERT INTO copy_versions VALUES (?,?,?,?)", (follow, old, SUBJECT, body))
        db.execute("UPDATE queue SET version=? WHERE id=?", (old, follow))
        db.execute("INSERT INTO decisions(slot,digest,decision,reviewer,at) VALUES (?,?,'approve','legacy',?)",
                   (follow, old, now()))
        self.assertIsNone(native.due(self.store, PROJECT, MAILBOX)["due"])
        with self.assertRaisesRegex(Refused, "restage"):
            self.store.decide(follow, old, "approve", "reviewer")
        result = packets.approve(self.store, PROJECT, "case-1", packet_record["digest"], "local reviewer")
        self.assertEqual(result["already_reserved"], 1)
        self.assertEqual(native.due(self.store, PROJECT, MAILBOX)["due"]["slot"], follow)
        self.assertEqual(db.execute("SELECT count(*) FROM attempts").fetchone()[0], 1)

    def test_alias_reply_holds_only_the_verified_thread(self):
        first, _ = self.start()
        native.claim(self.store, PROJECT, MAILBOX, first)
        native.sent(self.store, PROJECT, MAILBOX, first, evidence())
        result = native.reply(self.store, PROJECT, MAILBOX, first, {
            "provider_id": "alias-reply", "thread_id": "thread-1", "received_at": now(),
            "sender": "alias@fixture.invalid", "kind": "opt_out"})
        self.assertEqual(result["state"], "needs_review")
        self.assertIsNone(native.due(self.store, PROJECT, MAILBOX)["due"])
        self.assertEqual(self.store.db.execute("SELECT stopped FROM enrollments").fetchone()[0], "needs_review")
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM suppressions").fetchone()[0], 0)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM outcomes WHERE kind!='send'").fetchone()[0], 0)

    def test_native_delay_and_thread_are_checked_before_claim(self):
        first, followup = self.start(delay=600)
        native.claim(self.store, PROJECT, MAILBOX, first)
        proof = evidence()
        native.sent(self.store, PROJECT, MAILBOX, first, proof)
        self.assertIsNone(native.due(self.store, PROJECT, MAILBOX)["due"])
        later = proof["sent_at"] + 600
        check = {"thread_id": "thread-1", "parent_provider_id": "provider-sent", "checked_at": later,
                 "reply_found": False}
        with patch("sequencer.native.now", return_value=later):
            for bad in (check | {"checked_at": later - 121}, check | {"reply_found": True},
                        check | {"parent_provider_id": "wrong"}):
                with self.assertRaises(Refused):
                    native.claim(self.store, PROJECT, MAILBOX, followup, bad)
            claim = native.claim(self.store, PROJECT, MAILBOX, followup, check)
        self.assertEqual(claim["parent"], proof["internet_id"])

    def test_tick_scopes_work_and_does_not_touch_native_connection(self):
        self.start()
        self.store.project("other")
        self.store.mailbox("direct", "direct@fixture.invalid", "gmail", {"audience": "consumer"}, "d", 3)
        for project in (PROJECT, "other"):
            self.store.campaign(project, "direct", "active")
            e = self.store.enroll(project, "direct", "d-" + project, project + "@fixture.invalid", "direct")
            stage = self.store.stage(e, 1, 0, SUBJECT, BODY)
            self.store.decide(stage["slot"], stage["digest"], "approve", "reviewer")
        supplied = []

        class Fake:
            def scan(self, cursor):
                return "new-cursor", []
            def sent(self, row):
                return None
            def submit(self, row):
                supplied.append(row["recipient"])
                return Proof("provider", "thread")

        result = worker.tick(self.store, PROJECT, lambda _: Fake())
        self.assertEqual([r["mailbox"] for r in result["mailboxes"]], ["direct"])
        self.assertEqual(supplied, [])
        worker.tick(self.store, PROJECT, lambda _: Fake(), execute=True)
        self.assertEqual(supplied, [PROJECT + "@fixture.invalid"])

    def test_mcp_stdio_negotiates_and_exposes_scoped_tools(self):
        calls = [
            ("server/discover", {}),
            ("tools/list", {"_meta": {agent_tools.VERSION_KEY: agent_tools.MODERN}}),
            ("initialize", {"protocolVersion": "2025-11-25"}),
            ("notifications/initialized", {}),
            ("tools/call", {"name": "stage_sequence", "arguments": {"packet": packet()}}),
            ("tools/call", {"name": "approve_packet", "arguments": {}}),
        ]
        lines = []
        for i, (method, params) in enumerate(calls):
            req = {"jsonrpc": "2.0", "method": method, "params": params}
            if not method.startswith("notifications/"):
                req["id"] = i
            lines.append(json.dumps(req))
        result = subprocess.run([sys.executable, "-m", "sequencer", "--db", str(self.path), "mcp", PROJECT],
                                input="\n".join(lines) + "\n", capture_output=True, text=True, check=True,
                                timeout=15)
        got = {row["id"]: row["result"] for row in map(json.loads, result.stdout.splitlines())}
        self.assertIn("2026-07-28", got[0]["supportedVersions"])
        self.assertIn("record_native_sent", [t["name"] for t in got[1]["tools"]])
        stage = next(t for t in got[1]["tools"] if t["name"] == "stage_sequence")
        self.assertEqual(stage["inputSchema"]["properties"]["packet"]["properties"]["schema"]["const"],
                         "sequencer-handoff/v1")
        self.assertEqual(got[2]["protocolVersion"], "2025-11-25")
        self.assertEqual(json.loads(got[4]["content"][0]["text"])["state"], "needs_review")
        self.assertTrue(got[5]["isError"])

    def test_upgrade_keeps_original_direct_data(self):
        path = self.path.with_name("older.sqlite")
        path.touch(mode=0o600)
        db = sqlite3.connect(path)
        try:
            db.executescript((Path(__file__).resolve().parents[2] / "sequencer" / "schema.sql").read_text())
            db.execute("INSERT INTO workspace VALUES (1, 'old')")
            db.execute("INSERT INTO projects(id) VALUES ('old')")
            db.execute("""INSERT INTO mailboxes(id,sender,provider,settings,credential_ref,daily_cap)
                          VALUES ('old-gmail','old@fixture.invalid','gmail','{"audience":"consumer"}','old-ref',2)""")
            db.execute("INSERT INTO campaigns VALUES ('old','c','active')")
            db.execute("INSERT INTO prospects VALUES ('old','p','legacy@fixture.invalid')")
            db.execute("INSERT INTO enrollments VALUES ('e','old','c','p','old-gmail',NULL)")
            db.execute("INSERT INTO queue VALUES ('s','e',1,0,'v')")
            db.execute("INSERT INTO copy_versions VALUES ('s','v','Old message','Still held')")
            db.execute("INSERT INTO decisions VALUES (1,'s','v','approve','reviewer',1)")
            db.execute("INSERT INTO attempts VALUES ('s',1,'old-gmail','<original@fixture.invalid>',1,'unknown')")
            db.execute("PRAGMA user_version = 1")
            db.commit()
        finally:
            db.close()
        Store.upgrade(path)
        Store.upgrade(path)
        with Store(path) as installed:
            self.assertEqual(installed.db.execute("SELECT id FROM projects").fetchone()[0], "old")
            installed.check_binding("old", "old-gmail")
            self.assertEqual(installed.profile("old-gmail")["mode"], "direct")
            self.assertEqual(installed.db.execute("SELECT state FROM attempts").fetchone()[0], "unknown")
            self.assertEqual(installed.db.execute("SELECT wait_seconds FROM queue").fetchone()[0], 0)
            self.assertEqual(installed.version, 4)
