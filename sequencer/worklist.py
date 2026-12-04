"""Project-scoped sequence inventory. Listing work has no mailbox effects."""
from .store import identifier


def list_sequences(store, project, after="", campaign=""):
    store.check_project(project)
    if after:
        identifier(after)
    if campaign:
        identifier(campaign)
    rows = store.db.execute(
        """WITH page AS (
             SELECT e.id, e.campaign, e.mailbox, (e.stopped IS NOT NULL) AS stopped, c.state AS campaign_state,
                    k.id AS packet_id
             FROM enrollments e JOIN campaigns c ON (c.project,c.id)=(e.project,e.campaign)
             LEFT JOIN packets k ON k.enrollment=e.id
             WHERE e.project=? AND e.id>? AND (?='' OR e.campaign=?)
             ORDER BY e.id LIMIT 51
           )
           SELECT p.*, count(q.id) AS steps,
                  count(a.slot) AS reserved_steps,
                  count(CASE WHEN a.state='observed' THEN 1 END) AS observed_sends,
                  count(CASE WHEN a.state IN ('begun','unknown') THEN 1 END) AS unresolved_attempts,
                  count(CASE WHEN q.id IS NOT NULL AND a.slot IS NULL AND
                      (d.decision IS NOT 'approve' OR d.digest IS NOT q.version OR
                       q.version != approval_digest(m.sender, pr.recipient, p.id, q.step,
                                                    v.subject, v.body, q.due, q.wait_seconds))
                      THEN 1 END) AS steps_needing_review
           FROM page p JOIN enrollments e ON e.id=p.id
           JOIN prospects pr ON (pr.project,pr.id)=(e.project,e.prospect)
           JOIN mailboxes m ON m.id=p.mailbox
           LEFT JOIN queue q ON q.enrollment=p.id
           LEFT JOIN copy_versions v ON (v.slot,v.digest)=(q.id,q.version)
           LEFT JOIN attempts a ON a.slot=q.id
           LEFT JOIN decisions d ON d.id=(SELECT max(id) FROM decisions WHERE slot=q.id)
           GROUP BY p.id ORDER BY p.id""", (project, after, campaign, campaign),
    ).fetchall()
    return {"project": project, "sequences": [dict(r) | {"stopped": bool(r["stopped"])} for r in rows[:50]],
            "next_after": rows[49]["id"] if len(rows) > 50 else None}
