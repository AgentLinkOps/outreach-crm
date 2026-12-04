"""Open an isolated offline sample campaign without touching a customer workspace."""
import json
import os
from pathlib import Path

from sequencer.rehearsal import PROJECT, preview, seed
from sequencer.store import Store


def main():
    os.umask(0o077)
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    directory = state / "outreach-crm-demo"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Use a fresh synthetic fixture after approvals gained schedule binding.
    database = directory / "sample-v2.sqlite"
    if database.exists():
        with Store(database, readonly=True) as store:
            result = preview(store, PROJECT)
    else:
        result = seed(database)
    print(json.dumps({"database": str(database), "campaign": "example", **result}, indent=2))


if __name__ == "__main__":
    main()
