"""Customer-side file and tool handoff. Staging never authorizes a send."""
import json

from .store import address, digest, encoded, identifier, require

SCHEMA = "sequencer-handoff/v1"
FIELDS = {"schema", "id", "project", "campaign", "prospect", "recipient", "mailbox", "sender", "steps"}
MAX_STEPS = 10
MAX_DELAY = 90 * 86400
INPUT_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": sorted(FIELDS),
    "properties": {key: {"type": "string"} for key in sorted(FIELDS)} | {
        "schema": {"type": "string", "const": SCHEMA},
        "steps": {
            "type": "array", "minItems": 1, "maxItems": MAX_STEPS,
            "items": {
                "type": "object", "additionalProperties": False,
                "required": ["subject", "body", "delay_seconds"],
                "properties": {"subject": {"type": "string"}, "body": {"type": "string"},
                               "delay_seconds": {"type": "integer", "minimum": 0, "maximum": MAX_DELAY}},
            },
        },
    },
}


def stage(store, project, packet):
    require(type(packet) is dict and set(packet) == FIELDS and packet["schema"] == SCHEMA
            and packet["project"] == project, "invalid packet or project")
    packet_id = identifier(packet["id"])
    campaign = identifier(packet["campaign"])
    mailbox = identifier(packet["mailbox"])
    prospect = identifier(packet["prospect"])
    recipient = address(packet["recipient"])
    steps = packet["steps"]
    require(type(steps) is list and 1 <= len(steps) <= MAX_STEPS, "expected one to ten steps")
    checksum = digest(packet)
    with store.write():
        store.check_project(project)
        store.check_binding(project, mailbox)
        prior = store.db.execute("SELECT digest, enrollment FROM packets WHERE (project,id) = (?,?)",
                                 (project, packet_id)).fetchone()
        if prior:
            require(prior["digest"] == checksum, "packet ID already identifies different copy")
            return {"id": packet_id, "digest": checksum, "enrollment": prior["enrollment"], "replayed": True}
        profile = store.profile(mailbox)
        require(profile["sender"] == address(packet["sender"]), "packet From does not match mailbox")
        store.db.execute("INSERT OR IGNORE INTO campaigns(project,id) VALUES (?,?)", (project, campaign))
        enrollment = store.enroll(project, campaign, prospect, recipient, mailbox)
        require(store.db.execute("SELECT 1 FROM queue WHERE enrollment = ?", (enrollment,)).fetchone() is None,
                "enrollment already has staged copy")
        store.db.execute("INSERT INTO packets VALUES (?,?,?,?,?)", (project, packet_id, checksum, enrollment,
                                                                    encoded(packet)))
        slots = []
        for index, step in enumerate(steps, 1):
            require(type(step) is dict and set(step) == {"subject", "body", "delay_seconds"},
                    "invalid packet step")
            delay = step["delay_seconds"]
            require(type(delay) is int and 0 <= delay <= MAX_DELAY and (index > 1 or delay == 0),
                    "invalid packet step delay")
            require(step["subject"] == steps[0]["subject"], "follow-ups must use the initial subject")
            slots.append(store.stage(enrollment, index, 0, step["subject"], step["body"], wait_seconds=delay))
        return {"id": packet_id, "digest": checksum, "enrollment": enrollment, "slots": slots,
                "state": "needs_review"}


def read(store, project, packet_id):
    row = store.db.execute("SELECT * FROM packets WHERE (project,id) = (?,?)", (project, packet_id)).fetchone()
    require(row is not None, "unknown packet")
    return dict(row) | {"payload": json.loads(row["payload"])}


def approve(store, project, packet_id, checksum, reviewer):
    with store.write():
        row = read(store, project, packet_id)
        require(row["digest"] == checksum, "review must match the exact packet digest")
        steps = row["payload"]["steps"]
        drafts = store.db.execute(
            """SELECT q.id, q.step, q.version, q.due, q.wait_seconds, v.subject, v.body
               FROM queue q JOIN copy_versions v ON (v.slot,v.digest) = (q.id,q.version)
               WHERE q.enrollment = ? ORDER BY q.step""", (row["enrollment"],),
        ).fetchall()
        require(len(drafts) == len(steps), "packet drafts have changed")
        reserved = 0
        for draft, step in zip(drafts, steps, strict=True):
            body = step["body"].replace("\r\n", "\n").replace("\r", "\n")
            require((draft["subject"], draft["body"], draft["due"], draft["wait_seconds"])
                    == (step["subject"], body, 0, step["delay_seconds"]), "packet drafts have changed")
            if store.attempt_exists(draft["id"]):
                reserved += 1
                continue
            current = store.stage(row["enrollment"], draft["step"], 0, step["subject"], body,
                                  wait_seconds=step["delay_seconds"])
            store.decide(draft["id"], current["digest"], "approve", reviewer)
        return {"id": packet_id, "state": "approved", "steps": len(steps), "already_reserved": reserved}
