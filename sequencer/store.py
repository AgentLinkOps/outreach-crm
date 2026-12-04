"""Single-host SQLite state and send admission."""
import hashlib
import json
import os
import re
import sqlite3
import stat
import time
import uuid
from contextlib import closing, contextmanager
from importlib.resources import files
from pathlib import Path

SCHEMA = 4
SCAN_MAX_AGE = 300
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
ADDRESS = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
DOMAIN = re.compile(r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")


class Refused(ValueError):
    """An operation could not safely proceed."""


def require(condition, reason):
    if not condition:
        raise Refused(reason)


def identifier(value):
    require(isinstance(value, str) and IDENTIFIER.fullmatch(value), "invalid identifier")
    return value


def address(value):
    require(isinstance(value, str) and ADDRESS.fullmatch(value), "invalid email address")
    return value.lower()


def valid_cap(value):
    require(type(value) is int and value >= 0, "invalid daily cap")
    return value


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(*values):
    return hashlib.sha256(encoded(values).encode()).hexdigest()


def now():
    return int(time.time())


def private_file(path):
    info = Path(path).lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
            and info.st_nlink == 1 and not info.st_mode & 0o077,
            "expected a private, owner-only regular file")


def private_dir(path):
    info = Path(path).lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
            and not info.st_mode & 0o077, "expected a private, owner-only directory")


@contextmanager
def new_file(path):
    path = Path(path).absolute()
    private_dir(path.parent)
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(descriptor)
    try:
        yield path
    except BaseException:
        path.unlink(missing_ok=True)
        raise


class Store:
    def __init__(self, path, *, initializing=False, readonly=False):
        require(sqlite3.sqlite_version_info >= (3, 38), "SQLite 3.38 or later is required")
        self.path = Path(path).absolute()
        private_dir(self.path.parent)
        private_file(self.path)
        mode = "ro" if readonly else "rw"
        self.db = sqlite3.connect(self.path.as_uri() + "?mode=" + mode, uri=True, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.create_function("approval_digest", 8, digest, deterministic=True)
        self.db.execute("PRAGMA foreign_keys = ON")
        if not readonly:
            self.db.execute("PRAGMA synchronous = FULL")
        if not initializing and self.version != SCHEMA:
            self.db.close()
            raise Refused("unsupported schema; use upgrade on a copy of the earlier database")

    @property
    def version(self):
        return self.db.execute("PRAGMA user_version").fetchone()[0]

    @classmethod
    def upgrade(cls, path):
        with cls(path, initializing=True) as store:
            if store.version == SCHEMA:
                return
            require(store.version in {1, 2, 3}, "unsupported original schema")
            # Rebuild the parent table inside one transaction without cascading child rows.
            store.db.execute("PRAGMA foreign_keys = OFF")
            store.db.executescript("BEGIN IMMEDIATE;\n" + cls.additive_schema(store.version))
            require(store.db.execute("PRAGMA foreign_key_check").fetchone() is None,
                    "mailbox migration has an invalid reference")
            store.db.execute(f"PRAGMA user_version = {SCHEMA}")
            store.db.commit()

    @staticmethod
    def additive_schema(version):
        migrations = ("agent-schema.sql", "integration-schema.sql", "agent-provider-schema.sql")
        return "".join(files(__package__).joinpath(name).read_text() for name in migrations[version - 1:])

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.db.close()

    @classmethod
    def create(cls, path, workspace=None):
        workspace = identifier(workspace) if workspace else uuid.uuid4().hex
        with new_file(path) as target, cls(target, initializing=True) as store:
            require(store.db.execute("PRAGMA journal_mode = WAL").fetchone()[0] == "wal",
                    "SQLite WAL unavailable")
            schema = files(__package__).joinpath("schema.sql").read_text()
            store.db.executescript("BEGIN IMMEDIATE;\n" + schema + cls.additive_schema(1))
            store.db.execute("INSERT INTO workspace VALUES (1, ?)", (workspace,))
            store.db.execute(f"PRAGMA user_version = {SCHEMA}")
            store.db.commit()

    @contextmanager
    def write(self):
        nested = self.db.in_transaction
        self.db.execute("SAVEPOINT nested_write" if nested else "BEGIN IMMEDIATE")
        try:
            yield
            if nested:
                self.db.execute("RELEASE nested_write")
            else:
                self.db.commit()
        except BaseException:
            if nested:
                self.db.execute("ROLLBACK TO nested_write")
                self.db.execute("RELEASE nested_write")
            else:
                self.db.rollback()
            raise

    def backup(self, path):
        with new_file(path) as target:
            with Store(self.path) as source, closing(sqlite3.connect(target)) as target_db:
                source.db.backup(target_db)
                require(target_db.execute("PRAGMA integrity_check").fetchone()[0] == "ok",
                        "backup integrity check failed")
                require(target_db.execute("PRAGMA foreign_key_check").fetchone() is None,
                        "backup foreign-key check failed")

    def project(self, project):
        self.db.execute("INSERT INTO projects(id) VALUES (?)", (identifier(project),))

    def mailbox(self, mailbox, sender, provider, settings, credential_ref, daily_cap, *, mode="direct"):
        from .providers import validate_profile
        require(mode in {"direct", "native"}, "invalid mailbox mode")
        if mode == "direct":
            validate_profile(provider, settings)
        else:
            require(provider in {"gmail", "zoho", "agent"} and settings == {}, "invalid native mailbox profile")
        self.db.execute(
            """INSERT INTO mailboxes(id, sender, provider, settings, credential_ref, daily_cap, mode)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (identifier(mailbox), address(sender), provider, encoded(settings),
             identifier(credential_ref), valid_cap(daily_cap), mode),
        )

    def profile(self, mailbox):
        row = self.db.execute("SELECT * FROM mailboxes WHERE id = ?", (mailbox,)).fetchone()
        require(row is not None, "unknown mailbox")
        return dict(row)

    def disconnect(self, mailbox, state):
        require(state in {"disconnected", "revoked"}, "invalid mailbox state")
        self.profile(mailbox)
        self.db.execute(
            """UPDATE mailboxes SET state = ?, scan_revision = scan_revision + 1,
               health = ?, scan_at = NULL WHERE id = ? AND state != 'revoked'""",
            (state, state, mailbox),
        )

    def cap(self, mailbox, daily_cap):
        updated = self.db.execute("UPDATE mailboxes SET daily_cap = ? WHERE id = ?",
                                  (valid_cap(daily_cap), mailbox))
        require(updated.rowcount == 1, "unknown mailbox")

    def reconnect(self, mailbox):
        updated = self.db.execute(
            """UPDATE mailboxes SET state = 'configured', health = 'unchecked',
               scan_revision = scan_revision + 1 WHERE id = ? AND state = 'disconnected'""", (mailbox,),
        )
        require(updated.rowcount == 1, "only disconnected mailboxes can reconnect")

    def campaign(self, project, campaign, state):
        require(state in {"paused", "active"}, "invalid campaign state")
        with self.write():
            self.check_project(project)
            self.db.execute(
                """INSERT INTO campaigns VALUES (?, ?, ?)
                   ON CONFLICT(project, id) DO UPDATE SET state = excluded.state""",
                (project, identifier(campaign), state),
            )

    def check_project(self, project):
        record = self.db.execute("SELECT imported FROM projects WHERE id = ?", (project,)).fetchone()
        require(record is not None and not record["imported"], "project unavailable or held for migration")

    def bind_mailbox(self, project, mailbox):
        self.check_project(project)
        self.db.execute("INSERT OR IGNORE INTO project_mailboxes VALUES (?,?)", (project, mailbox))

    def check_binding(self, project, mailbox):
        record = self.db.execute("SELECT 1 FROM project_mailboxes WHERE (project,mailbox)=(?,?)",
                                 (project, mailbox)).fetchone()
        require(record is not None, "mailbox is not bound to this project")

    def enroll(self, project, campaign, prospect, recipient, mailbox):
        recipient = address(recipient)
        identifier(prospect)
        enrollment = digest(project, campaign, recipient)
        with self.write():
            self.bind_mailbox(project, mailbox)
            self.db.execute("INSERT OR IGNORE INTO prospects VALUES (?, ?, ?)", (project, prospect, recipient))
            row = self.db.execute("SELECT recipient FROM prospects WHERE project = ? AND id = ?",
                                  (project, prospect)).fetchone()
            require(row is not None and row["recipient"] == recipient, "prospect/recipient identity mismatch")
            self.db.execute("INSERT OR IGNORE INTO enrollments VALUES (?, ?, ?, ?, ?, NULL)",
                            (enrollment, project, campaign, prospect, mailbox))
            row = self.db.execute("SELECT mailbox, prospect FROM enrollments WHERE id = ?",
                                  (enrollment,)).fetchone()
            require(row is not None and (row["mailbox"], row["prospect"]) == (mailbox, prospect),
                    "enrollment identity and sender are immutable")
        return enrollment

    def stage(self, enrollment, step, due, subject, body, *, wait_seconds=0):
        require(type(step) is int and step > 0 and type(due) is int and due >= 0, "invalid step or due time")
        require(isinstance(subject, str) and subject.strip() and len(subject) <= 250
                and not any(ord(c) < 32 or ord(c) == 127 for c in subject), "invalid subject")
        require(isinstance(body, str) and body.strip() and len(body) <= 100_000
                and "\x00" not in body, "invalid body")
        require(type(wait_seconds) is int and wait_seconds >= 0, "invalid follow-up delay")
        body = body.replace("\r\n", "\n").replace("\r", "\n")
        slot = digest(enrollment, step)
        with self.write():
            row = self.message_context(enrollment)
            version = digest(row["sender"], row["recipient"], enrollment, step, subject, body, due, wait_seconds)
            require(not self.attempt_exists(slot), "slot already reserved")
            prior = self.db.execute("SELECT version FROM queue WHERE id = ?", (slot,)).fetchone()
            self.db.execute(
                """INSERT INTO queue(id, enrollment, step, due, version, wait_seconds) VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET due = excluded.due, version = excluded.version,
                                                 wait_seconds = excluded.wait_seconds""",
                (slot, enrollment, step, due, version, wait_seconds),
            )
            self.db.execute("INSERT OR IGNORE INTO copy_versions VALUES (?, ?, ?, ?)",
                            (slot, version, subject, body))
            if prior and prior["version"] != version:
                self.db.execute(
                    """INSERT INTO decisions(slot, digest, decision, reviewer, at)
                       VALUES (?, ?, 'hold', 'copy revision', ?)""", (slot, version, now()),
                )
        return {"slot": slot, "digest": version}

    def message_context(self, enrollment):
        row = self.db.execute(
            """SELECT e.*, p.recipient, m.sender FROM enrollments e
               JOIN prospects p ON (p.project, p.id) = (e.project, e.prospect)
               JOIN mailboxes m ON m.id = e.mailbox WHERE e.id = ?""", (enrollment,),
        ).fetchone()
        require(row is not None, "unknown enrollment")
        self.check_project(row["project"])
        return row

    def attempt_exists(self, slot):
        return self.db.execute("SELECT 1 FROM attempts WHERE slot = ?", (slot,)).fetchone() is not None

    def decide(self, slot, version, decision, reviewer):
        require(isinstance(reviewer, str) and reviewer.strip(), "reviewer required")
        with self.write():
            row = self.db.execute(
                """SELECT q.version, approval_digest(m.sender, p.recipient, e.id, q.step,
                          v.subject, v.body, q.due, q.wait_seconds) AS current_digest
                   FROM queue q JOIN copy_versions v ON (v.slot,v.digest)=(q.id,q.version)
                   JOIN enrollments e ON e.id=q.enrollment JOIN mailboxes m ON m.id=e.mailbox
                   JOIN prospects p ON (p.project,p.id)=(e.project,e.prospect) WHERE q.id=?""", (slot,)
            ).fetchone()
            require(row is not None and row["version"] == version, "approval must identify the current exact draft")
            require(decision != "approve" or version == row["current_digest"],
                    "restage and review the draft with its due time and follow-up delay")
            require(not self.attempt_exists(slot), "slot already reserved")
            self.db.execute("INSERT INTO decisions(slot, digest, decision, reviewer, at) VALUES (?, ?, ?, ?, ?)",
                            (slot, version, decision, reviewer, now()))

    def suppress(self, kind, value, reason):
        value = address(value) if kind == "email" else value.lower()
        require(kind == "email" or kind == "domain" and DOMAIN.fullmatch(value), "invalid suppression")
        self.db.execute("INSERT OR IGNORE INTO suppressions VALUES (?, ?, ?, ?)", (kind, value, reason, now()))

    def stop(self, enrollment, reason):
        self.message_context(enrollment)
        self.db.execute("UPDATE enrollments SET stopped = coalesce(stopped, ?) WHERE id = ?",
                        (reason, enrollment))

    def eligible(self, mailbox, at, *, project=None, slot=None):
        return self.db.execute(
            """SELECT q.*, e.mailbox, p.recipient, m.sender, d.id AS approval, v.subject, v.body,
                      r.thread_id, r.provider_id AS parent_provider_id,
                      coalesce(n.internet_id, parent_attempt.internet_id) AS parent
               FROM queue q
               JOIN copy_versions v ON (v.slot, v.digest) = (q.id, q.version)
               JOIN decisions d ON d.id = (SELECT max(id) FROM decisions WHERE slot = q.id)
               JOIN enrollments e ON e.id = q.enrollment
               JOIN projects j ON j.id = e.project
               JOIN campaigns c ON (c.project, c.id) = (e.project, e.campaign)
               JOIN prospects p ON (p.project, p.id) = (e.project, e.prospect)
               JOIN mailboxes m ON m.id = e.mailbox
               LEFT JOIN queue previous ON previous.enrollment = q.enrollment AND previous.step = q.step - 1
               LEFT JOIN attempts parent_attempt ON parent_attempt.slot = previous.id
               LEFT JOIN receipts r ON r.slot = previous.id AND r.kind = 'observed'
               LEFT JOIN native_evidence n ON n.slot = previous.id
               LEFT JOIN copy_versions previous_copy ON (previous_copy.slot, previous_copy.digest)
                                                        = (previous.id, previous.version)
               WHERE e.mailbox = ? AND (? IS NULL OR e.project = ?)
                 AND (? IS NULL OR q.id = ?) AND q.due <= ? AND d.digest = q.version AND d.decision = 'approve'
                 AND q.version = approval_digest(m.sender, p.recipient, e.id, q.step, v.subject, v.body, q.due, q.wait_seconds)
                 AND c.state = 'active' AND e.stopped IS NULL AND j.imported = 0
                 AND m.state = 'configured'
                 AND (q.step = 1 OR (r.slot IS NOT NULL AND r.at + q.wait_seconds <= ? AND v.subject = previous_copy.subject))
                 AND NOT EXISTS (SELECT 1 FROM attempts WHERE slot = q.id)
                 AND NOT EXISTS (SELECT 1 FROM suppressions s WHERE
                       (s.kind = 'email' AND s.value = p.recipient) OR
                       (s.kind = 'domain' AND s.value = substr(p.recipient, instr(p.recipient,'@') + 1)))
                 AND NOT EXISTS (SELECT 1 FROM attempts a WHERE a.mailbox = e.mailbox
                       AND a.state IN ('begun', 'unknown'))
               ORDER BY q.due, q.id LIMIT 1""", (mailbox, project, project, slot, slot, at, at),
        ).fetchone()

    def reserve(self, mailbox, revision, *, project=None):
        with self.write():
            at = now()
            profile = self.profile(mailbox)
            scan = profile["scan_at"]
            require(profile["state"] == "configured" and profile["health"] == "ok"
                    and profile["scan_revision"] == revision and scan is not None
                    and 0 <= at - scan <= SCAN_MAX_AGE, "mailbox reply scan is stale or changed")
            require(profile["mode"] == "direct", "native mailbox is managed by its agent")
            row = self.eligible(mailbox, at, project=project)
            return self.reserve_slot(profile, row, at)

    def daily_cap_reached(self, mailbox, daily_cap, at):
        used = self.db.execute("SELECT count(*) FROM attempts WHERE mailbox = ? AND begun >= ?",
                               (mailbox, at // 86400 * 86400)).fetchone()[0]
        return used >= daily_cap

    def reserve_slot(self, profile, row, at):
        if row is None:
            return None
        mailbox = profile["id"]
        if self.daily_cap_reached(mailbox, profile["daily_cap"], at):
            return None
        workspace = self.db.execute("SELECT id FROM workspace").fetchone()[0]
        internet_id = f"<{digest(workspace, row['id'])}@{row['sender'].split('@')[1]}>"
        self.db.execute("INSERT INTO attempts VALUES (?, ?, ?, ?, ?, 'begun')",
                        (row["id"], row["approval"], mailbox, internet_id, at))
        return dict(row) | {"internet_id": internet_id}

    def mailbox_needs_reconciliation(self, mailbox):
        return self.db.execute(
            "SELECT 1 FROM attempts WHERE mailbox=? AND state IN ('begun','unknown') LIMIT 1",
            (mailbox,),
        ).fetchone() is not None

    def pending_readback(self, mailbox, *, project=None):
        return self.db.execute(
            """SELECT a.*, q.enrollment, p.recipient, m.sender, v.subject, v.body, r.provider_id, r.thread_id,
                      parent.internet_id AS parent, observed.thread_id AS expected_thread
               FROM attempts a JOIN queue q ON q.id = a.slot
               JOIN copy_versions v ON (v.slot, v.digest) = (q.id, q.version)
               JOIN enrollments e ON e.id = q.enrollment
               JOIN prospects p ON (p.project, p.id) = (e.project, e.prospect)
               JOIN mailboxes m ON m.id = a.mailbox
               LEFT JOIN receipts r ON r.slot = a.slot AND r.kind = 'accepted'
               LEFT JOIN queue previous ON previous.enrollment = q.enrollment AND previous.step = q.step - 1
               LEFT JOIN attempts parent ON parent.slot = previous.id
               LEFT JOIN receipts observed ON observed.slot = parent.slot AND observed.kind = 'observed'
               WHERE a.mailbox = ? AND a.state != 'observed' AND (? IS NULL OR e.project = ?)
               ORDER BY a.state = 'accepted', a.begun, a.slot LIMIT 20""", (mailbox, project, project),
        ).fetchall()

    def receipt(self, slot, proof, kind):
        at = proof.at if kind == "observed" and proof.at is not None else now()
        require(proof.provider_id and type(at) is int and at > 0, "invalid provider proof")
        with self.write():
            row = self.db.execute(
                "SELECT a.state, q.enrollment FROM attempts a JOIN queue q ON q.id = a.slot WHERE a.slot = ?",
                (slot,),
            ).fetchone()
            require(row is not None, "unknown attempt")
            self.db.execute("INSERT OR IGNORE INTO receipts VALUES (?, ?, ?, ?, ?)",
                            (slot, kind, at, proof.provider_id, proof.thread_id))
            stored = self.db.execute("SELECT provider_id, thread_id, at FROM receipts WHERE slot = ? AND kind = ?",
                                     (slot, kind)).fetchone()
            require(tuple(stored)[:2] == (proof.provider_id, proof.thread_id), "conflicting provider receipt")
            if row["state"] != "observed":
                self.db.execute("UPDATE attempts SET state = ? WHERE slot = ?", (kind, slot))
            if kind == "observed":
                self.outcome(row["enrollment"], slot, "send", stored["at"], proof.provider_id)

    def outcome(self, enrollment, slot, kind, at, provider_id):
        workspace = self.db.execute("SELECT id FROM workspace").fetchone()[0]
        self.db.execute("INSERT OR IGNORE INTO outcomes VALUES (?, ?, ?, ?, ?, ?)",
                        (digest(workspace, enrollment, slot, kind, provider_id),
                         enrollment, slot, kind, at, provider_id))

    def record_scan(self, profile, cursor, events, started):
        with self.write():
            updated = self.db.execute(
                """UPDATE mailboxes SET cursor = ?, scan_at = ?, health = 'ok', scan_revision = scan_revision + 1
                   WHERE id = ? AND scan_revision = ? AND state = 'configured'""",
                (encoded(cursor), started, profile["id"], profile["scan_revision"]),
            )
            require(updated.rowcount == 1, "mailbox reply scan superseded")
            for event in events:
                self.record_inbound(profile["id"], event, started)
        return profile["scan_revision"] + 1

    def mailbox_failed(self, profile, health):
        self.db.execute(
            """UPDATE mailboxes SET health = ?, scan_at = NULL, scan_revision = scan_revision + 1
               WHERE id = ? AND scan_revision = ? AND state = 'configured'""",
            (health, profile["id"], profile["scan_revision"]),
        )

    def record_inbound(self, mailbox, event, at, *, slot=None):
        rows = self.db.execute(
            """SELECT DISTINCT e.id, a.slot, p.recipient
               FROM attempts a JOIN queue q ON q.id = a.slot
               JOIN enrollments e ON e.id = q.enrollment
               JOIN prospects p ON (p.project, p.id) = (e.project, e.prospect)
               LEFT JOIN receipts r ON r.slot = a.slot
               WHERE a.mailbox = ? AND (? IS NULL OR a.slot = ?) AND
                 ((a.begun <= ? AND p.recipient = ?) OR
                  (r.thread_id IS NOT NULL AND r.thread_id = ?) OR
                  a.internet_id IN (SELECT value FROM json_each(?)))
               ORDER BY e.id, q.step DESC""",
            (mailbox, slot, slot, event.at or at, event.sender, event.thread_id, encoded(event.references)),
        ).fetchall()
        if slot is None and event.kind == "opt_out" and self.db.execute(
            """SELECT 1 FROM enrollments e JOIN prospects p ON (p.project,p.id)=(e.project,e.prospect)
               WHERE e.mailbox=? AND p.recipient=? LIMIT 1""", (mailbox, event.sender),
        ).fetchone():
            self.suppress("email", event.sender, "opt_out")
        for row in rows:
            sender_hash = hashlib.sha256(event.sender.encode()).hexdigest()
            accepted = self.db.execute(
                "INSERT OR IGNORE INTO observations VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (mailbox, event.id, event.kind, row["id"], row["slot"], event.at or at,
                 event.provider_ref or event.id, sender_hash),
            )
            if accepted.rowcount:
                self.db.execute("UPDATE enrollments SET stopped = coalesce(stopped, ?) WHERE id = ?",
                                (event.kind if event.sender == row["recipient"] else "needs_review", row["id"]))
                if event.kind == "opt_out" and event.sender == row["recipient"]:
                    self.suppress("email", row["recipient"], "opt_out")
                if event.kind in {"reply", "opt_out"} and event.sender == row["recipient"] and event.at:
                    self.outcome(row["id"], row["slot"], event.kind, event.at, event.id)
