# Use Outreach CRM with your email agent

Give this prompt to your agent from the directory containing the `sequencer/` package:

> Use Outreach CRM with the email account I already connected to you. Run the offline demo, confirm the sender address with me, and set up one project on persistent storage. Show me a sample sequence for review. Leave it paused.

## 1. Try it offline

Python 3.10+ and SQLite 3.38+ on a Mac or Linux machine. No Fleet or account is required for the offline example.

```sh
demo_dir="$(mktemp -d)"
python3 -m sequencer --db "$demo_dir/workspace.sqlite" rehearse
python3 -m sequencer --db "$demo_dir/workspace.sqlite" preview grok-rehearsal
```

You should see a private fixture workspace, two due sample drafts, and zero send attempts. Install the same source on your computer, a customer server, or the bot's machine if its storage survives restarts. Keep a single running copy of the database on a local disk. An automated direct worker needs a machine that is available when it should run.

## 2. Choose how mail leaves

**Already connected email to Grok Bot or another agent?** Use that connection. From the checkout on the machine that will keep the database, substitute the From address shown in your mail connection:

```sh
python3 -m sequencer setup my-project --agent-from me@example.com
python3 -m sequencer preview my-project
```

Setup saves the sender address locally. The result names your project, mailbox (`mail` by default), and database path. It does not contact the email provider or ask for a token. The same command works with an agent-managed Outlook, Gmail, Zoho, or other mailbox. Give each additional mailbox its own `--mailbox-id`. Existing setups can continue using `--native-from`.

Choose the next step based on what your agent can actually do:

| Mail access | What to do |
| --- | --- |
| Can create drafts and read Sent and replies | Stage the sequence below. After approval, let the agent prepare the draft in your mailbox. Record delivery from the matching Sent message. |
| Can read mail but cannot draft | Have the agent reserve the reviewed draft and show you its exact text. Create and send it yourself, then have the agent read Sent. |
| Can draft or send but cannot read the required Sent headers | Use the CRM for preparation and review. Keep the original reservation pending until you can verify delivery. Follow-ups depend on that evidence. |
| No mailbox connection yet | Run the offline demo or stage a paused sequence. Connect email in your agent when ready, or use the direct setup below. |

The agent needs shell access on the database host or a connection to the project-scoped MCP server. For a chat-only agent, run the CLI yourself on a computer with persistent storage. See [the agent tools](#4-give-the-agent-tools) for the precise Sent and reply fields.

**Connect directly.** Use a private profile with the settings in the [operator guide](README.md).

```sh
python3 -m sequencer setup my-project --mailbox-profile /private/mailbox.json
python3 -m sequencer tick my-project
```

Follow the provider-specific authorization and `diagnose` steps in the operator guide. Once authorized, locally reviewed and qualified, an operator can use `tick my-project --execute --credential-dir /private/credentials`. It checks replies and Sent and submits at most one due message per configured direct mailbox per call. Schedule that exact command on the machine that owns the DB. Set your scheduler's time zone, windows, logs and alert rules there. The candidate sets a UTC daily cap and respects relative follow-up delay. It does not create a background service or change an existing schedule. For a cloud bot, verify durable disk and access as that execution identity first.

Both paths default to `~/.local/state/portable-sequencer/workspace.sqlite` (or the XDG state directory). Supply `--db /private/path/workspace.sqlite` **before** the command to use another file. To upgrade an earlier candidate DB, stop its writers, make an integrity-checked backup with the previous candidate's `backup` command and run `upgrade` on an offline copy. Check attempt counts and directory ownership before replacing the original. Old direct mailbox and attempt histories remain direct. Set up another project or mailbox by rerunning `setup` with distinct IDs. To share a mailbox deliberately, bind the existing ID with `bind-mailbox PROJECT MAILBOX`. A mailbox already bound to one credential and transport cannot be switched by a packet.

<a id="3-hand-off-a-sequence-from-agentlinkops"></a>

## 3. Stage your first sequence

For a runnable packet and its expected output, follow the [offline sequence walkthrough](../examples/README.md).

Use a prospect and reviewed copy from your own workflow. You can run this entire example with just the repo. Save the example as an owner-only JSON file (mode 600) and substitute your project, mailbox, approved recipient and sender. An MCP agent can pass the same object to `stage_sequence`. AgentLinkOps customers can also [import a Campaigns handoff](#import-from-agentlinkops-campaigns).

```json
{
  "schema": "sequencer-handoff/v1",
  "id": "reviewed-packet-001",
  "project": "my-project",
  "campaign": "editorial-followups",
  "prospect": "selected-local-prospect-id",
  "recipient": "recipient@example.com",
  "mailbox": "mail",
  "sender": "me@example.com",
  "steps": [
    {"subject": "Reviewed subject", "body": "First reviewed message.", "delay_seconds": 0},
    {"subject": "Reviewed subject", "body": "Reviewed follow-up.", "delay_seconds": 259200}
  ]
}
```

The first step's zero delay means due once approved and active. Later steps are due relative to the prior **observed Sent time**. Each sequence has up to ten plain-text steps with the same thread subject. Use the exact effective copy, including any mailbox signature, and follow the provider's permitted-use rules. Staging a new campaign leaves it paused. Keep the same packet ID for exact replay. A changed packet under that ID fails. If revision is needed, use the existing local copy revision controls for the original enrollment and review the new draft. Keep the original episode and source identity.

```sh
python3 -m sequencer stage-packet my-project /private/sequence.json
python3 -m sequencer review-packet my-project reviewed-packet-001
python3 -m sequencer approve-packet my-project reviewed-packet-001 DIGEST --reviewer YOUR_NAME
python3 -m sequencer campaign my-project editorial-followups active
```

The operator performs the last two steps after inspecting the exact proposal and recipient. The agent tool set cannot approve or activate a campaign. An agent with general shell permissions must also be told to leave those commands to the operator. Your project and sequence stay in the local database.

## 4. Give the agent tools

For a client that supports a local stdio MCP server, configure its executable as an absolute Python path, arguments as `-m sequencer --db /private/path/workspace.sqlite mcp my-project`, and working directory as the parent of the package. The server is pinned to that project and creates no network listener. It supports modern discovery and the legacy handshake. If your Grok Bot environment runs shell commands, use the same tools without MCP through `python3 -m sequencer agent-call my-project /private/request.json`. Use a mode-600 request file or pass `-` to read the request from stdin. For example, send `{"tool":"native_due","arguments":{"mailbox":"mail"}}`. Run commands in the selected bot machine's execution environment. Check the actual permissions and connector operations for the account. [MCP stdio transport](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/stdio), [Grok Bot computer and apps](https://docs.x.ai/grok-bot/computer-and-apps)

1. **Find work.** `native_due` takes `mailbox` and optional `after_enrollment`. Inspect `pending` first. When `daily_cap_reached` is true, the mailbox cannot reserve another slot at its current UTC daily cap. Inspect `threads` for new replies and use `next_after` to continue. An eligible slot is advisory until reserved.
2. **Prepare one draft.** Call `prepare_native_draft` with `mailbox` and `slot`. For a follow-up also send `thread_check` with `thread_id`, `parent_provider_id`, actual `checked_at` Unix seconds, and `reply_found: false` only after reading that exact thread within two minutes. If the thread is unreadable or contains a reply, hold and record the observation. Reserve before creating a draft, then create it once. If the connector returns a durable draft ID, call `record_native_draft` with `mailbox`, `slot` and `provider_draft_id`. Ask the user to send it through their agent or provider. Always recheck local holds before offering a pending draft to the user.
3. **Record what happened.** `record_native_sent` takes `mailbox`, `slot` and `evidence`. After a read of the connected mailbox's Sent items, evidence includes `provider_id`, `internet_id` from the Message-ID header, `thread_id`, `sent_at` Unix seconds, `sender`, `recipient`, exact `subject`, plain-text `body`, `sent_match_count` of one, `in_reply_to` (null on the first step), and empty `cc` and `bcc` lists. Use a returned provider ID when the connector exposes it. If the tools cannot recover the headers, count, or exact effective copy, hold. A draft ID or a generic success message cannot complete the send. The customer agent attests the observations it fetched. SQLite checks the claim, identities, exact copy and stable IDs.
4. **Stop on reply.** `record_native_reply` takes `mailbox`, the observed send's `slot` and `evidence` with `provider_id`, `thread_id`, `received_at` Unix seconds, `sender` and `kind` (`reply`, `opt_out` or `auto_reply`). A matching opt-out suppresses the address across the workspace. `pause_sequence` stops future steps for an `enrollment`. A draft already created in another application must be withheld or discarded there. A lost tool response or missing Sent match leaves the original reservation held. Search the existing Drafts and Sent items and collect the same reservation. Never create a replacement draft or send from a different connection to clear the hold.

A good first live walkthrough uses an owned test mailbox and an expected recipient. Prepare one draft, confirm Sent, receive a reply and verify that the next step is blocked. Different agents and provider connections can expose different fields. Until this is verified for the installed connector, use the offline example and fixture tests to exercise the flow. Export through the [optional outcome handoff](README.md#optional-agentlinkops-outcome-handoff). Agent-attested facts require an explicit export opt-in and downstream qualification before hosted submission.

## Import from AgentLinkOps Campaigns

In AgentLinkOps, open an active prospect with a current saved contact and use **Prepare for sequencer**. Enter the exact sender, message, optional follow-up, and destination IDs. Use the same project and mailbox identifiers you set up locally. Move the downloaded file to a private directory and make it owner-only before importing.

```sh
chmod 600 /private/alo-packet.json
python3 -m sequencer stage-agentlinkops agentlinkops /private/alo-packet.json
python3 -m sequencer read-agentlinkops-handoff agentlinkops PACKET_ID
```

The file binds the exact copy to the prospect, contact and association revisions. Local staging saves the original receipt without authorizing a send. An exact replay returns the same packet. A changed checksum or binding fails. If the local outcome is uncertain, read the original packet ID before doing anything again. The checksum detects changes to the bytes of the packet and binding. It is an integrity check, and does not authenticate the sender of the file. Only accept files from the customer’s trusted export or agent.

Review and approve with the ordinary `review-packet` and `approve-packet` commands. A local readback distinguishes a paused or stopped enrollment from a pause with an original draft or send still pending. A draft already in a native email app needs a separate readback there.

When Campaigns supplies a workspace, website and prospect ID, use `find-agentlinkops-handoffs LOCAL_PROJECT WORKSPACE_ID PROJECT_ID WATCH_ID` to locate the exact local records. Stop a matching handoff with `stop-agentlinkops-handoff LOCAL_PROJECT PACKET_ID HANDOFF_SHA256`. The command stops future local admission for that enrollment. A result of `pending_original` still requires checking the original draft or send in the connected provider. This readback can be supplied after disconnection. A revoked mailbox cannot start new work.

```sh
python3 -m sequencer agentlinkops-outcomes agentlinkops PACKET_ID
```

The output contains selected requests for AgentLinkOps' existing `record_outreach_outcome` command. Use the correct authorized AgentLinkOps workspace and retain the same original source and idempotency IDs. Save each response privately and pass it to `collect-agentlinkops-outcome PROJECT PACKET_ID REQUEST_KEY RESPONSE_FILE` to confirm and retain the acknowledgment. Keep a changed-contact disposition or missing response for reconciliation. A supplied publication claim needs independent verification before counting it as a won link. The export performs no upload. Agent-attested native events remain opt-in with `--include-agent-attested`.

## If a sender already runs your campaign

Keep one sender responsible for each live mailbox and campaign. If your current sender owns the schedule, caps, recipient routing, suppression, and exact-message approvals, try this CRM with the offline example or a separate paused project. Binding the same From address here does not import those rules, its Sent history, or its approvals. A local daily cap counts this workspace's reservations; another sender can consume mailbox capacity independently.

Check three things separately before moving live work:

1. **Mailbox access.** Test the same connection the sender uses. For example, a successful SMTP login and read-only access to Sent establish different capabilities. Neither proves delivery. For an agent-managed mailbox, verify access through the agent itself.
2. **Current campaign records.** Count the latest record per prospect ID inside the selected campaign. Edits in an append-only ledger can produce many rows for one prospect. Compare approvals to the exact current sender, recipient, copy and timing.
3. **Send eligibility.** Evaluate the owning sender's window, caps, sender-domain release, recipient routing, stops and unresolved attempts. A missing route is unknown; determine what the current sender actually does with it. Record the routing evidence if that policy requires it. An activation decision and an observed DNS or bounce check are separate facts.

For a cutover, stop the original writers, reconcile provider attempts and mailbox capacity, and verify the replacement against a frozen copy before changing a schedule. See [legacy import and rollback](README.md#frozen-legacy-import-and-rollback).
