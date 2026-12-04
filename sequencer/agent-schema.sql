ALTER TABLE mailboxes ADD COLUMN mode TEXT NOT NULL DEFAULT 'direct' CHECK (mode IN ('direct', 'native'));
ALTER TABLE queue ADD COLUMN wait_seconds INTEGER NOT NULL DEFAULT 0 CHECK (wait_seconds >= 0);
CREATE TABLE project_mailboxes (
  project TEXT NOT NULL REFERENCES projects(id),
  mailbox TEXT NOT NULL REFERENCES mailboxes(id),
  PRIMARY KEY (project, mailbox)
);
INSERT INTO project_mailboxes SELECT DISTINCT project, mailbox FROM enrollments;
CREATE TABLE packets (
  project TEXT NOT NULL REFERENCES projects(id),
  id TEXT NOT NULL,
  digest TEXT NOT NULL,
  enrollment TEXT NOT NULL UNIQUE REFERENCES enrollments(id),
  payload TEXT NOT NULL,
  PRIMARY KEY (project, id)
);
CREATE TABLE native_evidence (
  slot TEXT PRIMARY KEY REFERENCES attempts(slot),
  mailbox TEXT NOT NULL REFERENCES mailboxes(id),
  provider_id TEXT NOT NULL,
  internet_id TEXT NOT NULL,
  thread_id TEXT NOT NULL,
  observed_at INTEGER NOT NULL,
  UNIQUE (mailbox, provider_id),
  UNIQUE (mailbox, internet_id)
);
CREATE TABLE native_drafts (
  slot TEXT PRIMARY KEY REFERENCES attempts(slot),
  mailbox TEXT NOT NULL REFERENCES mailboxes(id),
  provider_draft_id TEXT NOT NULL,
  UNIQUE (mailbox, provider_draft_id)
);
