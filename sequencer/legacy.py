"""Import frozen snapshots without adopting legacy approvals or rescheduling mail."""
import hashlib
import json
import re
from pathlib import Path, PurePosixPath

from .store import digest, encoded, identifier, private_dir, private_file, require

CORE = {"project/config.json"} | {
    "project/data/" + name for name in (
        "prospects.jsonl", "campaigns.jsonl", "sent-log.jsonl", "approvals.jsonl",
        "replies.jsonl", "bounces.jsonl", "suppression.json", "counters.json",
        "mailboxes.json", "domains.json", "copy-variants.json", "sequences.json",
    )
}
RUNTIME = {"attempts", "reconciliations", "outbox", "holds", "locks", "ingest", "outcome-sync"}
OPTIONAL_RUNTIME = {"daily"}
SECRET_KEYS = {"password", "app_password", "smtp_pass", "client_secret", "access_token",
               "refresh_token", "api_key", "authorization", "token"}
PATH = re.compile(r"[A-Za-z0-9_. -]+(?:/[A-Za-z0-9_. -]+)*")
HEX = re.compile(r"[0-9a-f]{64}")


def sha(content):
    return hashlib.sha256(content).hexdigest()


def safe_source(root, name):
    require(isinstance(name, str) and PATH.fullmatch(name), "invalid snapshot path")
    rel = PurePosixPath(name)
    parts = rel.parts
    require(rel.as_posix() == name and not set(parts) & {".", "..", "secrets", ".git"},
            "invalid snapshot path")
    allowed = (
        name == "project/config.json"
        or parts[:2] in {("project", "data"), ("project", "drafts")} and len(parts) >= 3
        or parts[0] == "runtime" and len(parts) >= 3 and parts[1] in RUNTIME | OPTIONAL_RUNTIME
    )
    require(allowed and rel.suffix in {".json", ".jsonl", ".md", ".txt"}, "unsupported snapshot path")
    file = root
    for part in parts[:-1]:
        file /= part
        require(not file.is_symlink(), "snapshot directory contains a symlink")
    file /= parts[-1]
    private_file(file)
    return file


def historical_approval(source, path, row, approval):
    if source.startswith("project/drafts/") and not path:
        name = PurePosixPath(source).name
        return (name in {"review-state.json", "send-receipt.json", "owner-approval.json", "send-authorization.json"}
                and isinstance(approval, str) and 3 <= len(approval.split()) and len(approval) <= 512
                and any(isinstance(row.get(key), str) and HEX.fullmatch(row[key])
                        for key in ("sha256", "bodySha256", "approvedBodySha256", "finalBodySha256")))
    if source == "project/data/copy-variants.json":
        return (len(path) == 3 and path[1] == "variants" and type(path[2]) is int
                and "reviewedBy" in row and isinstance(row.get("reviewArtifactSha256"), str)
                and HEX.fullmatch(row["reviewArtifactSha256"]) and isinstance(approval, str)
                and re.fullmatch(r"[A-Z]{2,12}-[0-9]{3,}(?:-T[0-9]+)? owner [A-Za-z0-9 .,:()'/-]{1,120}", approval))
    if source != "project/data/prospects.jsonl":
        return False
    if path in {("qualificationHold",), ("previousQualificationHold",)}:
        return (isinstance(approval, dict) and set(approval) == {"quote", "recordedAt", "source"}
                and all(isinstance(value, str) for value in approval.values()))
    return (path == ("requalificationReview",) and isinstance(approval, str)
            and len(approval.split()) >= 5 and len(approval) <= 512
            and isinstance(row.get("baselineSha256"), str) and HEX.fullmatch(row["baselineSha256"]))


def reject_secrets(value, *, source="", path=()):
    if isinstance(value, dict):
        for key, child in value.items():
            if key.lower() in SECRET_KEYS:
                # Older reviewed copy rows use "authorization" for an initiative approval
                # sentence. Require the exact document shape and review evidence.
                require(key == "authorization" and historical_approval(source, path, value, child),
                        "credential field found in snapshot")
            reject_secrets(child, source=source, path=(*path, key))
    if isinstance(value, list):
        for index, child in enumerate(value):
            reject_secrets(child, source=source, path=(*path, index))


def stable_key(name, row, ordinal):
    if not isinstance(row, dict):
        return digest(name, ordinal, row)
    if name.endswith("/approvals.jsonl"):
        return digest(row.get("contactId"), row.get("step") or "initial", row.get("campaignId") or "_standing")
    if name.endswith("/sent-log.jsonl") and row.get("_attemptKey"):
        return str(row["_attemptKey"])
    if name.startswith(("runtime/attempts/", "runtime/reconciliations/")):
        return PurePosixPath(name).stem
    if name.endswith(("/replies.jsonl", "/sent-log.jsonl")) and row.get("messageId"):
        return digest(row.get("mailbox") or row.get("fromMailbox"), row["messageId"])
    for key in ("id", "key", "eventId"):
        if row.get(key):
            return str(row[key])
    return digest(name, ordinal, row)


def parse_records(name, contents):
    if name.endswith(".json"):
        return [(1, json.loads(contents))]
    if name.endswith(".jsonl"):
        return [(i, json.loads(line)) for i, line in enumerate(contents.splitlines(), 1) if line.strip()]
    return []


def snapshot(source):
    root = Path(source).absolute()
    private_dir(root)
    require(all(not (parent / ".git").exists() for parent in (root, *root.parents)),
            "import requires a frozen copy outside a Git checkout")
    manifest_file = root / "snapshot.json"
    private_file(manifest_file)
    manifest = json.loads(manifest_file.read_bytes())
    require(set(manifest) == {"schema", "project", "files", "runtime"}
            and manifest["schema"] == "outreach-frozen/v1", "invalid snapshot manifest")
    project = identifier(manifest["project"])
    files = manifest["files"]
    require(type(files) is dict and CORE <= set(files), "snapshot lacks required project files")
    inventory = manifest["runtime"]
    require(type(inventory) is dict and RUNTIME <= set(inventory) <= RUNTIME | OPTIONAL_RUNTIME,
            "snapshot lacks runtime inventory")
    for kind in RUNTIME | OPTIONAL_RUNTIME:
        listed = sorted(name for name in files if name.startswith(f"runtime/{kind}/"))
        require(inventory.get(kind, []) == listed, "runtime inventory does not match manifest")
    entries = []
    for name, expected in sorted(files.items()):
        file = safe_source(root, name)
        contents = file.read_bytes()
        require(isinstance(expected, str) and HEX.fullmatch(expected) and sha(contents) == expected,
                "snapshot hash mismatch")
        records = parse_records(name, contents)
        for _, record in records:
            reject_secrets(record, source=name)
        entries.append((name, expected, contents, records))
    return project, digest(manifest), entries


def verify(store, project, entries):
    rows = store.db.execute("SELECT path, sha256, contents FROM legacy_files WHERE project = ? ORDER BY path",
                            (project,)).fetchall()
    require(len(rows) == len(entries), "file count mismatch")
    counts = {}
    for row, (name, checksum, contents, records) in zip(rows, entries, strict=True):
        require(tuple(row) == (name, checksum, contents), "snapshot byte parity failed")
        actual = store.db.execute(
            """SELECT ordinal, stable_id, payload FROM legacy_rows
               WHERE project = ? AND path = ? ORDER BY ordinal""", (project, name),
        ).fetchall()
        expected = [(i, stable_key(name, data, i), encoded(data)) for i, data in records]
        require(list(map(tuple, actual)) == expected, "snapshot row parity failed")
        counts[name] = len(actual)
    return counts


def import_snapshot(store, root, backup):
    project, checksum, entries = snapshot(root)
    with store.write():
        previous = store.db.execute("SELECT digest FROM legacy_imports WHERE project = ?", (project,)).fetchone()
        if previous:
            require(previous["digest"] == checksum, "project already has a different snapshot")
            return report(project, checksum, verify(store, project, entries), True)
        # The writer lock freezes this exact pre-import image while a separate
        # reader copies the committed pages, including committed WAL pages.
        store.backup(backup)
        store.db.execute("INSERT INTO projects VALUES (?, 1)", (project,))
        store.db.execute("INSERT INTO legacy_imports VALUES (?, ?)", (project, checksum))
        for name, file_hash, contents, records in entries:
            store.db.execute("INSERT INTO legacy_files VALUES (?, ?, ?, ?)", (project, name, file_hash, contents))
            store.db.executemany(
                "INSERT INTO legacy_rows VALUES (?, ?, ?, ?, ?)",
                ((project, name, i, stable_key(name, row, i), encoded(row)) for i, row in records),
            )
        counts = verify(store, project, entries)
    return report(project, checksum, counts, False)


def report(project, checksum, counts, repeated):
    return {"project": project, "snapshot": checksum, "files": len(counts), "rows": sum(counts.values()),
            "by_file": counts, "repeated": repeated, "send_admission": "held"}
