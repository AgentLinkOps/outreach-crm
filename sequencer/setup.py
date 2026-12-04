"""Prepare a customer-owned database and its first mailbox."""
import json

from .store import Store, address, digest, identifier, require


def configure(path, project, profile):
    project = identifier(project)
    path = path.absolute()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.exists():
        Store.create(path)
    profile = profile.copy()
    profile.setdefault("mode", "direct")
    with Store(path) as store, store.write():
        store.db.execute("INSERT OR IGNORE INTO projects(id) VALUES (?)", (project,))
        store.check_project(project)
        current = store.db.execute("SELECT * FROM mailboxes WHERE id=?", (profile["mailbox"],)).fetchone()
        if profile["mode"] == "native" and profile.get("provider") is None:
            profile["provider"] = current["provider"] if current is not None else "agent"
        if current is None:
            store.mailbox(**profile)
        else:
            require(set(profile) == {"mailbox", "sender", "provider", "settings", "credential_ref", "daily_cap", "mode"}
                    and all(current[k] == profile[k] for k in ("provider", "credential_ref", "mode"))
                    and json.loads(current["settings"]) == profile["settings"]
                    and current["sender"] == address(profile["sender"]),
                    "mailbox ID is already bound to a different connection")
        store.bind_mailbox(project, profile["mailbox"])
    return {"database": str(path), "project": project, "mailbox": profile["mailbox"], "mode": profile["mode"],
            "next": "stage a sequence packet for review"}


def native_profile(mailbox, sender, provider, daily_cap):
    return {"mailbox": mailbox, "sender": sender, "provider": provider, "settings": {},
            "credential_ref": "native-" + digest(mailbox)[:24], "daily_cap": daily_cap, "mode": "native"}
