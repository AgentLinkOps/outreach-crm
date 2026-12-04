CREATE TABLE workspace (
  singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
  id TEXT NOT NULL UNIQUE
);
CREATE TABLE projects (
  id TEXT PRIMARY KEY,
  imported INTEGER NOT NULL DEFAULT 0 CHECK (imported IN (0, 1))
);
CREATE TABLE mailboxes (
  id TEXT PRIMARY KEY,
  sender TEXT NOT NULL UNIQUE,
  provider TEXT NOT NULL CHECK (provider IN ('gmail', 'zoho')),
  settings TEXT NOT NULL,
  credential_ref TEXT NOT NULL UNIQUE,
  daily_cap INTEGER NOT NULL CHECK (daily_cap >= 0),
  state TEXT NOT NULL DEFAULT 'configured'
    CHECK (state IN ('configured', 'disconnected', 'revoked')),
  cursor TEXT,
  scan_at INTEGER,
  scan_revision INTEGER NOT NULL DEFAULT 0,
  health TEXT NOT NULL DEFAULT 'unchecked'
);
CREATE TABLE campaigns (
  project TEXT NOT NULL REFERENCES projects(id),
  id TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'paused' CHECK (state IN ('paused', 'active')),
  PRIMARY KEY (project, id)
);
CREATE TABLE prospects (
  project TEXT NOT NULL REFERENCES projects(id),
  id TEXT NOT NULL,
  recipient TEXT NOT NULL,
  PRIMARY KEY (project, id),
  UNIQUE (project, recipient)
);
CREATE TABLE enrollments (
  id TEXT PRIMARY KEY,
  project TEXT NOT NULL,
  campaign TEXT NOT NULL,
  prospect TEXT NOT NULL,
  mailbox TEXT NOT NULL REFERENCES mailboxes(id),
  stopped TEXT,
  FOREIGN KEY (project, campaign) REFERENCES campaigns(project, id),
  FOREIGN KEY (project, prospect) REFERENCES prospects(project, id),
  UNIQUE (project, campaign, prospect)
);
CREATE TABLE queue (
  id TEXT PRIMARY KEY,
  enrollment TEXT NOT NULL REFERENCES enrollments(id),
  step INTEGER NOT NULL CHECK (step > 0),
  due INTEGER NOT NULL,
  version TEXT NOT NULL,
  FOREIGN KEY (id, version) REFERENCES copy_versions(slot, digest) DEFERRABLE INITIALLY DEFERRED,
  UNIQUE (enrollment, step)
);
CREATE INDEX queue_due ON queue(due, id);
CREATE TABLE copy_versions (
  slot TEXT NOT NULL REFERENCES queue(id),
  digest TEXT NOT NULL,
  subject TEXT NOT NULL,
  body TEXT NOT NULL,
  PRIMARY KEY (slot, digest)
);
CREATE TABLE decisions (
  id INTEGER PRIMARY KEY,
  slot TEXT NOT NULL,
  digest TEXT NOT NULL,
  decision TEXT NOT NULL CHECK (decision IN ('approve', 'hold')),
  reviewer TEXT NOT NULL,
  at INTEGER NOT NULL,
  FOREIGN KEY (slot, digest) REFERENCES copy_versions(slot, digest)
);
CREATE INDEX decisions_slot ON decisions(slot, id DESC);
CREATE TABLE attempts (
  slot TEXT PRIMARY KEY REFERENCES queue(id),
  decision INTEGER NOT NULL REFERENCES decisions(id),
  mailbox TEXT NOT NULL REFERENCES mailboxes(id),
  internet_id TEXT NOT NULL UNIQUE,
  begun INTEGER NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('begun', 'unknown', 'accepted', 'observed'))
);
CREATE INDEX attempts_mailbox ON attempts(mailbox, begun);
CREATE TABLE attempt_history (
  id INTEGER PRIMARY KEY,
  slot TEXT NOT NULL REFERENCES attempts(slot),
  state TEXT NOT NULL,
  at INTEGER NOT NULL
);
CREATE TRIGGER attempt_begun AFTER INSERT ON attempts
BEGIN
  INSERT INTO attempt_history(slot, state, at) VALUES (NEW.slot, NEW.state, NEW.begun);
END;
CREATE TRIGGER attempt_changed AFTER UPDATE OF state ON attempts WHEN OLD.state != NEW.state
BEGIN
  INSERT INTO attempt_history(slot, state, at) VALUES (NEW.slot, NEW.state, unixepoch());
END;
CREATE TABLE receipts (
  slot TEXT NOT NULL REFERENCES attempts(slot),
  kind TEXT NOT NULL CHECK (kind IN ('accepted', 'observed')),
  at INTEGER NOT NULL,
  provider_id TEXT,
  thread_id TEXT,
  PRIMARY KEY (slot, kind)
);
CREATE TABLE observations (
  mailbox TEXT NOT NULL REFERENCES mailboxes(id),
  provider_id TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('reply', 'auto_reply', 'opt_out', 'bounce')),
  enrollment TEXT NOT NULL REFERENCES enrollments(id),
  slot TEXT NOT NULL REFERENCES attempts(slot),
  at INTEGER NOT NULL,
  provider_ref TEXT NOT NULL,
  sender_sha256 TEXT NOT NULL,
  PRIMARY KEY (mailbox, provider_id, enrollment)
);
CREATE TABLE suppressions (
  kind TEXT NOT NULL CHECK (kind IN ('email', 'domain')),
  value TEXT NOT NULL,
  reason TEXT NOT NULL,
  at INTEGER NOT NULL,
  PRIMARY KEY (kind, value)
);
CREATE TABLE outcomes (
  id TEXT PRIMARY KEY,
  enrollment TEXT NOT NULL REFERENCES enrollments(id),
  slot TEXT NOT NULL REFERENCES attempts(slot),
  kind TEXT NOT NULL CHECK (kind IN ('send', 'reply', 'opt_out')),
  at INTEGER NOT NULL,
  provider_id TEXT NOT NULL
);
CREATE TABLE legacy_imports (
  project TEXT PRIMARY KEY REFERENCES projects(id),
  digest TEXT NOT NULL
);
CREATE TABLE legacy_files (
  project TEXT NOT NULL REFERENCES legacy_imports(project),
  path TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  contents BLOB NOT NULL,
  PRIMARY KEY (project, path)
);
CREATE TABLE legacy_rows (
  project TEXT NOT NULL,
  path TEXT NOT NULL,
  ordinal INTEGER NOT NULL,
  stable_id TEXT NOT NULL,
  payload TEXT NOT NULL,
  PRIMARY KEY (project, path, ordinal),
  FOREIGN KEY (project, path) REFERENCES legacy_files(project, path)
);
CREATE INDEX legacy_identity ON legacy_rows(project, path, stable_id, ordinal);
CREATE VIEW legacy_latest AS
SELECT r.* FROM legacy_rows r
WHERE r.ordinal = (SELECT max(prev.ordinal) FROM legacy_rows prev
    WHERE (prev.project, prev.path, prev.stable_id) = (r.project, r.path, r.stable_id));
CREATE VIEW legacy_send_evidence AS
SELECT project, ordinal, stable_id, payload,
       CASE
         WHEN json_extract(payload, '$._guard_status') = 'uncertain_attempt' THEN 'unknown'
         WHEN json_extract(payload, '$._guard_status') IN ('ambiguous_failure', 'failed') THEN 'failed_or_ambiguous'
         WHEN json_extract(payload, '$._guard_record') = 1
           OR json_extract(payload, '$.bodyHash') = '_guard' THEN 'guard'
         WHEN json_extract(payload, '$.scheduledAt') IS NOT NULL
           AND json_extract(payload, '$.via') IN ('api', 'mcp') THEN 'provider_scheduled'
         ELSE 'legacy_record'
       END AS disposition
FROM legacy_rows WHERE path = 'project/data/sent-log.jsonl';
CREATE VIEW legacy_suppressions AS
SELECT r.project, 'email' AS kind, item.value FROM legacy_rows r, json_each(r.payload, '$.emails') item
WHERE r.path = 'project/data/suppression.json'
UNION ALL
SELECT r.project, 'domain', item.value FROM legacy_rows r, json_each(r.payload, '$.domains') item
WHERE r.path = 'project/data/suppression.json';
