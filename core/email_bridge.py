"""Single-use, authenticated handoff to the matching Thunderbird add-on."""
import hashlib
import hmac
import json
import os
import re
import secrets
import tempfile
import time
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "thunderbird"
PORT = 48273


def pairing_key(directory):
    directory.mkdir(parents=True, exist_ok=True)
    keyfile = directory / "pair.key"
    try:
        with keyfile.open("x", encoding="ascii") as handle:
            handle.write(secrets.token_hex(32))
    except FileExistsError:
        pass
    key = keyfile.read_text(encoding="ascii")
    if not re.fullmatch(r"[a-f0-9]{64}", key):
        raise ValueError("Invalid Cherry Drafts pairing key.")
    return key


def prepare_addon(directory):
    key = pairing_key(directory)
    target = directory / "Cherry-Drafts.xpi"
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as handle:
        temp = Path(handle.name)
    try:
        with zipfile.ZipFile(temp, "w", zipfile.ZIP_DEFLATED) as archive:
            for name in ("manifest.json", "drafts.js", "actions.js", "panel.html", "panel.js",
                         "client.js", "commands.html", "commands.js"):
                archive.write(SOURCE / name, name)
            archive.writestr("pair.js", "const CHERRY_PAIR_KEY = " + json.dumps(key) + ";")
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)
    return target, key


def save_draft(draft, key, *, port=PORT, timeout=30):
    return handoff({k: draft[k] for k in ("to", "subject", "body")}, key, "", port, timeout)


def open_mailbox_command(request, key):
    return handoff({"command": request}, key, "/mailbox", PORT, 30)


def read_mail(directory, term, since, until, token):
    return handoff({"term": term, "since": since, "until": until},
                   pairing_key(directory), "/read-mail", PORT, 55, token)


def handoff(data, key, prefix, port, timeout, token=None):
    request_id = secrets.token_hex(16)
    payload = json.dumps(data)
    claimed = False
    result = ""
    messages = None

    def sign(value):
        return hmac.new(key.encode(), value.encode(), hashlib.sha256).hexdigest()

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(2)

        def log_message(self, *args):
            pass

        def reply(self, status, value="", proof=None):
            data = value.encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            if proof:
                self.send_header("X-Cherry-Proof", proof)
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == prefix + "/challenge" and not claimed:
                self.reply(200, request_id)
            else:
                self.reply(404)

        def do_POST(self):
            nonlocal claimed, result, messages
            proof = self.headers.get("X-Cherry-Proof", "")
            match = re.fullmatch(prefix + r"/claim/([a-f0-9-]{36})", self.path)
            if match and not claimed:
                nonce = match[1]
                if hmac.compare_digest(sign(f"claim:{request_id}:{nonce}"), proof):
                    claimed = True
                    self.reply(200, payload, sign(nonce + ":" + payload))
                    return
            action = self.path.removeprefix(prefix + "/")
            if claimed and prefix == "/read-mail" and action == "result":
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if not 0 < size <= 100000:
                        raise ValueError()
                    body = self.rfile.read(size).decode("utf-8")
                    if not hmac.compare_digest(sign("result:" + request_id + ":" + body), proof):
                        return self.reply(403, "")
                    messages = json.loads(body)
                except (ValueError, OSError):
                    return self.reply(400, "")
                result = "received"
                return self.reply(200, "")
            if claimed and action in ("saved", "failed") and hmac.compare_digest(sign(action + ":" + request_id), proof):
                result = action
                self.reply(200)
                return
            self.reply(403)

    with HTTPServer(("127.0.0.1", port), Handler) as server:
        server.timeout = 0.4
        deadline = time.monotonic() + timeout
        while not result and time.monotonic() < deadline and not (token and token.is_set()):
            server.handle_request()
    if prefix == "/read-mail":
        if result == "received":
            return messages
        if token and token.is_set():
            raise RuntimeError("Thunderbird search cancelled.")
        raise RuntimeError("Thunderbird did not return results. Keep it open with Cherry for Thunderbird 4.6 or later installed.")
    if result == "saved":
        return
    if prefix:
        raise RuntimeError("Could not confirm opening the mailbox command. Open Thunderbird with Cherry add-on version 4 or later and check the Cherry commands tab.")
    if result == "failed":
        raise RuntimeError("Thunderbird could not save the draft. Check your default account and Drafts folder.")
    if claimed:
        raise RuntimeError("Confirmation was lost. Check Thunderbird Drafts before trying again.")
    raise RuntimeError("No matching add-on connected. Open Thunderbird and install the paired Cherry Drafts add-on.")
