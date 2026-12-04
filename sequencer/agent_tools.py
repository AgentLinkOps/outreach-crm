"""Project-scoped agent tools with an offline CLI and a local MCP transport."""
import json

from . import __version__, worklist, agentlinkops, native, packets, rehearsal
from .store import Refused, require

STRING = {"type": "string"}
INTEGER = {"type": "integer"}


def object_schema(properties, optional=()):
    return {"type": "object", "properties": properties, "required": sorted(set(properties) - set(optional)),
            "additionalProperties": False}


THREAD_CHECK = object_schema({"thread_id": STRING, "parent_provider_id": STRING, "checked_at": INTEGER,
                              "reply_found": {"type": "boolean"}})
SENT_PROOF = object_schema({
    key: STRING for key in ("provider_id", "internet_id", "thread_id", "sender", "recipient", "subject", "body")
} | {"sent_at": INTEGER, "sent_match_count": {"type": "integer", "const": 1},
     "in_reply_to": {"type": ["string", "null"]}, "cc": {"type": "array", "maxItems": 0},
     "bcc": {"type": "array", "maxItems": 0}})
REPLY_PROOF = object_schema({"provider_id": STRING, "thread_id": STRING, "received_at": INTEGER,
                             "sender": STRING, "kind": {"type": "string",
                                                        "enum": ["reply", "opt_out", "auto_reply"]}})
TOOLS = {
    "stage_sequence": (
        "Import a sequencer-handoff/v1 packet for exact local review. Never grants approval.",
        {"packet": packets.INPUT_SCHEMA}, (), packets.stage,
    ),
    "stage_agentlinkops_handoff": (
        "Stage a downloaded AgentLinkOps packet and its exact outcome binding for local review.",
        {"envelope": {"type": "object"}}, (), agentlinkops.stage,
    ),
    "read_agentlinkops_handoff": (
        "Read the original local staging receipt by packet ID. This does not report a send.",
        {"packet_id": STRING}, (), agentlinkops.readback,
    ),
    "find_agentlinkops_handoffs": (
        "Find local handoffs for an exact AgentLinkOps workspace, project and prospect.",
        {"workspace_id": STRING, "project_id": STRING, "watch_id": STRING, "after": STRING},
        ("after",), agentlinkops.find_handoffs,
    ),
    "stop_agentlinkops_handoff": (
        "Stop future local admission for one exact handoff and report any outstanding original.",
        {"packet_id": STRING, "handoff_sha256": STRING}, (), agentlinkops.stop_handoff,
    ),
    "list_sequences": (
        "List up to 50 sequences in this project. Review counts, campaign state and observed sends; page with next_after.",
        {"after": STRING, "campaign": STRING}, ("after", "campaign"), worklist.list_sequences,
    ),
    "review_sequence": (
        "Read the original staged packet and its digest for human review. Does not approve it.",
        {"packet_id": STRING}, (), packets.read,
    ),
    "sequence_status": (
        "Read a redacted project summary, including a migration hold.",
        {}, (), rehearsal.preview,
    ),
    "native_due": (
        "Find the next native draft and any original reservations needing Sent readback.",
        {"mailbox": STRING, "after_enrollment": STRING}, ("after_enrollment",), native.due,
    ),
    "prepare_native_draft": (
        "Reserve one approved slot for one draft. Subsequent calls cannot create another draft.",
        {"mailbox": STRING, "slot": STRING, "thread_check": THREAD_CHECK}, ("thread_check",), native.claim,
    ),
    "record_native_draft": (
        "Remember an existing provider draft ID for later recovery.",
        {"mailbox": STRING, "slot": STRING, "provider_draft_id": STRING}, (), native.draft,
    ),
    "record_native_sent": (
        "Submit one exact Sent match read from your connected mailbox, never a draft or a success guess.",
        {"mailbox": STRING, "slot": STRING, "evidence": SENT_PROOF}, (), native.sent,
    ),
    "record_native_reply": (
        "Record a reply or opt-out from the enrolled contact in the verified conversation.",
        {"mailbox": STRING, "slot": STRING, "evidence": REPLY_PROOF}, (), native.reply,
    ),
    "pause_sequence": (
        "Stop further sends for a single enrollment in this project.",
        {"enrollment": STRING}, (), native.pause,
    ),
}


def list_tools():
    return [{"name": name, "description": description,
             "inputSchema": object_schema(fields, optional)}
            for name, (description, fields, optional, _) in TOOLS.items()]


def call(store, project, name, arguments):
    require(isinstance(name, str) and name in TOOLS and type(arguments) is dict, "unknown tool or invalid arguments")
    _, fields, optional, fn = TOOLS[name]
    require(set(fields) - set(optional) <= set(arguments) <= set(fields), "invalid tool argument names")
    for key, value in arguments.items():
        expected = fields[key]["type"]
        require(isinstance(value, str if expected == "string" else dict),
                "invalid tool argument type")
    return fn(store, project, **arguments)


LEGACY = {"2025-11-25", "2025-06-18", "2025-03-26"}
MODERN = "2026-07-28"
VERSION_KEY = "io.modelcontextprotocol/protocolVersion"
SERVER = {"serverInfo": {"name": "portable-sequencer", "version": __version__},
          "capabilities": {"tools": {}}}
MAX_LINE = 2_000_000


def serve(store, project, source, sink):
    """Local newline-delimited JSON-RPC. No network listener or credential access."""
    store.check_project(project)
    lifecycle = "new"
    while raw := source.readline(MAX_LINE + 1):
        if len(raw) > MAX_LINE or not raw.endswith(b"\n"):
            return
        request_id = None
        try:
            req = json.loads(raw)
            if type(req) is not dict or req.get("jsonrpc") != "2.0" or not isinstance(req.get("method"), str):
                response = error(-32600, "Invalid Request")
            elif "id" not in req:
                if req["method"] == "notifications/initialized" and lifecycle == "negotiated":
                    lifecycle = "ready"
                continue
            else:
                request_id = req["id"]
                if type(request_id) not in {str, int}:
                    request_id = None
                    response = error(-32600, "Invalid Request")
                else:
                    response = dispatch(store, project, req, lifecycle == "ready")
                    if req["method"] == "initialize" and "result" in response:
                        lifecycle = "negotiated"
        except (UnicodeDecodeError, json.JSONDecodeError):
            response = error(-32700, "Parse error")
        sink.write(json.dumps({"jsonrpc": "2.0", "id": request_id} | response, allow_nan=False) + "\n")
        sink.flush()


def error(code, message):
    return {"error": {"code": code, "message": message}}


def dispatch(store, project, req, initialized):
    method = req["method"]
    params = req.get("params", {})
    if type(params) is not dict:
        return error(-32602, "Invalid params")
    meta = params.get("_meta", {})
    if type(meta) is not dict:
        return error(-32602, "Invalid request metadata")
    modern = meta.get(VERSION_KEY) == MODERN
    if VERSION_KEY in meta and not modern:
        return {"error": {"code": -32022, "message": "Unsupported protocol version",
                          "data": {"supported": [MODERN, *sorted(LEGACY)], "requested": meta[VERSION_KEY]}}}
    result_type = {"resultType": "complete"} if modern else {}
    if method == "initialize":
        version = params.get("protocolVersion")
        return {"result": SERVER | {"protocolVersion": version if isinstance(version, str) and version in LEGACY
                                     else "2025-11-25"}}
    if method == "server/discover":
        return {"result": {"resultType": "complete", "supportedVersions": [MODERN, *sorted(LEGACY)],
                           "capabilities": SERVER["capabilities"],
                           "_meta": {"io.modelcontextprotocol/serverInfo": SERVER["serverInfo"]}}}
    if method == "ping":
        return {"result": result_type}
    if not initialized and not modern:
        return error(-32000, "Initialize the tool session first")
    if method == "tools/list":
        return {"result": result_type | {"tools": list_tools()}}
    if method == "tools/call":
        try:
            result = call(store, project, params.get("name"), params.get("arguments", {}))
            return {"result": result_type | {"content": [{"type": "text", "text": json.dumps(result)}]}}
        except Refused as exc:
            message = str(exc)
        except Exception:
            message = "Operation refused. Inspect local inputs and original state."
        return {"result": result_type | {"isError": True, "content": [{"type": "text", "text": message}]}}
    return error(-32601, "Method not found")
