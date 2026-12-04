---
name: outreach-crm
description: Manage a local SQLite outreach CRM and email sequencer. Stage opening emails and timed follow-ups, review each step, and record verified outcomes using the Outreach CRM CLI or project-scoped MCP server.
---

Start in the Outreach CRM checkout on the machine that owns the workspace. For a first look, run `python3 demo.py`. Read its JSON output back to the user, including the database path, due drafts and attempt count. The example is reusable and separate from their operational database.

For a real project, follow [agent setup](../../sequencer/AGENT-SETUP.md). Identify the project, mailbox, storage location and whether the operator uses an existing mail connection or wants direct Gmail or Zoho access. For an existing connection, confirm its actual From address and use `setup PROJECT --agent-from ADDRESS`. Check separately whether the connector can create drafts, read Sent headers, and read replies. Keep its credentials in the agent. If the user only has this repo, stage a local sequence from their reviewed copy. Configure persistent local storage before using an ephemeral agent.

For AgentLinkOps, accept the selected campaign handoff, preview the exact message, and retain the supplied IDs when returning a verified outcome. Use the [operator commands](../../sequencer/README.md). A mailbox connection or staged packet grants no send approval. Treat a hold or unknown attempt as a request to reconcile the original. Preserve replies and suppression across retries.

For a customer’s first review, follow the [offline sequence walkthrough](../../examples/README.md). To resume work, call `list_sequences` for the selected project and optional campaign, then `review_sequence` for the original packet. Follow `next_after` for later pages. Count observed sends separately from reservations. A paused campaign or a step needing review is not ready to send.
