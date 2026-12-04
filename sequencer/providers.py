"""Provider transport, mailbox scanning and exact Sent readback."""
import base64
import imaplib
import json
import re
import smtplib
import ssl
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import formatdate
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .store import address, now, private_dir, private_file, require

GMAIL_SEND = "https://www.googleapis.com/auth/gmail.send"
GMAIL_READ = "https://www.googleapis.com/auth/gmail.readonly"
ZOHO_SUFFIXES = {"us": "com", "eu": "eu", "in": "in", "au": "com.au", "jp": "jp", "ca": "zohocloud.ca"}
MAX_SCAN = 250
MAX_MESSAGE = 2_000_000
MESSAGE_ID = re.compile(r"<[^<>\s]+>")
# Match a self-contained request, never a mailing-list footer embedded in prose.
OPT_OUT = re.compile(
    r"(?:not interested[,;.! ]+)?(?:please\s+)?(?:unsubscribe(?: me)?|opt[ -]out|stop|"
    r"stop (?:emailing|contacting) me|remove me(?: from (?:your|the) (?:mailing )?list)?|"
    r"take me off (?:your|the) (?:mailing )?list|do not (?:email|contact) me(?: again)?|"
    r"no me env[ií]en m[aá]s correos)(?:[, ]+please)?[.!\s]*", re.I,
)


class ReplyHTML(HTMLParser):
    """Extract visible reply text and skip quoted or non-visible blocks."""
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = (attrs.get("class") or "").lower().split()
        if tag in {"blockquote", "script", "style", "head", "a"} or any(
            c in {"gmail_quote", "gmail_signature", "yahoo_quoted", "moz-cite-prefix"} for c in classes
        ) or (self.hidden and tag == self.hidden[-1]):
            self.hidden.append(tag)
        if tag in {"br", "p", "div", "li", "blockquote"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.hidden and tag == self.hidden[-1]:
            self.hidden.pop()
        if tag in {"p", "div", "li"}:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def requests_opt_out(message):
    part = message.get_body(preferencelist=("plain", "html"))
    if part is None:
        return False
    text = part.get_content()
    if part.get_content_subtype() == "html":
        parser = ReplyHTML()
        parser.feed(text)
        parser.close()
        text = "".join(parser.parts)
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("-----Original Message-----") or line == "--" or (line.startswith("On ") and line.endswith(" wrote:")):
            break
        if OPT_OUT.fullmatch(line):
            return True
    return False


@dataclass(frozen=True)
class Proof:
    provider_id: str
    thread_id: str | None = None
    at: int | None = None


@dataclass(frozen=True)
class Inbound:
    id: str
    sender: str
    references: tuple
    kind: str
    at: int
    thread_id: str | None = None
    provider_ref: str | None = None


def validate_profile(provider, settings):
    require(type(settings) is dict, "mailbox settings must be an object")
    if provider == "gmail":
        require(set(settings) == {"audience"} and settings["audience"] in {"consumer", "workspace"},
                "Gmail audience must be consumer or workspace")
        return
    require(provider == "zoho", "unknown mail provider")
    require(set(settings) == {"region", "smtp_host", "imap_host", "folders", "sent_folder"},
            "Zoho requires region, TLS hosts, inbound folders and Sent folder")
    require(settings["region"] in ZOHO_SUFFIXES, "unsupported Zoho region")
    region = ZOHO_SUFFIXES[settings["region"]]
    suffix = f"zoho.{region}" if settings["region"] != "ca" else region
    require(settings["smtp_host"] in {f"smtp.{suffix}", f"smtppro.{suffix}"}
            and settings["imap_host"] in {f"imap.{suffix}", f"imappro.{suffix}"},
            "Zoho hosts must match the selected region")
    folders = settings["folders"]
    safe_folder = re.compile(r"[A-Za-z0-9 ._-]{1,120}").fullmatch
    require(isinstance(folders, list) and "INBOX" in folders and 1 <= len(folders) <= 5
            and all(isinstance(f, str) and safe_folder(f) for f in folders)
            and len(set(folders)) == len(folders)
            and isinstance(settings["sent_folder"], str) and safe_folder(settings["sent_folder"])
            and settings["sent_folder"] not in folders, "invalid Zoho folder selection")


def mime(row):
    message = EmailMessage(policy=policy.SMTP)
    message["From"] = row["sender"]
    message["To"] = row["recipient"]
    message["Subject"] = row["subject"]
    message["Date"] = formatdate(localtime=False)
    message["Message-ID"] = row["internet_id"]
    if row["parent"]:
        message["In-Reply-To"] = row["parent"]
        message["References"] = row["parent"]
    message.set_content(row["body"], cte="quoted-printable")
    return message.as_bytes()


def parse(raw):
    require(len(raw) <= MAX_MESSAGE, "mail message exceeds scan bound")
    return BytesParser(policy=policy.default).parsebytes(raw)


def header_address(message, name):
    addresses = getattr(message[name], "addresses", ())
    return addresses[0].addr_spec.lower() if len(addresses) == 1 else ""


def plain_text(message):
    body = message.get_body(preferencelist=("plain",))
    return body.get_content() if body is not None else ""


def inbound(raw, proof, own_address):
    message = parse(raw)
    sender = header_address(message, "From")
    if sender == own_address:
        return None
    refs = MESSAGE_ID.findall(" ".join(str(message[key] or "") for key in ("References", "In-Reply-To")))
    kind = "reply"
    if message.get_content_type() == "multipart/report":
        for part in message.walk():
            if part.get_content_type() != "message/delivery-status":
                continue
            statuses = part.get_payload()
            for status in statuses:
                refs.extend(MESSAGE_ID.findall(str(status["Original-Message-ID"] or "")))
            recipients = {str(status["Final-Recipient"]).partition(";")[2].strip().lower()
                          for status in statuses if status["Action"] in ("failed", "delayed")
                          and status["Final-Recipient"]}
            if len(recipients) == 1:
                sender, = recipients
                kind = "bounce"
        for part in message.walk():
            if part.get_content_type() in ("message/rfc822", "text/rfc822-headers"):
                payload = part.get_payload()
                values = [msg.get("Message-ID", "") for msg in payload] if isinstance(payload, list) else [payload]
                refs.extend(MESSAGE_ID.findall(" ".join(map(str, values))))
    if kind == "reply":
        if str(message["Auto-Submitted"] or "no").lower() != "no":
            kind = "auto_reply"
        elif requests_opt_out(message):
            kind = "opt_out"
    messages = MESSAGE_ID.findall(str(message["Message-ID"] or ""))
    event_id = messages[0] if len(messages) == 1 else proof.provider_id
    return Inbound(event_id, sender, tuple(refs), kind, proof.at, proof.thread_id, proof.provider_id)


def matches_sent(raw, row):
    message = parse(raw)
    body = row["body"]
    if not body.endswith("\n"):
        body += "\n"
    return (str(message["Message-ID"]) == row["internet_id"]
            and header_address(message, "From") == row["sender"]
            and header_address(message, "To") == row["recipient"]
            and message["Cc"] is None and message["Bcc"] is None
            and str(message["Subject"]) == row["subject"]
            and (not row["parent"] or str(message["In-Reply-To"]) == row["parent"])
            and plain_text(message).replace("\r\n", "\n") == body)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request_json(url, data=None, headers=None):
    # Authorization stays on its configured provider host. Sends are never retried.
    request = Request(url, data=data, headers=headers or {})
    try:
        with build_opener(NoRedirect()).open(request, timeout=20) as response:
            payload = response.read(4 * MAX_MESSAGE + 1)
    except HTTPError as error:
        error.close()
        raise ProviderError(error.code) from None
    require(len(payload) <= 4 * MAX_MESSAGE, "provider response exceeds bound")
    return json.loads(payload)


class ProviderError(RuntimeError):
    def __init__(self, status):
        super().__init__(f"mail provider HTTP {status}")
        self.status = status


def b64(raw):
    return base64.urlsafe_b64encode(raw).decode()


def unb64(value):
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


class Gmail:
    api = "https://gmail.googleapis.com/gmail/v1/users/me"

    def __init__(self, profile, secret):
        require(set(secret) == {"client_id", "client_secret", "refresh_token"}, "invalid Gmail credential fields")
        token = request_json(
            "https://oauth2.googleapis.com/token",
            urlencode(secret | {"grant_type": "refresh_token"}).encode(),
            {"Content-Type": "application/x-www-form-urlencoded"},
        )
        require({GMAIL_SEND, GMAIL_READ} == set(token.get("scope", "").split()),
                "Gmail grant must include exactly gmail.send and gmail.readonly")
        self.headers = {"Authorization": "Bearer " + token["access_token"]}
        self.sender = profile["sender"]
        self.identity = self.get("/profile")
        require(address(self.identity["emailAddress"]) == self.sender, "Gmail credential/From mismatch")

    def get(self, path, **params):
        query = "?" + urlencode(params) if params else ""
        return request_json(self.api + path + query, headers=self.headers)

    def get_message(self, resource_id):
        item = self.get("/messages/" + quote(resource_id, safe=""), format="raw")
        require(item["id"] == resource_id, "Gmail response identity mismatch")
        return item, unb64(item["raw"])

    def submit(self, row):
        payload = {"raw": b64(mime(row))}
        if row["parent"]:
            require(row["thread_id"], "Gmail follow-up requires an observed thread ID")
            payload["threadId"] = row["thread_id"]
        result = request_json(self.api + "/messages/send", json.dumps(payload).encode(),
                              self.headers | {"Content-Type": "application/json"})
        require(result.get("id") and result.get("threadId"), "incomplete Gmail acceptance receipt")
        return Proof(result["id"], result["threadId"])

    @staticmethod
    def proof(item):
        return Proof(item["id"], item["threadId"], int(item["internalDate"]) // 1000)

    def sent(self, row):
        resource_id = row["provider_id"]
        if not resource_id:
            result = self.get("/messages", labelIds="SENT",
                              q="rfc822msgid:" + row["internet_id"], maxResults=2)
            matches = result.get("messages", [])
            if len(matches) != 1 or result.get("nextPageToken"):
                return None
            resource_id = matches[0]["id"]
        item, raw = self.get_message(resource_id)
        proof = self.proof(item)
        if ("SENT" in item.get("labelIds", []) and matches_sent(raw, row)
                and (not row["thread_id"] or proof.thread_id == row["thread_id"])
                and (not row["expected_thread"] or proof.thread_id == row["expected_thread"])):
            return proof
        return None

    def scan(self, cursor):
        if cursor is None:
            return self.identity["historyId"], []
        params = {"startHistoryId": cursor, "historyTypes": "messageAdded"}
        ids = set()
        for _ in range(20):
            result = self.get("/history", **params)
            for history in result.get("history", []):
                ids.update(entry["message"]["id"] for entry in history.get("messagesAdded", []))
            require(len(ids) <= MAX_SCAN, "Gmail history exceeds scan bound")
            if not result.get("nextPageToken"):
                break
            params["pageToken"] = result["nextPageToken"]
        else:
            raise ProviderError(413)
        events = []
        for resource_id in sorted(ids):
            item, raw = self.get_message(resource_id)
            if "SENT" not in item.get("labelIds", []):
                event = inbound(raw, self.proof(item), self.sender)
                if event:
                    events.append(event)
        return result["historyId"], events


class Zoho:
    def __init__(self, profile, secret):
        require(set(secret) == {"app_password"} and isinstance(secret["app_password"], str)
                and secret["app_password"].strip(), "invalid Zoho app-password credential")
        self.settings = json.loads(profile["settings"])
        self.sender = profile["sender"]
        self.password = secret["app_password"]

    @contextmanager
    def smtp(self):
        with smtplib.SMTP_SSL(self.settings["smtp_host"], 465,
                              context=ssl.create_default_context(), timeout=20) as client:
            client.login(self.sender, self.password)
            yield client

    @contextmanager
    def imap(self):
        with imaplib.IMAP4_SSL(self.settings["imap_host"], 993,
                              ssl_context=ssl.create_default_context(), timeout=20) as client:
            client.login(self.sender, self.password)
            yield client

    def submit(self, row):
        with self.smtp() as client:
            require(not client.sendmail(self.sender, [row["recipient"]], mime(row)),
                    "Zoho SMTP recipient refused")
        return Proof(row["internet_id"])

    @staticmethod
    def select(client, folder):
        status, _ = client.select('"' + folder + '"', readonly=True)
        require(status == "OK", "Zoho IMAP folder unavailable")
        _, validity = client.response("UIDVALIDITY")
        _, next_uid = client.response("UIDNEXT")
        require(validity and validity[0] and next_uid and next_uid[0],
                "Zoho IMAP folder lacks UID information")
        return int(validity[0]), int(next_uid[0])

    @staticmethod
    def search(client, *args):
        status, result = client.uid("SEARCH", None, *args)
        require(status == "OK" and result and result[0] is not None, "Zoho IMAP search failed")
        return [int(uid) for uid in result[0].split()]

    @staticmethod
    def fetch(client, folder, validity, uid):
        status, response = client.uid("FETCH", str(uid), "(UID INTERNALDATE BODY.PEEK[]<0.2000001>)")
        records = [part for part in response if isinstance(part, tuple)]
        require(status == "OK" and len(records) == 1, "Zoho IMAP message unavailable")
        metadata, raw = records[0]
        require(re.search(rb"\bUID " + str(uid).encode() + rb"\b", metadata)
                and len(raw) <= MAX_MESSAGE, "Zoho IMAP message identity or size invalid")
        stamp = re.search(rb'INTERNALDATE "([^"]+)"', metadata)
        require(stamp is not None, "Zoho IMAP message lacks timestamp")
        at = int(datetime.strptime(stamp[1].decode().strip(), "%d-%b-%Y %H:%M:%S %z").timestamp())
        return raw, Proof(f"{folder}:{validity}:{uid}", at=at)

    def sent(self, row):
        folder = self.settings["sent_folder"]
        with self.imap() as client:
            validity, _ = self.select(client, folder)
            ids = self.search(client, "HEADER", "Message-ID", '"' + row["internet_id"] + '"')
            if len(ids) != 1:
                return None
            raw, proof = self.fetch(client, folder, validity, ids[0])
            return proof if matches_sent(raw, row) else None

    def scan(self, cursor):
        updated = {}
        events = []
        count = 0
        with self.imap() as client:
            for folder in self.settings["folders"]:
                validity, next_uid = self.select(client, folder)
                upper = next_uid - 1
                updated[folder] = [validity, upper]
                if cursor is None:
                    continue
                prior_validity, last = cursor[folder]
                require(validity == prior_validity and upper >= last, "Zoho IMAP cursor invalidated")
                if upper == last:
                    continue
                uids = self.search(client, "UID", f"{last + 1}:{upper}")
                count += len(uids)
                require(count <= MAX_SCAN, "Zoho IMAP inbox exceeds scan bound")
                for uid in uids:
                    require(last < uid <= upper, "Zoho IMAP returned UID outside scan range")
                    raw, proof = self.fetch(client, folder, validity, uid)
                    event = inbound(raw, proof, self.sender)
                    if event:
                        events.append(event)
        return updated, events


def adapter(profile, credential_dir):
    require(profile["mode"] == "direct", "native mailbox is managed by its agent")
    root = Path(credential_dir)
    private_dir(root)
    path = root / (profile["credential_ref"] + ".json")
    private_file(path)
    secret = json.loads(path.read_text())
    require(type(secret) is dict, "invalid credential format")
    return {"gmail": Gmail, "zoho": Zoho}[profile["provider"]](profile, secret)
