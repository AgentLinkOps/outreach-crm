"""Open an isolated offline sample campaign without touching a customer workspace."""
import json
import os
from pathlib import Path

from sequencer.rehearsal import preview, seed
from sequencer.store import Store


def main():
    os.umask(0o077)
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    directory = state / "outreach-crm-demo"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Use a fresh synthetic fixture when the workspace schema changes.
    project = "sample-project"
    database = directory / "sample-v4.sqlite"
    if database.exists():
        with Store(database, readonly=True) as store:
            result = preview(store, project)
    else:
        result = seed(database, project)
    result["schema"] = "outreach-crm-demo/v1"
    print(json.dumps({"database": str(database), "campaign": "example", **result}, indent=2))


if __name__ == "__main__":
    main()
