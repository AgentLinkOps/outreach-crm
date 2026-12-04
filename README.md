# Outreach CRM

Manage outreach campaigns, review drafts, and record replies in a local SQLite workspace. Give your agent this instruction to try it:

> From the Outreach CRM checkout, run python3 demo.py. Show me the sample campaign, the mailboxes with a draft due, and where the database lives.

The demo uses synthetic records and works offline. It needs macOS or Linux, Python 3.10 or newer, and SQLite 3.38 or newer with JSON functions. Run it again to reopen the same sample workspace.

For your own project, follow [agent setup](sequencer/AGENT-SETUP.md). Choose an existing agent email connection or a direct Gmail or Zoho mailbox. Agents with shell access can use the CLI. Agents with local MCP support can connect over stdio. If your agent runs on a server, keep the workspace on persistent local storage on that server.

AgentLinkOps customers can stage a reviewed Campaigns handoff and return selected outcomes using the [operator guide](sequencer/README.md#optional-agentlinkops-outcome-handoff). The guide also covers migration, backups, message approval and recovery.

For an agent that loads skills, use the [Outreach CRM skill](skills/outreach-crm/SKILL.md). To use the CLI directly, run `python3 -m sequencer --help` from this checkout.

Released under the [Apache License, Version 2.0](LICENSE).
