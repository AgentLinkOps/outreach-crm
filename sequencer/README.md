# Portable mailbox sequencer

One operator, one workspace per SQLite database, multiple projects and mailboxes per workspace. Python 3.10+ with SQLite 3.38+ and its JSON functions, on macOS or Linux. The package uses the standard library. It runs outside the legacy CRM and has no Fleet, Git, Node, scheduler, or hosted-service dependency.

Start with the [copy-paste agent setup](AGENT-SETUP.md) for native email tracking or direct mailbox mode.

## Offline bot rehearsal

From the checkout, run `demo_dir="$(mktemp -d)"`, then
`python3 -m sequencer --db "$demo_dir/workspace.sqlite" rehearse` to create a synthetic workspace.
Run `python3 -m sequencer --db "$demo_dir/workspace.sqlite" preview grok-rehearsal` to read the
redacted project status without credentials. Both mailboxes should show a due synthetic draft.

## Local workflow

Create the state directory on a local filesystem with mode 700. Use a single database on the owning host, including for multiple worker processes. Keep backups, input packets and credential files in owner-only storage outside the checkout. Database files are mode 600, and SQLite maintains its own WAL sidecars. Use full-disk encryption or equivalent protection for private material at rest.

```sh
umask 077
mkdir -p "$HOME/.local/state/mail-sequencer"
mkdir -p "$HOME/.config/mail-sequencer/credentials"
db="$HOME/.local/state/mail-sequencer/workspace.sqlite"
python3 -m sequencer --db "$db" init
python3 -m sequencer --db "$db" project example
python3 -m sequencer --db "$db" mailbox /private/zoho-profile.json
python3 -m sequencer --db "$db" campaign example followup paused
python3 -m sequencer --db "$db" enroll example followup person person@fixture.invalid zoho-eu
python3 -m sequencer --db "$db" stage /private/draft.json
python3 -m sequencer --db "$db" show SLOT
python3 -m sequencer --db "$db" decide SLOT DIGEST approve --reviewer NAME
python3 -m sequencer --db "$db" campaign example followup active
python3 -m sequencer --db "$db" run zoho-eu
```

A draft JSON object has `enrollment` (returned by enroll), `step` (1 for the first message), `due` (UTC Unix seconds), `subject`, and `body` (plain text). Use a fixture recipient until the provider path is independently qualified for the permitted use. Review the sender, recipient, subject and body in `show` before recording a decision. The latest decision must approve the current version. Edits hold the slot even if the copy later returns to a previously approved version. Approval covers the due time and follow-up delay. Changing either requires another review. Each follow-up needs its own approved draft, due time, and a verified Sent copy of the prior step with the same subject. Mailbox and recipient affinity is fixed at enrollment. To pause use the campaign state, `decide … hold`, `stop ENROLLMENT REASON`, or `suppress email|domain VALUE REASON` depending on scope. Suppressions apply across the workspace.

`run` defaults to a read-only, offline preview. An armed invocation needs both `--execute` and `--credential-dir` and submits at most one eligible message. The preview can show an advisory eligible slot before the worker rechecks the daily cap and inbox freshness. Use `status MAILBOX` to see local state, cap, cursor and attempt counts, or `attempt SLOT` to review reservation history and provider receipts. `collect MAILBOX --credential-dir PATH` only reads provider state and records inbound messages and Sent proof. It has no send path.

## Mailboxes

Each profile JSON has `mailbox`, `sender`, `provider`, `settings`, `credential_ref`, and `daily_cap`. A workspace can have multiple Gmail and Zoho profiles. Each uses a distinct primary From address and credential reference, a cap on reservations per UTC day, a private inbox cursor, and its own Sent searches. Use `cap MAILBOX LIMIT` to change that limit. A cap of zero pauses submission while allowing collection. A credential reference names a file `REF.json` in the operator-owned mode-700 credential directory. Each file must be a mode-600 regular file with one link. The record stores the reference. The provider credential stays in that directory or is provisioned there from the operator's secret manager. The candidate uses the same primary identity for authentication and From.

### Zoho Mail

Example profile:

```json
{
  "mailbox": "zoho-eu",
  "sender": "zoho@fixture.invalid",
  "provider": "zoho",
  "settings": {
    "region": "eu",
    "smtp_host": "smtppro.zoho.eu",
    "imap_host": "imappro.zoho.eu",
    "folders": ["INBOX", "Spam"],
    "sent_folder": "Sent"
  },
  "credential_ref": "zoho-eu",
  "daily_cap": 2
}
```

Use the server names shown in the mailbox settings for its account type and data center. The candidate handles explicit US, EU, India, Australia, Japan and Canada host families, implicit TLS on SMTP 465 and IMAP 993, and ASCII folder names. Verify exact folder names and that Zoho saves SMTP-sent messages to Sent. An eligible account needs SMTP and IMAP access, which can depend on plan and organization policy. Generate a dedicated revocable app password in Zoho Accounts and put it in the credential file as `{"app_password":"…"}`. Run `diagnose MAILBOX --credential-dir PATH` to verify SMTP authentication and the configured IMAP folders without sending. [Zoho SMTP settings](https://www.zoho.com/mail/help/zoho-smtp.html), [Zoho IMAP settings](https://www.zoho.com/mail/help/imap-access.html), [app passwords](https://help.zoho.com/portal/en/kb/accounts/manage-your-zoho-account/articles/mfa-application-specific-passwords)

Zoho regional OAuth Mail API is a separate future adapter. The published scopes for account discovery, send and mail reading are `ZohoMail.accounts.READ`, `ZohoMail.messages.CREATE`, and `ZohoMail.messages.READ`. A later candidate needs the exact regional authorization, token and Mail API hosts, account role and plan checks, and independent verification of Sent correlation and following up to a previously sent parent. [Zoho Mail API and data centers](https://www.zoho.com/mail/help/api/getting-started-with-api.html), [Zoho Mail OAuth](https://www.zoho.com/mail/help/api/using-oauth-2.html), [Zoho send endpoint](https://www.zoho.com/mail/help/api/post-send-an-email.html)

### Gmail and Google Workspace

Use `"provider":"gmail"` and `"settings":{"audience":"consumer"}` for a consumer mailbox or `"audience":"workspace"` for a managed mailbox. Audience records the operator's account class. The token must resolve to the profile's exact primary address. Enable Gmail API on your own Google Cloud project and create a **Desktop** OAuth client. Save its downloaded JSON privately and run `authorize-gmail MAILBOX PRIVATE_CLIENT_JSON CREDENTIAL_DIR`. It provides a browser consent URL and waits up to three minutes at a loopback callback using state and PKCE. It checks the scopes and authenticated mailbox before writing a new credential file. An operator secret manager may instead provision a file with `client_id`, `client_secret` and `refresh_token` from an appropriate Desktop grant. Run `diagnose MAILBOX --credential-dir PATH` to verify refresh, mailbox identity and read access. [Google Desktop OAuth](https://developers.google.com/identity/protocols/oauth2/native-app), [Gmail send endpoint](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/send)

The API accepts the sensitive `gmail.send` scope for send-only. This sequencer also requires restricted `gmail.readonly` for history, reply detection and full Sent proof. Consumer Gmail uses an External audience. Workspace Internal OAuth is scoped to users in the owning organization, and Workspace admins can restrict OAuth app access. External testing for these scopes has expiring refresh tokens. Public distribution may require brand and scope verification, plus Google’s restricted-data assessment conditions where applicable. Account consent and operator client eligibility must be verified for each supported lane. [Gmail scopes](https://developers.google.com/workspace/gmail/api/auth/scopes), [OAuth app state](https://developers.google.com/identity/protocols/oauth2/production-readiness/overview), [Google OAuth policies](https://developers.google.com/identity/protocols/oauth2/policies)

### Disconnect, readback and quotas

`disconnect MAILBOX` blocks new sends and mailbox reads locally. `reconnect MAILBOX` preserves the cursor and requires a fresh successful scan at execution. Revoke the grant or password in the provider first when removing access, then use `disconnect MAILBOX --revoked` for a terminal local disconnection. Replace credentials only for the same mailbox and identity. Account-level limits and policy still apply.

Gmail reads bounded history pages and provider thread IDs. Zoho IMAP tracks per-folder UIDVALIDITY and UIDs. The initial scan establishes the current high-water mark for a fresh mailbox. A cursor gap, read error, or overflow refuses submission and retains the previous cursor. Repair through separately verified replay of the missing window before re-enabling a mailbox. Replies, recognized delivery-status notices, and auto-replies stop an associated enrollment. Exact opts-out by the enrolled address add workspace suppression. Inbound correlations use the provider thread, original message ID or enrolled address. The deliberately conservative address match can stop a sequence on unrelated messages from the same sender. Recognized opt-out requests in plain text or HTML suppress the matched recipient. Review unfamiliar wording, forwarded replies, provider-specific DSNs, folder moves, retention, and missed or delayed provider events require live qualification or manual stops. [Gmail history API](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.history/list), [Gmail threading](https://developers.google.com/workspace/gmail/api/guides/threads)

## Reservation and recovery

A worker scans its mailbox before attempting a send. A short SQLite write transaction checks the scan revision and freshness, current approval, campaign state, enrollment stop, suppression, mailbox state, UTC cap, and any unresolved reservation. It commits one durable reservation with a unique slot and Internet Message-ID before calling the provider. A crash after commit can leave a `begun` attempt even if the provider was never called. An exception can leave it `unknown`. Neither state expires into a retry. A provider acceptance response is recorded separately from a subsequent exact Sent match. Only the latter produces a send outcome and allows the following step. Positive Sent readback can advance an unknown attempt. Search absence, timeouts, changed body/identity, or multiple matches leave the original slot reserved. There is no negative-proof retry in this candidate. A stop committed before reservation blocks the send. A reply can arrive between the final scan and provider submission, and a committed reservation can already be in flight when a stop is recorded.

In project previews, `needs_reconciliation: true` means a mailbox has an unresolved reservation, possibly in another project. Inspect the mailbox-wide status on the owning machine before resuming. A thread-matched reply from another address holds its enrollment for review. Verify the sender before applying an address-wide suppression.

When upgrading from v0.1.1 or earlier, review pending packets and run `approve-packet` against their exact digest. The command preserves reserved steps. For standalone drafts, restage the reviewed text, due time and delay, then approve the new digest. Existing approvals lack the timing fields required for sending.

A restored backup and its original cannot both send. Rolling back a copy before any provider effects is safe. After an armed run, an older backup may lack reservations that the provider accepted. Keep that restore offline until provider effects and the newer attempt journal are reconciled. WAL concurrency is for local processes on the same filesystem and database, excluding network mounts, copied instances and multi-host writers.

## Frozen legacy import and rollback

Prepare a private **copy outside any Git checkout**. Freeze original writers and record exact worker, provider outbox and lock custody before producing a real cutover snapshot. For this candidate use a synthetic snapshot. Put copied project files under `project/` and runtime evidence under `runtime/`. A lock receipt describes the original inode/process and admission state. The importer does not treat the copied inode as a live lock.

A mode-600 `snapshot.json` uses this structure:

```text
schema = "outreach-frozen/v1"
project = exact local project ID
files = { "project/config.json": SHA256, ... }  # relative file names to SHA-256 of exact bytes
runtime = { attempts: [...], reconciliations: [...], outbox: [...], holds: [...],
            locks: [...], ingest: [...], "outcome-sync": [...] }
```

Include the required config and core ledgers listed in [legacy.py](legacy.py). Represent a confirmed absent optional ledger with an empty JSONL or the appropriate empty JSON and document the absence at capture. Include exact draft artifacts and optional project data only after review. For each runtime group, list every copied receipt path in sorted order or an explicit empty list if the group has no evidence. Source archives can contain PII. Review for embedded secrets before inclusion. The importer checks owner-only files, paths, known credential fields, hashes and parseability. It retains the append order, stable legacy IDs, version history, and bytes in SQLite. `legacy_latest` provides a latest-by-identity view while `legacy_rows` contains the full history. The `legacy_send_evidence` and `legacy_suppressions` views make guard dispositions and project-level suppression reviewable. Archived guards, approvals, deferred actions, reconciliations and collected hosted outcomes do not become fresh send permissions or events.

```sh
python3 -m sequencer --db "$db" import-legacy /private/copied-snapshot --backup /private/pre-import.sqlite
```

Use a dedicated staged database. The import produces an integrity-checked backup and inserts the snapshot transactionally. The receipt records exact row and file counts and per-file parity. Rerunning the same snapshot verifies it against the stored data. A changed snapshot for that project fails. On rollback close the staged database and reopen the pre-import backup under exclusive custody. Preserve both the original and the staged receipts. An imported project stays held. Mapping held evidence into active native enrollments and starting the corresponding live readers are later cutover work.

## Optional AgentLinkOps outcome handoff

`export-outcomes PROJECT BINDINGS` writes a bounded read-only packet to standard output. Give it a private mode-600 JSON array of reviewed v1 bindings containing `project`, `workspace_id`, `project_id`, `prospect_id`, `campaign_id`, `watch_id`, `contact_id`, `contact_revision`, `association_revision`, and `recipient_sha256`. It exports only exact campaign/recipient events for the selected project and at most 100 bindings and 100 events. Agent-attested native outcomes are excluded by default. Add `--include-agent-attested` only to a consciously reviewed export. The packet contains stable source and idempotency identities, request/revision fields and hashes. Message bodies, raw addresses and mailbox secrets stay local. Ambiguous sends and legacy history do not produce new events. The installed OC-0007 collector still reads the legacy ledgers. A reviewed reader must qualify this packet, exact live revisions and original-effect collection before connecting it to that runtime. Export performs no network request or send.
