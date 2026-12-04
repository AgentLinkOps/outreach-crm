"""Read-only, bounded outcome packets for a separately qualified collector."""
import hashlib
import re
import uuid
from datetime import datetime, timezone

from .store import digest, identifier, require

KINDS = {"send": "contacted", "reply": "replied", "opt_out": "do_not_contact"}
FIELDS = {"project", "workspace_id", "project_id", "prospect_id", "campaign_id", "watch_id",
          "contact_id", "contact_revision", "association_revision", "recipient_sha256"}


def revision(value):
    return isinstance(value, str) and str(uuid.UUID(value)) == value


def export(store, project, bindings, *, include_agent_attested=False):
    require(isinstance(bindings, list) and 1 <= len(bindings) <= 100, "expected a bounded binding list")
    store.check_project(project)
    by_prospect = {}
    scope = (bindings[0]["workspace_id"], bindings[0]["project_id"])
    for binding in bindings:
        require(set(binding) == FIELDS and binding["project"] == project
                and (binding["workspace_id"], binding["project_id"]) == scope,
                "invalid outcome binding scope")
        for key in FIELDS - {"association_revision", "recipient_sha256"}:
            identifier(binding[key])
        require(revision(binding["contact_revision"])
                and (type(binding["association_revision"]) is int and binding["association_revision"] == 0
                     or revision(binding["association_revision"]))
                and re.fullmatch(r"[0-9a-f]{64}", binding["recipient_sha256"]),
                "invalid outcome binding revision or recipient hash")
        require(binding["prospect_id"] not in by_prospect, "ambiguous outcome binding")
        by_prospect[binding["prospect_id"]] = binding
    events = []
    for row in store.db.execute(
        """SELECT o.*, e.prospect, e.campaign, p.recipient, m.mode FROM outcomes o
           JOIN enrollments e ON e.id = o.enrollment
           JOIN prospects p ON (p.project, p.id) = (e.project, e.prospect)
           JOIN mailboxes m ON m.id = e.mailbox
           WHERE e.project = ? AND (m.mode = 'direct' OR ?) ORDER BY o.at, o.id""",
        (project, include_agent_attested),
    ):
        binding = by_prospect.get(row["prospect"])
        if not binding or row["campaign"] != binding["campaign_id"]:
            continue
        require(hashlib.sha256(row["recipient"].encode()).hexdigest() == binding["recipient_sha256"],
                "outcome contact method changed")
        source = {"namespace": "outreach-crm", "accountRef": project, "recordRef": row["prospect"],
                  "eventId": "sqlite:" + row["id"]}
        request = {
            "projectId": scope[1], "watchId": binding["watch_id"], "contactId": binding["contact_id"],
            "contactRevision": binding["contact_revision"], "associationRevision": binding["association_revision"],
            "method": "email", "source": source,
            "idempotencyKey": "outbound:" + digest(scope[0], scope[1], source),
            "outcome": KINDS[row["kind"]],
            "occurredAt": datetime.fromtimestamp(row["at"], timezone.utc).isoformat().replace("+00:00", "Z"),
        }
        if row["kind"] == "opt_out":
            request["restrictionScope"] = "method"
        events.append({"schema": "outbound-agentlinkops-event/v1", "workspace_id": scope[0], "request": request,
                       "source_sha256": digest(dict(row)), "binding_sha256": digest(binding)})
        require(len(events) <= 100, "outcome cohort exceeds 100 events")
    return {"schema": "sequencer-outcome-handoff/v1", "project": project, "events": events}
