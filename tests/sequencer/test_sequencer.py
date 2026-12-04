import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from sequencer import handoff, legacy, worker
from sequencer.providers import Inbound, Proof
from sequencer.store import Refused, Store, now

ZOHO = {"region": "eu", "smtp_host": "smtppro.zoho.eu", "imap_host": "imappro.zoho.eu",
        "folders": ["INBOX", "Spam"], "sent_folder": "Sent"}
SUBJECT = "Fixture subject"
BODY = "Fixture plain text."
RECIPIENT = "recipient@fixture.invalid"


class Fake:
    def __init__(self):
        self.submissions = []
        self.server_sent = {}
        self.events = []
        self.blind = False
        self.ambiguous = False
        self.fail_scan = False

    def scan(self, cursor):
        if self.fail_scan:
            raise OSError("fixture scan failure")
        return (cursor or 0) + 1, self.events

    def submit(self, row):
        self.submissions.append(row)
        proof = Proof(f"remote-{len(self.submissions)}", "test-thread", now())
        self.server_sent[row["internet_id"]] = proof
        if self.ambiguous:
            raise TimeoutError("fixture response lost after accept")
        return proof

    def sent(self, row):
        if not self.blind:
            return self.server_sent.get(row["internet_id"])


class TestSequencer(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / "fixture.sqlite"
        Store.create(self.path)
        self.store = Store(self.path)
        self.addCleanup(self.store.db.close)
        self.store.project("fixture")
        self.store.mailbox("google1", "one@fixture.invalid", "gmail", {"audience": "consumer"}, "g1", 3)
        self.store.mailbox("google2", "two@fixture.invalid", "gmail", {"audience": "workspace"}, "g2", 1)
        self.store.mailbox("zoho1", "three@fixture.invalid", "zoho", ZOHO, "z1", 1)
        self.store.campaign("fixture", "campaign", "active")
        self.fake = Fake()

    def stage(self, prospect="one", recipient=RECIPIENT, mailbox="google1", step=1, body=BODY, approve=True):
        enrollment = self.store.enroll("fixture", "campaign", prospect, recipient, mailbox)
        packet = self.store.stage(enrollment, step, now(), SUBJECT, body)
        if approve:
            self.store.decide(packet["slot"], packet["digest"], "approve", "reviewer")
        return enrollment, packet

    def run_mailbox(self, mailbox="google1"):
        return worker.run(self.store, mailbox, lambda _: self.fake, execute=True)

    def test_dry_run_copy_changes_hold_and_exact_review(self):
        enrollment, packet = self.stage()
        original_due = self.store.db.execute("SELECT due FROM queue WHERE id=?", (packet["slot"],)).fetchone()[0]
        self.assertEqual(worker.run(self.store, "google1")["candidate"], packet["slot"])
        self.assertIsNone(self.store.profile("google1")["cursor"])
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM attempts").fetchone()[0], 0)
        self.store.stage(enrollment, 1, original_due, SUBJECT, "Different body")
        self.store.stage(enrollment, 1, original_due, SUBJECT, BODY)
        self.assertIsNone(self.run_mailbox()["attempt"])
        self.store.decide(packet["slot"], packet["digest"], "approve", "reviewer")
        self.assertEqual(self.run_mailbox()["state"], "accepted")
        self.assertEqual(self.fake.submissions[0]["body"], BODY)
        with self.assertRaises(Refused):
            self.store.stage(enrollment, 1, now(), SUBJECT, "Unapproved")

    def test_moving_approved_work_requires_a_new_review(self):
        enrollment, original = self.stage()
        for due, delay in ((0, 0), (0, 3600), (0, 0)):
            updated = self.store.stage(enrollment, 1, due, SUBJECT, BODY, wait_seconds=delay)
            self.assertIsNone(self.store.eligible("google1", now()))
            with self.assertRaises(Refused):
                self.store.decide(original["slot"], original["digest"], "approve", "reviewer")
            self.store.decide(updated["slot"], updated["digest"], "approve", "reviewer")
            self.assertIsNotNone(self.store.eligible("google1", now()))

    def test_known_recipient_opts_out_before_first_attempt(self):
        self.stage()
        self.fake.events = [Inbound("opt-before-send", RECIPIENT, (), "opt_out", now())]
        self.assertIsNone(self.run_mailbox()["attempt"])
        self.assertEqual(self.store.db.execute("SELECT value FROM suppressions").fetchone()[0], RECIPIENT)
        self.assertEqual(self.fake.submissions, [])

    def test_proven_sent_anchors_followup_and_opt_out_stops_other_mailbox(self):
        _, initial = self.stage()
        follow, _ = self.stage(step=2)
        self.run_mailbox()
        self.run_mailbox()
        self.assertEqual(len(self.fake.submissions), 2)
        self.assertEqual(self.fake.submissions[1]["parent"], self.fake.submissions[0]["internet_id"])
        self.assertEqual(self.fake.submissions[1]["thread_id"], "test-thread")
        self.assertEqual(self.fake.submissions[1]["sender"], "one@fixture.invalid")
        self.stage(step=3)
        self.fake.events = [Inbound("r1", RECIPIENT, (), "opt_out", now())]
        self.assertIsNone(self.run_mailbox()["attempt"])
        self.store.campaign("fixture", "other", "active")
        other = self.store.enroll("fixture", "other", "one", RECIPIENT, "zoho1")
        packet = self.store.stage(other, 1, now(), SUBJECT, BODY)
        self.store.decide(packet["slot"], packet["digest"], "approve", "reviewer")
        self.assertIsNone(self.run_mailbox("zoho1")["attempt"])
        self.assertEqual(self.store.db.execute("SELECT stopped FROM enrollments WHERE id=?", (follow,)).fetchone()[0],
                         "opt_out")
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM outcomes WHERE kind='opt_out'").fetchone()[0], 1)
        self.assertTrue(self.store.attempt_exists(initial["slot"]))

    def test_mailbox_caps_affinity_and_disconnect(self):
        self.stage("two", "two-to@fixture.invalid", "google2")
        self.stage("three", "three-to@fixture.invalid", "google2")
        self.stage("four", "four-to@fixture.invalid", "zoho1")
        self.assertEqual(self.run_mailbox("google2")["state"], "accepted")
        self.assertIsNone(self.run_mailbox("google2")["attempt"])
        self.assertIsNone(self.run_mailbox("google2")["attempt"])
        self.store.cap("zoho1", 0)
        self.assertIsNone(self.run_mailbox("zoho1")["attempt"])
        self.store.cap("zoho1", 1)
        self.assertEqual(self.run_mailbox("zoho1")["state"], "accepted")
        self.assertIsNone(self.store.profile("google1")["cursor"])
        self.assertEqual(self.store.profile("google2")["cursor"], "3")
        self.assertEqual(self.store.profile("zoho1")["cursor"], "2")
        with self.assertRaises(Refused):
            self.store.enroll("fixture", "campaign", "two", "two-to@fixture.invalid", "zoho1")
        self.store.disconnect("zoho1", "revoked")
        with self.assertRaises(Refused):
            self.run_mailbox("zoho1")
        with self.assertRaises(Refused):
            self.store.reconnect("zoho1")

    def test_timeout_after_provider_acceptance_never_resends(self):
        _, packet = self.stage()
        self.stage(step=2)
        self.fake.ambiguous = True
        self.fake.blind = True
        self.assertEqual(self.run_mailbox()["state"], "unknown")
        for _ in range(2):
            self.assertIsNone(self.run_mailbox()["attempt"])
        self.assertEqual(len(self.fake.submissions), 1)
        self.assertEqual(list(self.store.db.execute("SELECT * FROM outcomes")), [])
        self.fake.blind = False
        self.assertEqual(worker.collect(self.store, "google1", self.fake), [packet["slot"]])
        self.assertEqual(worker.collect(self.store, "google1", self.fake), [])
        self.assertEqual(len(self.fake.submissions), 1)
        history = self.store.db.execute("SELECT state FROM attempt_history WHERE slot=? ORDER BY id",
                                        (packet["slot"],))
        self.assertEqual([row["state"] for row in history], ["begun", "unknown", "observed"])

    def test_due_pause_and_hold_across_restarts(self):
        enrollment, packet = self.stage()
        self.store.stage(enrollment, 1, now() + 3600, SUBJECT, BODY)
        with Store(self.path) as reopened:
            self.assertIsNone(worker.run(reopened, "google1")["candidate"])
        self.store.stage(enrollment, 1, now(), SUBJECT, BODY)
        self.store.campaign("fixture", "campaign", "paused")
        self.assertIsNone(self.run_mailbox()["attempt"])
        self.store.campaign("fixture", "campaign", "active")
        self.store.decide(packet["slot"], packet["digest"], "hold", "reviewer")
        self.assertIsNone(self.run_mailbox()["attempt"])
        self.assertEqual(self.fake.submissions, [])

    def test_crash_on_either_side_of_provider_acceptance(self):
        _, before = self.stage()
        _, after = self.stage("two", "two-to@fixture.invalid", "google2")
        child = """
import os,sys
from sequencer.store import Store
with Store(sys.argv[1]) as s:
    item = s.reserve(sys.argv[2], int(sys.argv[3]))
    if item and sys.argv[4] == 'after':
        from pathlib import Path
        Path(sys.argv[5]).write_text(item['internet_id'])
    os._exit(39 if item else 40)
"""
        received = self.root / "synthetic-provider-ledger"
        for mailbox, side, packet in (("google1", "before", before), ("google2", "after", after)):
            revision = worker.sync(self.store, self.store.profile(mailbox), self.fake)
            failed = subprocess.run([sys.executable, "-c", child, str(self.path), mailbox, str(revision),
                                     side, str(received)], check=False)
            self.assertEqual(failed.returncode, 39)
            self.assertIsNone(self.run_mailbox(mailbox)["attempt"])
            self.assertEqual(self.fake.submissions, [])
            self.assertTrue(self.store.attempt_exists(packet["slot"]))
        self.fake.server_sent[received.read_text()] = Proof("crash-accepted", "thread", now())
        self.assertEqual(worker.collect(self.store, "google2", self.fake), [after["slot"]])

    def test_separate_processes_cannot_both_reserve(self):
        self.stage()
        revision = worker.sync(self.store, self.store.profile("google1"), self.fake)
        code = """
import sys
from sequencer.store import Store
with Store(sys.argv[1]) as store:
    print(bool(store.reserve('google1', int(sys.argv[2]))))
"""
        args = [sys.executable, "-c", code, str(self.path), str(revision)]
        workers = [subprocess.Popen(args, stdout=subprocess.PIPE, text=True) for _ in range(8)]
        results = [process.communicate(timeout=10)[0].strip() for process in workers]
        self.assertTrue(all(process.returncode == 0 for process in workers))
        self.assertEqual(results.count("True"), 1)

    def test_scan_failures_and_committed_reply_fail_closed(self):
        self.stage()
        self.fake.fail_scan = True
        with self.assertRaises(OSError):
            self.run_mailbox()
        self.assertEqual(self.store.profile("google1")["health"], "scan_failed")
        self.fake.fail_scan = False
        self.run_mailbox()
        self.stage(step=2)
        self.fake.events = [Inbound("r2", RECIPIENT, (), "reply", now())]
        self.assertIsNone(self.run_mailbox()["attempt"])
        self.assertEqual(len(self.fake.submissions), 1)
        with patch("sequencer.store.now", return_value=now() + 301):
            with self.assertRaises(Refused):
                self.store.reserve("google1", self.store.profile("google1")["scan_revision"])

    def test_scoped_handoff_has_stable_identifiers_and_verified_facts_only(self):
        self.stage()
        self.run_mailbox()
        bindings = [dict(project="fixture", workspace_id="fixture-workspace", project_id="fixture-project",
                         prospect_id="one", campaign_id="campaign", watch_id="watch", contact_id="contact",
                         contact_revision=str(uuid.uuid4()), association_revision=0,
                         recipient_sha256=hashlib.sha256(RECIPIENT.encode()).hexdigest())]
        self.assertEqual(handoff.export(self.store, "fixture", bindings)["events"], [])
        self.run_mailbox()
        first = handoff.export(self.store, "fixture", bindings)
        self.assertEqual(first, handoff.export(self.store, "fixture", bindings))
        self.assertEqual(first["events"][0]["request"]["outcome"], "contacted")
        self.assertNotIn(RECIPIENT, json.dumps(first))
        self.assertNotIn(BODY, json.dumps(first))
        bindings[0]["recipient_sha256"] = "0" * 64
        with self.assertRaises(Refused):
            handoff.export(self.store, "fixture", bindings)

    def test_database_and_credentials_require_owner_only_files(self):
        os.chmod(self.path, 0o644)
        with self.assertRaises(Refused):
            Store(self.path)
        os.chmod(self.path, 0o600)
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.mailbox("duplicate", "dup@fixture.invalid", "gmail", {"audience": "workspace"}, "g1", 1)

    def test_extracted_cli_uses_no_repository_or_credentials_for_preview(self):
        clean = self.root / "clean"
        shutil.copytree(Path(__file__).resolve().parents[2] / "sequencer", clean / "sequencer",
                        ignore=shutil.ignore_patterns("__pycache__"))
        _, packet = self.stage()
        result = subprocess.run(
            [sys.executable, "-m", "sequencer", "--db", str(self.path), "run", "google1"],
            cwd=clean, env=os.environ | {"PYTHONPATH": ""}, check=True, capture_output=True, text=True,
        )
        self.assertEqual(json.loads(result.stdout)["candidate"], packet["slot"])
        self.assertFalse(self.store.attempt_exists(packet["slot"]))

    def test_grok_rehearsal_is_project_scoped_and_can_be_read_only(self):
        path = self.root / "grok.sqlite"

        def cli(*args):
            result = subprocess.run(
                [sys.executable, "-m", "sequencer", "--db", str(path), *args],
                capture_output=True, text=True, check=True,
            )
            return json.loads(result.stdout)

        expected = cli("rehearse")
        self.assertEqual(cli("grok-preview", "grok-rehearsal"), expected)
        self.assertEqual(expected["mode"], "offline")
        self.assertEqual(expected["attempt_count"], 0)
        self.assertTrue(all(mailbox["due_draft"] for mailbox in expected["mailboxes"]))
        self.assertEqual({mailbox["provider"] for mailbox in expected["mailboxes"]}, {"gmail", "zoho"})
        self.assertNotIn("@fixture.invalid", json.dumps(expected))
        self.assertNotIn("credential", json.dumps(expected))
        with Store(path) as store:
            store.project("other")
            store.campaign("other", "example", "active")
            store.enroll("other", "example", "other", "other@fixture.invalid", "example-gmail")
            self.assertEqual(store.db.execute("SELECT count(*) FROM attempts").fetchone()[0], 0)
        other = cli("grok-preview", "other")
        self.assertEqual(len(other["mailboxes"]), 1)
        self.assertFalse(other["mailboxes"][0]["due_draft"])

    def test_frozen_legacy_import_reruns_preserves_evidence_and_rolls_back(self):
        root = self.root / "snapshot"
        root.mkdir(mode=0o700)
        data = {name: b"{}\n" if name.endswith(".json") else b"" for name in legacy.CORE}
        data["project/data/prospects.jsonl"] = b'{"id":"p","status":"new"}\n\n{"id":"p","status":"held"}\n'
        data["project/data/approvals.jsonl"] = b'{"contactId":"p","decision":"hold"}\n'
        data["project/data/sent-log.jsonl"] = (
            b'{"_attemptKey":"unknown","_guard_record":true,"_guard_status":"uncertain_attempt"}\n'
            b'{"_attemptKey":"sent","_guard_record":true}\n{"_attemptKey":"sent","messageId":"provider"}\n'
        )
        data["runtime/attempts/a.json"] = b'{"state":"in_flight"}\n'
        data["runtime/attempts/b.json"] = b'{"state":"unknown"}\n'
        data["runtime/outbox/a.json"] = b'{"state":"deferred"}\n'
        data["runtime/outcome-sync/a.json"] = b'{"state":"collected","eventId":"existing"}\n'
        data["runtime/locks/a.json"] = b'{"state":"held"}\n'
        data["project/data/suppression.json"] = b'{"emails":["hidden@fixture.invalid"],"domains":[]}\n'
        data["project/drafts/approved.txt"] = b"Exact draft bytes.\r\n"
        for name, content in data.items():
            path = root / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(content)
            path.chmod(0o600)
        manifest = root / "snapshot.json"
        contents = {"schema": "outreach-frozen/v1", "project": "legacy",
                    "files": {name: legacy.sha(content) for name, content in data.items()},
                    "runtime": {kind: sorted(name for name in data if name.startswith(f"runtime/{kind}/"))
                                for kind in legacy.RUNTIME}}
        manifest.write_text(json.dumps(contents))
        manifest.chmod(0o600)
        backup = self.root / "before.sqlite"
        first = legacy.import_snapshot(self.store, root, backup)
        repeat = legacy.import_snapshot(self.store, root, backup)
        self.assertEqual(first["rows"], repeat["rows"])
        self.assertEqual(first["by_file"]["project/data/sent-log.jsonl"], 3)
        self.assertTrue(repeat["repeated"])
        evidence = [row[0] for row in self.store.db.execute(
            "SELECT disposition FROM legacy_send_evidence WHERE project='legacy' ORDER BY ordinal"
        )]
        self.assertEqual(evidence, ["unknown", "guard", "legacy_record"])
        self.assertEqual(self.store.db.execute("SELECT kind FROM legacy_suppressions").fetchone()[0], "email")
        latest = self.store.db.execute("SELECT payload FROM legacy_latest WHERE stable_id='p'").fetchone()
        self.assertEqual(json.loads(latest["payload"])["status"], "held")
        with self.assertRaises(Refused):
            self.store.campaign("legacy", "campaign", "active")
        with Store(backup) as original:
            self.assertIsNone(original.db.execute("SELECT id FROM projects WHERE id='legacy'").fetchone())
            self.assertEqual(original.profile("google1")["daily_cap"], 3)
        contents["project"] = "other"
        manifest.write_text(json.dumps(contents))
        other_backup = self.root / "other-before.sqlite"
        with patch("sequencer.legacy.verify", side_effect=Refused("injected parity failure")):
            with self.assertRaises(Refused):
                legacy.import_snapshot(self.store, root, other_backup)
        self.assertIsNone(self.store.db.execute("SELECT id FROM projects WHERE id='other'").fetchone())
        file = root / "project/config.json"
        file.write_text('{"modified":true}')
        with self.assertRaises(Refused):
            legacy.import_snapshot(self.store, root, other_backup)


if __name__ == "__main__":
    unittest.main()
