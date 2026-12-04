"""Offline setup and redacted, project-scoped preview for a bot."""
from .store import Store, identifier, now, require


PROJECT = "grok-rehearsal"


def seed(path, project=PROJECT):
    Store.create(path)
    with Store(path) as store:
        store.project(project)
        store.campaign(project, "example", "active")
        store.mailbox("example-gmail", "gmail@fixture.invalid", "gmail",
                      {"audience": "workspace"}, "unused-gmail", 1)
        store.mailbox("example-zoho", "zoho@fixture.invalid", "zoho", {
            "region": "us", "smtp_host": "smtp.zoho.com", "imap_host": "imap.zoho.com",
            "folders": ["INBOX"], "sent_folder": "Sent",
        }, "unused-zoho", 1)
        for mailbox in ("example-gmail", "example-zoho"):
            contact = store.enroll(project, "example", mailbox, f"{mailbox}-to@fixture.invalid", mailbox)
            draft = store.stage(contact, 1, now(), "Offline fixture", "Synthetic rehearsal message.")
            store.decide(draft["slot"], draft["digest"], "approve", "fixture")
        return preview(store, project)


def preview(store, project):
    project = identifier(project)
    # One read snapshot for project ownership, configured mailboxes and copy decisions.
    store.db.execute("BEGIN")
    try:
        row = store.db.execute("SELECT imported FROM projects WHERE id = ?", (project,)).fetchone()
        require(row is not None, "unknown project")
        records = store.db.execute(
            """SELECT m.id, m.provider, m.state, m.mode, m.daily_cap FROM mailboxes m
               JOIN project_mailboxes b ON b.mailbox = m.id WHERE b.project = ? ORDER BY m.id""", (project,),
        ).fetchall()
        at = now()
        mailboxes = []
        for m in records:
            capped = store.daily_cap_reached(m["id"], m["daily_cap"], at)
            mailboxes.append({
                "mailbox": m["id"], "provider": m["provider"], "state": m["state"], "connection": m["mode"],
                "needs_reconciliation": store.mailbox_needs_reconciliation(m["id"]),
                "daily_cap_reached": capped,
                "due_draft": not capped and bool(store.eligible(m["id"], at, project=project)),
            })
        attempt_count = store.db.execute(
            """SELECT count(*) FROM attempts a JOIN queue q ON q.id = a.slot
               JOIN enrollments e ON e.id = q.enrollment WHERE e.project = ?""", (project,),
        ).fetchone()[0]
        return {"schema": "grok-sequencer-preview/v1", "mode": "offline", "project": project,
                "migration_hold": bool(row["imported"]), "attempt_count": attempt_count,
                "mailboxes": mailboxes}
    finally:
        store.db.rollback()
