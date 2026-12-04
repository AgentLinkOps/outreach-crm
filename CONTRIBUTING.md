# Contributing

Use a fresh checkout and the Python and SQLite versions listed in the README. Run the offline demo and the synthetic regression suite from the repository root:

```sh
python3 demo.py
python3 -m unittest discover -s tests/sequencer -v
```

For a bug report, include your OS, Python and SQLite versions, a minimal sequence of commands, and the expected and observed results. Use fictional mailboxes and records. Keep database files, message bodies, credentials, and provider receipts out of issues and pull requests.

For a change to a command or MCP tool, update its guide and cover the affected behavior with a fixture. Exercise retries and approval or suppression handling when your change touches message state. Use fixture providers for tests.

Keep organization-specific routing labels, campaign limits, schedules, private infrastructure paths, and mailbox addresses in the deployment that owns them. Use fictional records for examples. Document a named provider under its adapter when the implementation actually depends on it.
