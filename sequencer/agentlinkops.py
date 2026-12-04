"""AgentLinkOps packet and outcome bindings. All operations stay local."""
import hashlib
import json
import uuid
from datetime import datetime

from . import handoff, packets
from .handoff import FIELDS
from .store import address, encoded, identifier, require

SCHEMA = "agentlinkops-sequencer-handoff/v1"
PACKET_ORDER = ("schema", "id", "project", "campaign", "prospect", "recipient", "mailbox", "sender")
BINDING_ORDER = tuple(sorted(FIELDS))


def seal(packet, binding):
    data = [*[packet[k] for k in PACKET_ORDER],
            [[step["subject"], step["body"], step["delay_seconds"]] for step in packet["steps"]],
            [binding[k] for k in BINDING_ORDER]]
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def stage(store, project, envelope):
    require(type(envelope) is dict and set(envelope) == {"schema", "packet", "binding", "sha256"}
            and envelope["schema"] == SCHEMA, "invalid AgentLinkOps handoff")
    packet, binding = envelope["packet"], envelope["binding"]
    require(type(packet) is dict and set(packet) == packets.FIELDS and type(binding) is dict
            and set(binding) == FIELDS and packet["project"] == project == binding["project"]
            and packet["prospect"] == binding["prospect_id"] == binding["watch_id"]
            and packet["campaign"] == binding["campaign_id"], "handoff identity mismatch")
    for key in FIELDS - {"association_revision", "recipient_sha256"}:
        identifier(binding[key])
    for key in ("association_revision", "contact_revision"):
        revision = binding[key]
        require(type(revision) is str and str(uuid.UUID(revision)) == revision, "invalid contact or association revision")
    recipient = address(packet["recipient"])
    require(hashlib.sha256(recipient.encode()).hexdigest() == binding["recipient_sha256"],
            "handoff contact method changed")
    checksum = seal(packet, binding)
    require(checksum == envelope["sha256"], "handoff content changed")
    with store.write():
        result = packets.stage(store, project, packet)
        prior = store.db.execute(
            "SELECT envelope_hash FROM agentlinkops_handoffs WHERE (project,packet_id)=(?,?)",
            (project, result["id"]),
        ).fetchone()
        # A previously staged generic copy must never be reattributed retroactively.
        require(not result.get("replayed") or (prior and prior["envelope_hash"] == checksum),
                "existing packet has a different or missing AgentLinkOps binding")
        store.db.execute("INSERT OR IGNORE INTO agentlinkops_handoffs VALUES (?,?,?,?)",
                         (project, result["id"], checksum, encoded(binding)))
        return result | {"handoff_sha256": checksum, "destination": "portable-sequencer",
                         "state": "staged_for_local_review", "mail_effect": "none"}


def readback(store, project, packet_id):
    row = store.db.execute(
        """SELECT h.envelope_hash,p.digest,p.enrollment,e.stopped,c.state AS campaign_state
           FROM agentlinkops_handoffs h JOIN packets p ON (p.project,p.id)=(h.project,h.packet_id)
           JOIN enrollments e ON e.id=p.enrollment
           JOIN campaigns c ON (c.project,c.id)=(e.project,e.campaign)
           WHERE (h.project,h.packet_id)=(?,?)""",
        (project, packet_id),
    ).fetchone()
    require(row is not None, "handoff not recorded; retain the original identity")
    attempts = {r["state"]: r["count"] for r in store.db.execute(
        """SELECT a.state,count(*) AS count FROM attempts a JOIN queue q ON q.id=a.slot
           WHERE q.enrollment=? GROUP BY a.state""", (row["enrollment"],),
    )}
    unresolved = any(attempts.get(state) for state in ("begun", "unknown", "accepted"))
    stopped = bool(row["stopped"] or row["campaign_state"] == "paused")
    stop_state = ("pending_original" if unresolved else "stopped_locally") if stopped else "running"
    return {"id": packet_id, "project": project, "handoff_sha256": row["envelope_hash"],
            "digest": row["digest"], "enrollment": row["enrollment"],
            "state": "staged_for_local_review", "destination": "portable-sequencer",
            "campaign_state": row["campaign_state"], "stop_state": stop_state, "attempts": attempts}


def find_handoffs(store, project, workspace_id, project_id, watch_id, *, after=""):
    """Find only local handoffs belonging to the exact AgentLinkOps prospect."""
    store.check_project(project)
    for value in (workspace_id, project_id, watch_id):
        identifier(value)
    if after:
        identifier(after)
    rows = store.db.execute(
        """SELECT packet_id FROM agentlinkops_handoffs
           WHERE project=? AND packet_id>?
             AND json_extract(binding,'$.workspace_id')=?
             AND json_extract(binding,'$.project_id')=?
             AND json_extract(binding,'$.watch_id')=?
           ORDER BY packet_id LIMIT 101""",
        (project, after, workspace_id, project_id, watch_id),
    ).fetchall()
    return {"handoffs": [readback(store, project, row["packet_id"]) for row in rows[:100]],
            "next_after": rows[99]["packet_id"] if len(rows) > 100 else None}


def stop_handoff(store, project, packet_id, handoff_sha256):
    """Stop local admission without declaring an unresolved original cancelled."""
    with store.write():
        state = readback(store, project, packet_id)
        require(state["handoff_sha256"] == handoff_sha256, "stop must target the exact original handoff")
        store.stop(state["enrollment"], "stopped_from_agentlinkops")
        return readback(store, project, packet_id)


def selected_bindings(store, project, packet_ids):
    require(type(packet_ids) is list and 1 <= len(packet_ids) <= 100
            and len(set(packet_ids)) == len(packet_ids), "select one to 100 distinct packet IDs")
    result = []
    for packet_id in packet_ids:
        row = store.db.execute(
            "SELECT binding FROM agentlinkops_handoffs WHERE (project,packet_id)=(?,?)",
            (project, identifier(packet_id)),
        ).fetchone()
        require(row is not None, "unknown AgentLinkOps packet")
        result.append(json.loads(row["binding"]))
    return result


def collect_outcome(store, project, packet_id, request_key, response):
    """Retain a supplied acknowledgment for one exact exported request."""
    bindings = selected_bindings(store, project, [packet_id])
    exported = handoff.export(store, project, bindings, include_agent_attested=True)
    request = next((row["request"] for row in exported["events"]
                    if row["request"]["idempotencyKey"] == request_key), None)
    require(request is not None, "no matching original outcome export")
    require(type(response) is dict and type(response.get("event")) is dict, "missing AgentLinkOps event receipt")
    event = response["event"]
    identity = [bindings[0]["workspace_id"], request["projectId"], request["source"]]
    expected = "outcome_" + hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()
    require(set(event) == {"id", "projectId", "watchId", "contactId", "source", "outcome", "occurredAt",
                           "receivedAt", "method", "validity", "restrictionScope", "disposition"}
            and event["id"] == expected
            and event["disposition"] in {"accepted", "contact_changed", "older", "closed", "verified_win"}
            and all(event[key] == request.get(key) for key in (
                "projectId", "watchId", "contactId", "source", "outcome", "method", "restrictionScope",
            )) and datetime.fromisoformat(event["occurredAt"].replace("Z", "+00:00"))
            == datetime.fromisoformat(request["occurredAt"].replace("Z", "+00:00")),
            "outcome receipt does not match the original exported request")
    canonical = encoded(event)
    with store.write():
        store.db.execute("INSERT OR IGNORE INTO agentlinkops_outcome_receipts VALUES (?,?,?,?)",
                         (project, packet_id, request_key, canonical))
        row = store.db.execute("SELECT packet_id,event FROM agentlinkops_outcome_receipts WHERE (project,request_key)=(?,?)",
                               (project, request_key)).fetchone()
        require(row is not None and tuple(row) == (packet_id, canonical), "outcome acknowledgment conflicts with the original")
    return {"id": event["id"], "request_key": request_key, "disposition": event["disposition"]}
