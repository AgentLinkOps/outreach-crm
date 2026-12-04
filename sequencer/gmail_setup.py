"""Obtain an operator-owned Desktop OAuth grant with a loopback callback."""
import base64
import hashlib
import json
import secrets
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from .providers import GMAIL_READ, GMAIL_SEND, Gmail, request_json
from .store import new_file, private_file, require


def authorize(profile, client_path, credential_dir, show_url):
    require(profile["provider"] == "gmail" and profile["mode"] == "direct"
            and profile["state"] == "configured", "Gmail setup requires a configured direct mailbox")
    private_file(client_path)
    config = json.loads(Path(client_path).read_bytes())["installed"]
    client = {key: config[key] for key in ("client_id", "client_secret")}
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    response = {}

    class Callback(BaseHTTPRequestHandler):
        timeout = 2

        def log_message(self, *args):
            pass  # The callback URL contains a single-use code.

        def do_GET(self):
            query = urlsplit(self.path)
            values = parse_qs(query.query)
            received = values.get("state", [""])[0]
            if query.path != "/oauth" or not secrets.compare_digest(received, state):
                self.send_error(400, "Invalid OAuth callback")
                return
            response.update(values)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b"Callback received. Return to the sequencer terminal.")

    target = Path(credential_dir) / (profile["credential_ref"] + ".json")
    with new_file(target), HTTPServer(("127.0.0.1", 0), Callback) as server:
        redirect = f"http://127.0.0.1:{server.server_port}/oauth"
        params = {
            "client_id": client["client_id"], "redirect_uri": redirect, "response_type": "code",
            "scope": f"{GMAIL_SEND} {GMAIL_READ}", "access_type": "offline", "prompt": "consent",
            "login_hint": profile["sender"], "state": state, "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        show_url("https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(params))
        deadline = time.monotonic() + 180
        server.timeout = 2
        while not response and time.monotonic() < deadline:
            server.handle_request()
        require(len(response.get("code", [])) == 1 and "error" not in response,
                "Gmail authorization timed out or access was refused")
        token = request_json(
            "https://oauth2.googleapis.com/token",
            urlencode(client | {"grant_type": "authorization_code", "code": response["code"][0],
                                 "redirect_uri": redirect, "code_verifier": verifier}).encode(),
            {"Content-Type": "application/x-www-form-urlencoded"},
        )
        require(set(token.get("scope", "").split()) == {GMAIL_SEND, GMAIL_READ}
                and token.get("refresh_token"), "required Gmail offline scopes were not granted")
        secret = client | {"refresh_token": token["refresh_token"]}
        Gmail(profile, secret)
        target.write_text(json.dumps(secret) + "\n")
