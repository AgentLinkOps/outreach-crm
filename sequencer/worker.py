"""One due message per explicit run. A reservation is never recycled."""
import json

from .store import now, require


def sync(store, profile, provider):
    started = now()
    previous = json.loads(profile["cursor"]) if profile["cursor"] is not None else None
    try:
        cursor, events = provider.scan(previous)
        require(cursor is not None, "mailbox scan returned no cursor")
        return store.record_scan(profile, cursor, events, started)
    except Exception:
        store.mailbox_failed(profile, "scan_failed")
        raise


def collect(store, mailbox, provider, *, project=None):
    results = []
    for row in store.pending_readback(mailbox, project=project):
        proof = provider.sent(row)
        if proof:
            store.receipt(row["slot"], proof, "observed")
            results.append(row["slot"])
    return results


def run(store, mailbox, connect=None, *, execute=False, project=None):
    profile = store.profile(mailbox)
    if not execute:
        at = now()
        capped = store.daily_cap_reached(mailbox, profile["daily_cap"], at)
        row = None if capped else store.eligible(mailbox, at, project=project)
        return {"mode": "dry-run", "daily_cap_reached": capped, "candidate": row["id"] if row else None,
                "health": profile["health"], "state": profile["state"]}
    require(profile["mode"] == "direct", "native mailbox is managed by its agent")
    require(profile["state"] == "configured", "mailbox is disconnected or revoked")
    try:
        provider = connect(profile)
        # Sent readback can resolve a lost response and establish the thread anchor.
        observed = collect(store, mailbox, provider, project=project)
    except Exception:
        store.mailbox_failed(profile, "connection_or_readback_failed")
        raise
    revision = sync(store, profile, provider)
    row = store.reserve(mailbox, revision, project=project)
    if row is None:
        return {"mode": "execute", "observed": observed, "attempt": None}
    try:
        proof = provider.submit(row)
        store.receipt(row["id"], proof, "accepted")
    except Exception:
        store.db.execute("UPDATE attempts SET state = 'unknown' WHERE slot = ? AND state = 'begun'",
                         (row["id"],))
        return {"mode": "execute", "observed": observed, "attempt": row["id"], "state": "unknown"}
    return {"mode": "execute", "observed": observed, "attempt": row["id"], "state": "accepted"}


def tick(store, project, connect, *, execute=False):
    """One bounded pass for one project, keeping independent mailboxes isolated."""
    store.check_project(project)
    profiles = store.db.execute(
        """SELECT DISTINCT m.id, m.state FROM mailboxes m JOIN enrollments e ON e.mailbox = m.id
           WHERE e.project = ? AND m.mode = 'direct' ORDER BY m.id""", (project,),
    ).fetchall()
    results = []
    for profile in profiles:
        if profile["state"] != "configured":
            result = {"state": profile["state"]}
        else:
            try:
                result = run(store, profile["id"], connect, execute=execute, project=project)
            except Exception:
                result = {"state": "hold", "reason": "mailbox connection, readback or reservation failed"}
        results.append({"mailbox": profile["id"]} | result)
    return {"project": project, "mode": "execute" if execute else "dry-run", "mailboxes": results,
            "state": "hold" if any(r.get("state") in {"hold", "unknown"} for r in results) else "complete"}
