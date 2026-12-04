import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from sequencer import agentlinkops, handoff, native, packets, setup
from sequencer.store import Refused, Store, now


class AgentLinkOpsHandoff(unittest.TestCase):
    def test_stage_readback_and_outcome_selection_are_exact_and_effect_free(self):
        with tempfile.TemporaryDirectory() as root:
            db = Path(root) / "workspace.sqlite"
            recipient = "editor@fixture.invalid"
            setup.configure(db, "offline", setup.native_profile("mail", "sender@fixture.invalid", "gmail", 1))
            packet = {"schema": "sequencer-handoff/v1", "id": "alo_fixture", "project": "offline",
                      "campaign": "editorial", "prospect": "watch_fixture", "recipient": recipient,
                      "mailbox": "mail", "sender": "sender@fixture.invalid", "steps": [
                          {"subject": "Fixture résumé", "body": "First line\nSecond 🌱", "delay_seconds": 0},
                      ]}
            binding = {"project": "offline", "project_id": "project_fixture", "workspace_id": "workspace_fixture",
                       "prospect_id": "watch_fixture", "watch_id": "watch_fixture", "campaign_id": "editorial",
                       "contact_id": "contact_fixture", "contact_revision": "10000000-0000-4000-8000-000000000000",
                       "association_revision": "20000000-0000-4000-8000-000000000000",
                       "recipient_sha256": hashlib.sha256(recipient.encode()).hexdigest()}
            checksum = agentlinkops.seal(packet, binding)
            envelope = {"schema": agentlinkops.SCHEMA, "packet": packet, "binding": binding, "sha256": checksum}
            with Store(db) as store:
                with self.assertRaises(Refused):
                    agentlinkops.stage(store, "offline", envelope | {"sha256": "0" * 64})
                result = agentlinkops.stage(store, "offline", envelope)
                self.assertEqual(result["mail_effect"], "none")
                self.assertTrue(agentlinkops.stage(store, "offline", envelope)["replayed"])
                receipt = agentlinkops.readback(store, "offline", packet["id"])
                self.assertEqual(receipt["handoff_sha256"], checksum)
                self.assertEqual(receipt["stop_state"], "stopped_locally")
                self.assertEqual(receipt["attempts"], {})
                scope = (binding["workspace_id"], binding["project_id"], binding["watch_id"])
                self.assertEqual(agentlinkops.find_handoffs(store, "offline", *scope)["handoffs"], [receipt])
                self.assertEqual(agentlinkops.find_handoffs(store, "offline", "wrong", *scope[1:])["handoffs"], [])
                self.assertEqual(agentlinkops.find_handoffs(
                    store, "offline", *scope, after=packet["id"],
                )["handoffs"], [])
                self.assertEqual(agentlinkops.selected_bindings(store, "offline", [packet["id"]]), [binding])
                fetched = agentlinkops.selected_bindings(store, "offline", [packet["id"]])
                self.assertEqual(handoff.export(store, "offline", fetched)["events"], [])
                packets.approve(store, "offline", packet["id"], result["digest"], "fixture reviewer")
                store.campaign("offline", "editorial", "active")
                slot = result["slots"][0]["slot"]
                native.claim(store, "offline", "mail", slot)
                with self.assertRaises(Refused):
                    agentlinkops.stop_handoff(store, "offline", packet["id"], "0" * 64)
                stopped = agentlinkops.stop_handoff(store, "offline", packet["id"], checksum)
                self.assertEqual(stopped["stop_state"], "pending_original")
                self.assertEqual(stopped["attempts"], {"begun": 1})
                store.disconnect("mail", "revoked")
                self.assertEqual(native.due(store, "offline", "mail")["pending"][0]["slot"], slot)
                native.sent(store, "offline", "mail", slot, {
                    "provider_id": "sent-fixture", "internet_id": "<fixture@fixture.invalid>",
                    "thread_id": "thread", "sent_at": now(), "sender": packet["sender"],
                    "recipient": recipient, "subject": packet["steps"][0]["subject"],
                    "body": packet["steps"][0]["body"], "sent_match_count": 1,
                    "in_reply_to": None, "cc": [], "bcc": [],
                })
                stopped = agentlinkops.stop_handoff(store, "offline", packet["id"], checksum)
                self.assertEqual(stopped["stop_state"], "stopped_locally")
                self.assertEqual(stopped["attempts"], {"observed": 1})
                request = handoff.export(store, "offline", fetched, include_agent_attested=True)["events"][0]["request"]
                source = [binding["workspace_id"], request["projectId"], request["source"]]
                event = {k: request[k] for k in ("projectId","watchId","contactId","source","outcome","method")}
                event.update(id="outcome_" + hashlib.sha256(json.dumps(source,separators=(",",":")).encode()).hexdigest(),
                             occurredAt=request["occurredAt"].replace("Z",".000Z"), receivedAt=request["occurredAt"],
                             validity=None, restrictionScope=None, disposition="accepted")
                key = request["idempotencyKey"]
                with self.assertRaises(Refused):
                    agentlinkops.collect_outcome(store, "offline", packet["id"], key, {"event": event | {"watchId": "wrong"}})
                first = agentlinkops.collect_outcome(store, "offline", packet["id"], key, {"event": event})
                self.assertEqual(agentlinkops.collect_outcome(store, "offline", packet["id"], key,
                                                              {"event": event, "replayed": True}), first)

                with self.assertRaises(Refused):
                    agentlinkops.readback(store, "another-site", packet["id"])
                other = packet | {"id": "manual", "prospect": "manual", "recipient": "other@fixture.invalid"}
                packets.stage(store, "offline", other)
                another = binding | {"watch_id": "manual", "prospect_id": "manual",
                                     "recipient_sha256": hashlib.sha256(other["recipient"].encode()).hexdigest()}
                with self.assertRaises(Refused):
                    agentlinkops.stage(store, "offline", {"schema": agentlinkops.SCHEMA, "packet": other,
                        "binding": another, "sha256": agentlinkops.seal(other, another)})
