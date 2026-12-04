"""Bridge for a trusted customer agent using its own mailbox tools."""
import re

from .providers import Inbound, Proof
from .store import address, now, require

INTERNET_ID = re.compile(r"<[^<>\s]{1,250}>")


def ref(value):
    require(isinstance(value, str) and 0 < len(value) <= 255
            and not any(c.isspace() or ord(c) < 32 for c in value), "invalid provider message or thread ID")
    return value


def stamp(value, lower, upper):
    require(type(value) is int and lower <= value <= upper, "provider evidence time is invalid")


def native_profile(store, mailbox, *, connected=True):
    profile = store.profile(mailbox)
    require(profile["mode"] == "native", "mailbox is not a native binding")
    require(not connected or profile["state"] == "configured", "native mailbox is disconnected or revoked")
    return profile


def due(store, project, mailbox, after_enrollment=""):
    store.check_project(project)
    store.check_binding(project, mailbox)
    profile = native_profile(store, mailbox, connected=False)
    pending = [dict(row) for row in store.db.execute(
        """SELECT a.slot, a.begun, a.state, p.recipient, v.subject, e.stopped,
                  nd.provider_draft_id
           FROM attempts a JOIN queue q ON q.id=a.slot
           JOIN enrollments e ON e.id=q.enrollment
           JOIN prospects p ON (p.project,p.id)=(e.project,e.prospect)
           JOIN copy_versions v ON (v.slot,v.digest)=(q.id,q.version)
           LEFT JOIN native_drafts nd ON nd.slot=a.slot
           WHERE a.mailbox=? AND e.project=? AND a.state IN ('begun','unknown')
           ORDER BY a.begun, a.slot LIMIT 20""", (mailbox, project),
    )]
    at = now()
    capped = store.daily_cap_reached(mailbox, profile["daily_cap"], at)
    row = None if capped else store.eligible(mailbox, at, project=project)
    next_draft = None
    if row:
        next_draft = {field: row[field] for field in (
            "step", "recipient", "subject", "thread_id", "parent_provider_id",
        )} | {"slot": row["id"]}
    threads = [dict(row) for row in store.db.execute(
        """SELECT e.id AS enrollment, q.id AS slot, p.recipient, n.thread_id,
                  n.provider_id, n.observed_at AS sent_at
           FROM native_evidence n JOIN queue q ON q.id=n.slot
           JOIN enrollments e ON e.id=q.enrollment
           JOIN prospects p ON (p.project,p.id)=(e.project,e.prospect)
           WHERE n.mailbox=? AND e.project=? AND e.id>? AND e.stopped IS NULL AND q.id=(
             SELECT latest.id FROM queue latest JOIN native_evidence proof ON proof.slot=latest.id
             WHERE latest.enrollment=e.id ORDER BY latest.step DESC LIMIT 1
           ) ORDER BY e.id LIMIT 21""", (mailbox, project, after_enrollment),
    )]
    return {"due": next_draft, "daily_cap_reached": capped, "pending": pending, "needs_reconciliation": store.mailbox_needs_reconciliation(mailbox),
            "threads": threads[:20],
            "next_after": threads[19]["enrollment"] if len(threads) > 20 else None}


def claim(store, project, mailbox, slot, thread_check=None):
    """Hand off one exact draft. Repeating a lost call never returns a new draft."""
    ref(slot)
    with store.write():
        at = now()
        store.check_binding(project, mailbox)
        profile = native_profile(store, mailbox)
        row = store.eligible(mailbox, at, project=project, slot=slot)
        require(row is not None, "draft is not due or is already reserved; inspect the original")
        if row["step"] > 1:
            require(type(thread_check) is dict and set(thread_check) == {
                "thread_id", "parent_provider_id", "checked_at", "reply_found",
            } and thread_check["thread_id"] == row["thread_id"] and row["thread_id"]
                    and thread_check["parent_provider_id"] == row["parent_provider_id"]
                    and thread_check["reply_found"] is False,
                    "follow-up needs fresh readback of the exact thread with no reply")
            stamp(thread_check["checked_at"], at - 120, at)
        reserved = store.reserve_slot(profile, row, at)
        require(reserved is not None, "mailbox cap reached")
        return {field: reserved[field] for field in (
            "enrollment", "step", "sender", "recipient", "subject", "body", "thread_id", "parent",
        )} | {"slot": slot, "state": "draft_handoff"}


def draft(store, project, mailbox, slot, provider_draft_id):
    pid = ref(provider_draft_id)
    with store.write():
        native_profile(store, mailbox, connected=False)
        row = store.db.execute(
            """SELECT a.state FROM attempts a JOIN queue q ON q.id=a.slot
               JOIN enrollments e ON e.id=q.enrollment
               WHERE a.slot=? AND a.mailbox=? AND e.project=?""", (slot, mailbox, project),
        ).fetchone()
        require(row is not None, "no reserved draft in this project and mailbox")
        values = (slot, mailbox, pid)
        store.db.execute("INSERT OR IGNORE INTO native_drafts VALUES (?,?,?)", values)
        saved = store.db.execute("SELECT * FROM native_drafts WHERE slot=?", (slot,)).fetchone()
        require(saved is not None and tuple(saved) == values, "provider draft ID conflicts with an original")
        return {"slot": slot, "state": "observed" if row["state"] == "observed" else "draft_recorded"}


def sent(store, project, mailbox, slot, evidence):
    """Record exact Sent data attested by the customer's already-connected agent."""
    with store.write():
        native_profile(store, mailbox, connected=False)
        row = store.db.execute(
            """SELECT a.begun, e.project, m.sender, p.recipient, v.subject, v.body,
                      parent.thread_id AS parent_thread, parent.internet_id AS parent_internet_id
               FROM attempts a JOIN queue q ON q.id=a.slot
               JOIN enrollments e ON e.id=q.enrollment JOIN mailboxes m ON m.id=e.mailbox
               JOIN prospects p ON (p.project,p.id)=(e.project,e.prospect)
               JOIN copy_versions v ON (v.slot,v.digest)=(q.id,q.version)
               LEFT JOIN queue prior ON prior.enrollment=q.enrollment AND prior.step=q.step-1
               LEFT JOIN native_evidence parent ON parent.slot=prior.id
               WHERE a.slot=? AND a.mailbox=? AND e.project=?""", (slot, mailbox, project),
        ).fetchone()
        require(row is not None, "no reserved draft in this project and mailbox")
        require(type(evidence) is dict and set(evidence) == {"provider_id", "internet_id", "thread_id",
                "sent_at", "sender", "recipient", "subject", "body", "sent_match_count",
                "in_reply_to", "cc", "bcc"}
                and type(evidence["sent_match_count"]) is int and evidence["sent_match_count"] == 1,
                "readback must identify one exact Sent message")
        provider_id, thread = ref(evidence["provider_id"]), ref(evidence["thread_id"])
        internet_id = ref(evidence["internet_id"])
        require(INTERNET_ID.fullmatch(internet_id), "invalid Internet Message-ID")
        stamp(evidence["sent_at"], row["begun"] - 2, now() + 60)
        require((address(evidence["sender"]), address(evidence["recipient"]), evidence["subject"])
                == (row["sender"], row["recipient"], row["subject"])
                and type(evidence["body"]) is str
                and evidence["body"].replace("\r\n", "\n").replace("\r", "\n") in {row["body"], row["body"] + "\n"}
                and evidence["cc"] == evidence["bcc"] == []
                and evidence["in_reply_to"] == row["parent_internet_id"]
                and (row["parent_thread"] is None or thread == row["parent_thread"]),
                "Sent message does not match the reserved draft and thread")
        values = (slot, mailbox, provider_id, internet_id, thread, evidence["sent_at"])
        store.db.execute("INSERT OR IGNORE INTO native_evidence VALUES (?,?,?,?,?,?)", values)
        saved = store.db.execute("SELECT * FROM native_evidence WHERE slot=?", (slot,)).fetchone()
        require(saved is not None and tuple(saved) == values, "provider evidence conflicts with a prior send")
        store.receipt(slot, Proof(provider_id, thread, evidence["sent_at"]), "observed")
        return {"slot": slot, "state": "observed", "evidence_source": "agent_attested"}


def reply(store, project, mailbox, slot, evidence):
    with store.write():
        native_profile(store, mailbox, connected=False)
        row = store.db.execute(
            """SELECT e.id, p.recipient, n.thread_id, n.observed_at, n.provider_id AS sent_id
               FROM native_evidence n JOIN queue q ON q.id=n.slot
               JOIN enrollments e ON e.id=q.enrollment
               JOIN prospects p ON (p.project,p.id)=(e.project,e.prospect)
               WHERE n.slot=? AND n.mailbox=? AND e.project=?""", (slot, mailbox, project),
        ).fetchone()
        require(row is not None, "reply requires an observed send in this project and mailbox")
        require(type(evidence) is dict and set(evidence) == {"provider_id", "thread_id", "received_at",
                "sender", "kind"} and evidence["kind"] in {"reply", "opt_out", "auto_reply"},
                "invalid reply evidence")
        provider_id = ref(evidence["provider_id"])
        require(provider_id != row["sent_id"] and evidence["thread_id"] == row["thread_id"], "reply is outside the bound thread")
        stamp(evidence["received_at"], row["observed_at"], now() + 60)
        sender = address(evidence["sender"])
        event = Inbound(provider_id, sender, (), evidence["kind"],
                        evidence["received_at"], row["thread_id"], provider_id)
        store.record_inbound(mailbox, event, now(), slot=slot)
        return {"slot": slot, "state": "stopped" if sender == row["recipient"] else "needs_review",
                "evidence_source": "agent_attested"}


def pause(store, project, enrollment):
    with store.write():
        context = store.message_context(enrollment)
        require(context["project"] == project, "enrollment does not belong to this project")
        store.stop(enrollment, "paused_by_agent")
    return {"enrollment": enrollment, "state": "paused"}
