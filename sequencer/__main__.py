"""Operator CLI for a private local sequencer database."""
import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

from . import __version__, worklist, doctor, agent_tools, agentlinkops, gmail_setup, handoff, legacy, packets, rehearsal, setup, worker
from .providers import adapter
from .store import Refused, Store, private_file, require


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--version", action="version", version="Outreach CRM " + __version__)
    state_root = Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local" / "state"))
    cli.add_argument("--db", type=Path, default=state_root / "portable-sequencer" / "workspace.sqlite")
    commands = cli.add_subparsers(dest="command", required=True)

    def command(name, *fields):
        sub = commands.add_parser(name)
        for field in fields:
            sub.add_argument(field)
        return sub

    commands.add_parser("demo", help="Open an offline sample campaign")
    command("doctor")
    command("init").add_argument("--workspace")
    command("upgrade")
    wizard = command("setup", "project")
    source = wizard.add_mutually_exclusive_group(required=True)
    source.add_argument("--agent-from", "--native-from", dest="native_from", metavar="ADDRESS",
                        help="Use the mailbox already connected to your agent")
    source.add_argument("--mailbox-profile")
    wizard.add_argument("--mailbox-id", default="mail")
    wizard.add_argument("--provider", choices=["agent", "gmail", "zoho"], help="Optional label for agent-managed mailboxes")
    wizard.add_argument("--daily-cap", type=int, default=5)
    command("stage-packet", "project", "file")
    command("stage-agentlinkops", "project", "file")
    command("read-agentlinkops-handoff", "project", "id")
    find = command("find-agentlinkops-handoffs", "project", "workspace_id", "project_id", "watch_id")
    find.add_argument("--after", default="")
    command("stop-agentlinkops-handoff", "project", "id", "digest")
    command("collect-agentlinkops-outcome", "project", "id", "request_key", "receipt")
    outcomes = command("agentlinkops-outcomes", "project")
    outcomes.add_argument("ids", nargs="+")
    outcomes.add_argument("--include-agent-attested", action="store_true")
    work = command("sequences", "project")
    work.add_argument("--after", default="")
    work.add_argument("--campaign", default="")
    command("review-packet", "project", "id")
    review = command("approve-packet", "project", "id", "digest")
    review.add_argument("--reviewer", required=True)
    command("agent-call", "project", "request")
    command("mcp", "project")
    tick = command("tick", "project")
    tick.add_argument("--execute", action="store_true")
    tick.add_argument("--credential-dir")
    command("rehearse")
    commands.add_parser("preview", aliases=["grok-preview"], help="Read project status offline").add_argument("project")
    command("backup").add_argument("path", type=Path)
    load = command("import-legacy", "snapshot")
    load.add_argument("--backup", required=True)
    command("project", "project")
    command("mailbox", "profile")
    command("bind-mailbox", "project", "mailbox")
    command("campaign", "project", "campaign").add_argument("state", choices=["paused", "active"])
    command("enroll", "project", "campaign", "prospect", "recipient", "mailbox")
    command("stage", "draft")
    command("show", "slot")
    command("attempt", "slot")
    decision = command("decide", "slot", "digest")
    decision.add_argument("decision", choices=["approve", "hold"])
    decision.add_argument("--reviewer", required=True)
    command("suppress", "kind", "value", "reason")
    command("stop", "enrollment", "reason")
    command("disconnect", "mailbox").add_argument("--revoked", action="store_true")
    command("reconnect", "mailbox")
    command("status", "mailbox")
    command("cap", "mailbox").add_argument("daily_cap", type=int)
    command("authorize-gmail", "mailbox", "desktop_client", "credential_dir")
    diagnose = command("diagnose", "mailbox")
    diagnose.add_argument("--credential-dir", required=True)
    collect = command("collect", "mailbox")
    collect.add_argument("--credential-dir", required=True)
    run = command("run", "mailbox")
    run.add_argument("--execute", action="store_true")
    run.add_argument("--credential-dir")
    command("export-outcomes", "project", "bindings").add_argument("--include-agent-attested", action="store_true")
    return cli


def private_json(path):
    private_file(path)
    return json.loads(Path(path).read_bytes())


def connect(profile, args):
    require(profile["mode"] == "direct", "use the email connection in your agent for this mailbox")
    require(profile["state"] == "configured", "mailbox is disconnected or revoked")
    require(args.credential_dir, "credential directory required")
    return adapter(profile, args.credential_dir)


def execute(store, args):
    match args.command:
        case "stage-packet":
            return packets.stage(store, args.project, private_json(args.file))
        case "stage-agentlinkops":
            return agentlinkops.stage(store, args.project, private_json(args.file))
        case "read-agentlinkops-handoff":
            return agentlinkops.readback(store, args.project, args.id)
        case "find-agentlinkops-handoffs":
            return agentlinkops.find_handoffs(store, args.project, args.workspace_id, args.project_id,
                                             args.watch_id, after=args.after)
        case "stop-agentlinkops-handoff":
            return agentlinkops.stop_handoff(store, args.project, args.id, args.digest)
        case "collect-agentlinkops-outcome":
            return agentlinkops.collect_outcome(store, args.project, args.id, args.request_key, private_json(args.receipt))
        case "agentlinkops-outcomes":
            bindings = agentlinkops.selected_bindings(store, args.project, args.ids)
            return handoff.export(store, args.project, bindings, include_agent_attested=args.include_agent_attested)
        case "sequences":
            return worklist.list_sequences(store, args.project, args.after, args.campaign)
        case "review-packet":
            return packets.read(store, args.project, args.id)
        case "approve-packet":
            return packets.approve(store, args.project, args.id, args.digest, args.reviewer)
        case "agent-call":
            if args.request == "-":
                raw = sys.stdin.buffer.read(agent_tools.MAX_LINE + 1)
                require(len(raw) <= agent_tools.MAX_LINE, "tool request exceeds bound")
                request = json.loads(raw)
            else:
                request = private_json(args.request)
            return agent_tools.call(store, args.project, request["tool"], request.get("arguments", {}))
        case "tick":
            store.check_project(args.project)
            return worker.tick(store, args.project, lambda profile: connect(profile, args), execute=args.execute)
        case "preview" | "grok-preview":
            return rehearsal.preview(store, args.project)
        case "backup":
            store.backup(args.path)
        case "import-legacy":
            return legacy.import_snapshot(store, args.snapshot, args.backup)
        case "project":
            store.project(args.project)
        case "mailbox":
            store.mailbox(**private_json(args.profile))
        case "bind-mailbox":
            store.bind_mailbox(args.project, args.mailbox)
        case "campaign":
            store.campaign(args.project, args.campaign, args.state)
        case "enroll":
            enrollment = store.enroll(args.project, args.campaign, args.prospect, args.recipient, args.mailbox)
            return {"enrollment": enrollment}
        case "stage":
            return store.stage(**private_json(args.draft))
        case "show":
            row = store.db.execute(
                """SELECT q.*, v.subject, v.body, m.sender, p.recipient FROM queue q
                   JOIN copy_versions v ON (v.slot, v.digest) = (q.id, q.version)
                   JOIN enrollments e ON e.id = q.enrollment
                   JOIN prospects p ON (p.project, p.id) = (e.project, e.prospect)
                   JOIN mailboxes m ON m.id = e.mailbox WHERE q.id = ?""", (args.slot,),
            ).fetchone()
            require(row is not None, "unknown slot")
            return dict(row)
        case "decide":
            store.decide(args.slot, args.digest, args.decision, args.reviewer)
        case "attempt":
            row = store.db.execute("SELECT * FROM attempts WHERE slot = ?", (args.slot,)).fetchone()
            require(row is not None, "unknown attempt")
            receipts = store.db.execute("SELECT * FROM receipts WHERE slot = ? ORDER BY at, kind",
                                        (args.slot,))
            history = store.db.execute("SELECT * FROM attempt_history WHERE slot = ? ORDER BY id",
                                       (args.slot,))
            return dict(row) | {"receipts": list(map(dict, receipts)), "history": list(map(dict, history))}
        case "suppress":
            store.suppress(args.kind, args.value, args.reason)
        case "stop":
            store.stop(args.enrollment, args.reason)
        case "disconnect":
            store.disconnect(args.mailbox, "revoked" if args.revoked else "disconnected")
        case "reconnect":
            store.reconnect(args.mailbox)
        case "cap":
            store.cap(args.mailbox, args.daily_cap)
        case "status":
            profile = store.profile(args.mailbox)
            profile["settings"] = json.loads(profile["settings"])
            profile["cursor"] = json.loads(profile["cursor"]) if profile["cursor"] else None
            if profile["mode"] == "native":
                profile["capabilities"] = ["agent-draft-handoff", "agent-attested-readback"]
            elif profile["provider"] == "gmail":
                profile["capabilities"] = ["gmail-api", "history", "gmail-thread-id", "sent-readback"]
            else:
                profile["capabilities"] = ["smtp-tls", "imap-readonly", "rfc-message-id", "sent-readback"]
            profile["attempts"] = {
                row["state"]: row["count"] for row in store.db.execute(
                    "SELECT state, count(*) AS count FROM attempts WHERE mailbox = ? GROUP BY state",
                    (args.mailbox,),
                )
            }
            return profile
        case "authorize-gmail":
            gmail_setup.authorize(store.profile(args.mailbox), args.desktop_client, args.credential_dir,
                                  lambda url: print("Open this URL in your browser:\n" + url, file=sys.stderr))
        case "diagnose" | "collect":
            profile = store.profile(args.mailbox)
            provider = connect(profile, args)
            if args.command == "diagnose" and profile["provider"] == "zoho":
                with provider.smtp():
                    pass
            if args.command == "collect":
                observed = worker.collect(store, args.mailbox, provider)
                worker.sync(store, profile, provider)
                return {"observed": observed}
            cursor = json.loads(profile["cursor"]) if profile["cursor"] else None
            provider.scan(cursor)
            return {"authentication": "ok", "mail_read": "ok", "provider": profile["provider"],
                    "submit": "scope_checked" if profile["provider"] == "gmail" else "smtp_auth_checked"}
        case "run":
            return worker.run(store, args.mailbox, lambda profile: connect(profile, args), execute=args.execute)
        case "export-outcomes":
            return handoff.export(store, args.project, private_json(args.bindings),
                                  include_agent_attested=args.include_agent_attested)
    return {"ok": True}


def main():
    args = parser().parse_args()
    try:
        if args.command == "demo":
            import demo
            demo.main()
            return 0
        if args.command == "doctor":
            result = doctor.inspect(args.db)
        elif args.command == "init":
            Store.create(args.db, args.workspace)
            result = {"ok": True}
        elif args.command == "upgrade":
            Store.upgrade(args.db)
            result = {"ok": True}
        elif args.command == "setup":
            profile = (private_json(args.mailbox_profile) if args.mailbox_profile else
                       setup.native_profile(args.mailbox_id, args.native_from, args.provider, args.daily_cap))
            result = setup.configure(args.db, args.project, profile)
        elif args.command == "mcp":
            with Store(args.db) as store:
                agent_tools.serve(store, args.project, sys.stdin.buffer, sys.stdout)
            return 0
        elif args.command == "rehearse":
            result = rehearsal.seed(args.db)
        else:
            with Store(args.db, readonly=args.command in {"preview", "grok-preview", "sequences", "review-packet"}) as store:
                result = execute(store, args)
        print(json.dumps(result, indent=2))
        return 2 if result.get("state") in {"unknown", "hold"} else 0
    except Refused as error:
        print(str(error), file=sys.stderr)
    except sqlite3.IntegrityError:
        print("Operation conflicts with existing state or a required reference is absent.", file=sys.stderr)
    except Exception as error:
        # Provider error payloads and operator file contents may contain secrets or PII.
        print(f"Operation failed ({type(error).__name__}).", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
