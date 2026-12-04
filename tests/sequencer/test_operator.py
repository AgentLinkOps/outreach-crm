import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from sequencer import agent_tools, doctor, native, packets, setup, worklist
from sequencer.store import Refused, Store


class OperatorJourney(unittest.TestCase):
    def test_doctor_refuses_an_unrelated_database_with_a_matching_version(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "other.sqlite"
            path.touch(mode=0o600)
            db = sqlite3.connect(path)
            db.executescript("CREATE TABLE workspace (id TEXT); PRAGMA user_version=4;")
            db.close()
            self.assertEqual(doctor.inspect(path)["workspace"], "unrecognized")

    def test_first_review_resume_approval_and_reservation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "workspace.sqlite"
            self.assertEqual(doctor.inspect(path)["workspace"], "missing")
            self.assertFalse(path.exists())
            data = json.loads((Path(__file__).resolve().parents[2] / "examples/first-sequence.json").read_text())
            for project in ("sample", "neighbor"):
                setup.configure(path, project, setup.native_profile("mail", data["sender"], None, 2))
            with Store(path) as store:
                original = packets.stage(store, "sample", data)
                self.assertTrue(packets.stage(store, "sample", data)["replayed"])
                self.assertEqual(worklist.list_sequences(store, "neighbor")["sequences"], [])
                with self.assertRaises(Refused):
                    agent_tools.call(store, "neighbor", "review_sequence", {"packet_id": data["id"]})
                def inventory():
                    return agent_tools.call(store, "sample", "list_sequences", {"campaign": data["campaign"]})["sequences"][0]
                self.assertEqual(inventory()["steps_needing_review"], 2)
                self.assertEqual(inventory()["campaign_state"], "paused")
                self.assertNotIn(data["recipient"], json.dumps(inventory()))
                review = agent_tools.call(store, "sample", "review_sequence", {"packet_id": data["id"]})
                self.assertEqual(review["digest"], original["digest"])
                packets.approve(store, "sample", data["id"], review["digest"], "operator")
                self.assertEqual(inventory()["steps_needing_review"], 0)
                store.campaign("sample", data["campaign"], "active")
                store.cap("mail", 0)
                capped = native.due(store, "sample", "mail")
                self.assertTrue(capped["daily_cap_reached"])
                self.assertIsNone(capped["due"])
                self.assertFalse(agent_tools.call(store, "sample", "sequence_status", {})["mailboxes"][0]["due_draft"])
                store.cap("mail", 2)
                native.claim(store, "sample", "mail", original["slots"][0]["slot"])
                self.assertEqual(inventory()["unresolved_attempts"], 1)
                self.assertEqual(inventory()["observed_sends"], 0)
                for i in range(51):
                    store.enroll("sample", data["campaign"], f"p{i}", f"p{i}@example.invalid", "mail")
                first = worklist.list_sequences(store, "sample")
                second = worklist.list_sequences(store, "sample", first["next_after"])
                self.assertEqual(len({r["id"] for r in first["sequences"] + second["sequences"]}), 52)
                self.assertIsNone(second["next_after"])
            self.assertEqual(doctor.inspect(path)["workspace"], "configured")
