# Review your first sequence

This exercise uses fictional addresses and a temporary workspace. You can try it before connecting any mailbox.

If you downloaded the single-file CLI, run these two commands from the folder containing `outreach-crm.pyz`. Then use the walkthrough below, replacing `./outreach-crm` with `python3 outreach-crm.pyz` and `examples/first-sequence.json` with `first-sequence.json`. The exercise runs offline once you have the sample.

```sh
curl -fLO https://raw.githubusercontent.com/AgentLinkOps/outreach-crm/v0.4.0/examples/first-sequence.json
python3 outreach-crm.pyz --version
```

From a source checkout, run:

```sh
sample_dir="$(mktemp -d)"
db="$sample_dir/sample.sqlite"
./outreach-crm --db "$db" doctor
./outreach-crm --db "$db" setup sample --agent-from operator@example.invalid
install -m 600 examples/first-sequence.json "$sample_dir/sequence.json"
./outreach-crm --db "$db" stage-packet sample "$sample_dir/sequence.json"
./outreach-crm --db "$db" sequences sample --campaign introductions
./outreach-crm --db "$db" review-packet sample first-review
```

The inventory should show one paused campaign sequence with two steps needing review and zero observed sends. The last command displays the original sender, recipient, exact copy, timing, and packet digest. If you lost the staging response, the inventory returns the packet ID. Repeating the same stage command returns the existing receipt.

For a real project, use a persistent database and the sender address from your agent’s connection. Follow the [agent guide](../sequencer/AGENT-SETUP.md) to review, approve, and check mailbox evidence. For a portfolio of clients, run the inventory separately for each project. Page through large results with `--after` followed by the returned `next_after` value.
