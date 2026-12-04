# Outreach CRM

Outreach CRM is a local SQLite outreach CRM and email sequencer for agents. Track contacts and campaigns, stage an opening email and timed follow-ups, and review the exact copy and timing of each step before approving it.

When a follow-up comes due, the sequencer checks for evidence that the previous email was sent. A recorded reply holds the sequence, and a recorded opt-out blocks further outreach to that address. Use your agent’s existing mailbox connection or run the direct Gmail or Zoho worker.

Run it from a terminal, give your agent the [CRM skill](skills/outreach-crm/SKILL.md), or connect an MCP client. One workspace can hold multiple projects and mailboxes.

## Try a sample campaign

On macOS or Linux, use Python 3.10+ with SQLite 3.38+ and JSON support. The demo uses the Python standard library and works offline after download.

```sh
git clone https://github.com/AgentLinkOps/outreach-crm.git
cd outreach-crm
python3 demo.py
```

Or give your agent the repository URL and ask: **“Run the offline demo, show me which mailboxes have a draft due, and tell me where the data lives.”**

You should see campaign `example`, a Gmail and a Zoho mailbox each with `due_draft: true`, and `attempt_count: 0`. The output includes the database path. Run the demo again to reopen the same sample.

To use this checkout from another directory, symlink its executable into a directory on your PATH. For example, after creating `~/.local/bin`, run `ln -s "$PWD/outreach-crm" "$HOME/.local/bin/outreach-crm"` from the checkout. Run `outreach-crm --help` to verify the installation.

## Review a campaign before connecting email

[Try the two-message walkthrough](examples/README.md) to stage a fictional sequence, find it again by campaign, and inspect the exact draft before approval. A shell agent uses `sequences PROJECT`; an MCP agent uses `list_sequences` and `review_sequence`. Run `./outreach-crm doctor` to check the Python runtime and selected workspace offline.

## Set up a real project

- **Already connected email to your agent?** [Bind its sender address](sequencer/AGENT-SETUP.md#2-choose-how-mail-leaves). Use your existing mail connection and this repo on its own. The guide covers full mailbox access, read-only access, and draft-only connections.
- **Connecting a mailbox directly?** Follow the [Gmail](sequencer/README.md#gmail-and-google-workspace) or [Zoho](sequencer/README.md#zoho-mail) instructions. Preview due work before approving a specific message.
- **Using AgentLinkOps Campaigns?** [Import a selected campaign handoff](sequencer/AGENT-SETUP.md#import-from-agentlinkops-campaigns) and return verified outcomes with the original record IDs.
- **Connecting a shell or MCP agent?** [Configure the project-scoped tools](sequencer/AGENT-SETUP.md#4-give-the-agent-tools). Run `python3 -m sequencer --help` for the CLI reference.

Use persistent local storage on the machine that owns the database. The demo and operational workspace use separate files. For an existing installation, follow the [backup and recovery guide](sequencer/README.md#reservation-and-recovery) before upgrading or importing data.

## Help and contributions

[Report a reproducible issue](https://github.com/AgentLinkOps/outreach-crm/issues) with the command, expected result, and actual result using fictional records. See [contributing](CONTRIBUTING.md) for local checks and [releases](https://github.com/AgentLinkOps/outreach-crm/releases) for tagged versions.

[Apache License, Version 2.0](LICENSE)
