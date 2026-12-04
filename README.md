# Outreach CRM

Outreach CRM helps you and your AI agent keep track of who you’re emailing, what you’ve sent, and who needs a follow-up. It combines a contact tracker with an email sequencer. You can plan an introduction and a follow-up together, then review the wording and timing of each email before approving it.

## Try it with your agent

Paste this into an agent that can run commands on a Mac or Linux machine. You can try the sample before connecting your email.

> Open https://github.com/AgentLinkOps/outreach-crm and follow “Download and try it” on the machine where my data should live. Check the Python and SQLite requirements, then run the offline demo with the sample contacts. Tell me which mailboxes have a draft due and where you saved the data. Then walk me through the two-message example so I can see exactly what I would be approving. Keep this offline and send nothing.

In the demo, you should see two sample mailboxes with one draft due in each. In the walkthrough, you’ll see an opening email and a follow-up for one fictional contact. Both are waiting for review.

## Download and try it

On a Mac or Linux machine with Python 3.10+ and SQLite 3.38+ with JSON support, paste this into a terminal. It downloads the CLI into the current directory and opens a fictional campaign. You can use it without a GitHub account, Git, npm, or administrator access.

```sh
curl -fL https://github.com/AgentLinkOps/outreach-crm/releases/latest/download/outreach-crm.pyz -o outreach-crm.pyz && python3 outreach-crm.pyz demo
```

You can also [download the CLI](https://github.com/AgentLinkOps/outreach-crm/releases/latest/download/outreach-crm.pyz) and run `python3 outreach-crm.pyz demo` from the download directory. Run `python3 outreach-crm.pyz doctor` to check the runtime before setting up a real project. For an agent with chat-only access, run the command on your own computer or give the agent access to a machine with a terminal and persistent storage.

## What you can do

- **Keep track of conversations.** Group contacts by project and campaign. Ask your agent which messages are awaiting review and which have a confirmed send.
- **Plan follow-ups.** Choose when the next email is due. The sequencer checks that the previous email was sent before a follow-up can go out.
- **Handle replies and opt-outs.** A recorded reply pauses that contact’s sequence for review. A recorded opt-out blocks further outreach to the address across your workspace.
- **Work with your mailbox.** Use an email connection your agent already has, or connect Gmail or Zoho Mail directly. A draft-only connection lets you prepare messages for manual sending.
- **Keep your records on your machine.** Your campaigns live in a local database on the computer or server you choose.

## Start your first campaign

Give your agent the project name, the sender address you want to use, and the draft you want to review. For example:

> Set up a project called partner-introductions. Use the mailbox already connected to my agent if it supports this workflow. Tell me what you can draft, send, and read with that connection. Ask me for one contact, my opening email, and when I want to follow up. Show me the recipient, wording, and timing before I approve anything.

If you already use AgentLinkOps Campaigns, your agent can [bring a selected campaign into the CRM](sequencer/AGENT-SETUP.md#import-from-agentlinkops-campaigns).

## For agents and technical operators

Start with the [CRM skill](skills/outreach-crm/SKILL.md) for the agent’s workflow or the [setup guide](sequencer/AGENT-SETUP.md) for mailbox permissions, persistent storage, and CLI or MCP access. The [operator reference](sequencer/README.md) covers direct Gmail and Zoho connections, send limits, and recovery.

To run the offline demo yourself, use macOS or Linux with Python 3.10+ and SQLite 3.38+ with JSON support.

```sh
git clone https://github.com/AgentLinkOps/outreach-crm.git
cd outreach-crm
python3 demo.py
```

Follow the [two-message walkthrough](examples/README.md) to inspect a sequence. Run `./outreach-crm doctor` to check your local environment or `./outreach-crm --help` for all commands.

## Help and contributions

[Report a reproducible issue](https://github.com/AgentLinkOps/outreach-crm/issues) with the command, expected result, and actual result using fictional records. See [contributing](CONTRIBUTING.md) for local checks and [releases](https://github.com/AgentLinkOps/outreach-crm/releases) for tagged versions.

[Apache License, Version 2.0](LICENSE)
