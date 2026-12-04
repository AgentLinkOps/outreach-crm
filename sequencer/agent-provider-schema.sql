CREATE TABLE mailboxes_new (
  id TEXT PRIMARY KEY,
  sender TEXT NOT NULL UNIQUE,
  provider TEXT NOT NULL CHECK (provider IN ('gmail', 'zoho') OR (mode = 'native' AND provider = 'agent')),
  settings TEXT NOT NULL,
  credential_ref TEXT NOT NULL UNIQUE,
  daily_cap INTEGER NOT NULL CHECK (daily_cap >= 0),
  state TEXT NOT NULL DEFAULT 'configured'
    CHECK (state IN ('configured', 'disconnected', 'revoked')),
  cursor TEXT,
  scan_at INTEGER,
  scan_revision INTEGER NOT NULL DEFAULT 0,
  health TEXT NOT NULL DEFAULT 'unchecked',
  mode TEXT NOT NULL DEFAULT 'direct' CHECK (mode IN ('direct','native'))
);
INSERT INTO mailboxes_new SELECT id,sender,provider,settings,credential_ref,daily_cap,state,cursor,scan_at,scan_revision,health,mode FROM mailboxes;
DROP TABLE mailboxes;
ALTER TABLE mailboxes_new RENAME TO mailboxes;
