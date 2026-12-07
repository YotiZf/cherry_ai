import json
import zipfile

import pytest

from email_bridge import prepare_addon
from email_editor import parse_draft


def test_paired_addon_permissions_and_key_survive_repack(tmp_path):
    path, key = prepare_addon(tmp_path)
    assert prepare_addon(tmp_path)[1] == key
    with zipfile.ZipFile(path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert set(manifest["permissions"]) == {"accountsRead", "messagesRead", "compose", "messages.save", "menus", "http://127.0.0.1/*"}
        assert {"message_display_action", "compose_action"} <= manifest.keys()
        assert all(name in archive.namelist() for name in manifest["background"]["scripts"])
        assert all(b".sendMessage(" not in archive.read(name) for name in archive.namelist() if name.endswith(".js"))
        assert key.encode() in archive.read("pair.js")
        assert "messages.sendMessage" not in archive.read("drafts.js").decode()


def test_model_can_supply_only_subject_and_body():
    raw = json.dumps({"action": "send", "to": "invented@example.org", "subject": "Hello", "body": "Hello!"})
    assert parse_draft(raw) == ("Hello", "Hello!")
    with pytest.raises(ValueError):
        parse_draft('{"action":"send"}')

def test_calendar_request_keeps_missing_date_and_named_calendar():
    from thunderbird_tasks import interpret_result, event_file
    request = "In my Personal calendar put an event called Christmas market – Herzel team at 18 o'clock in Berlin."
    raw = json.dumps(dict(action="event", calendar="Personal", title="Christmas market – Herzel team",
                          start="18:00", location="Berlin", date="2026-12-01", date_evidence="18 o'clock"))
    action, fields = interpret_result(raw, request)
    assert action == "event"
    assert fields["date"] == ""
    assert fields["calendar"] == "Personal"
    with pytest.raises(ValueError, match="date"):
        event_file(fields, "test@cherry")
    fields["date"] = "2026-12-04"
    content = event_file(fields, "test@cherry").decode()
    assert "DTSTART:20261204T180000\r\n" in content
    assert "SUMMARY:Christmas market – Herzel team\r\n" in content
    assert "ATTENDEE" not in content


@pytest.mark.parametrize("action", ["answer", "clarify", "draft"])
def test_other_requests_keep_their_action(action):
    from thunderbird_tasks import interpret_result
    data = {"action": action, "text": "Which message?"}
    assert interpret_result(json.dumps(data), "request")[0] == action


def test_reject_unrecognized_action():
    from thunderbird_tasks import interpret_result
    with pytest.raises(ValueError):
        interpret_result('{"action":"send"}', "send this")


def test_event_import_passes_only_a_local_ics_to_thunderbird(monkeypatch, tmp_path):
    import thunderbird_tasks as tasks
    import tempfile
    from pathlib import Path
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(tasks.shutil, "which", lambda name: "thunderbird.exe")
    launched = []
    monkeypatch.setattr(tasks.subprocess, "Popen", launched.append)
    tasks.open_event(dict(title="Review", date="2026-12-03", start="", end="", end_date="", location=""), "test@cherry")
    binary, filename = launched[0]
    assert binary == "thunderbird.exe"
    assert Path(filename).suffix == ".ics"
    assert b"DTSTART;VALUE=DATE:20261203" in Path(filename).read_bytes()

def test_thunderbird_button_authentication_and_model_selection(monkeypatch, tmp_path):
    import hashlib
    import hmac
    import io
    import threading
    import time
    from types import SimpleNamespace
    import routing
    import thunderbird_inbox as inbox
    from email_bridge import pairing_key

    callbacks = []
    handlers = []
    fake_server = SimpleNamespace(serve_forever=lambda: None)
    def server(address, handler):
        handlers.append(handler)
        return fake_server
    monkeypatch.setattr(inbox, "ThreadingHTTPServer", server)
    model = {"label": "Selected model", "provider": "ollama", "id": "test"}
    policy = routing.RoutingPolicy(local_only=True)
    app = SimpleNamespace(after=lambda delay, fn: callbacks.append(fn), selected_model=lambda: model, policy=policy)
    def generate(order, messages, get_client, token, active_policy):
        assert order[0] == model and active_policy.local_only
        assert json.loads(messages[-1]["content"])["body"] == "Guten Tag"
        return {"answer": "Good day"}
    monkeypatch.setattr(inbox.streaming, "run_chat", generate)
    inbox.start(app, tmp_path, [model], None)
    nonce = str(int(time.time() * 1000)) + "-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    body = json.dumps(dict(action="translate", subject="Greeting", body="Guten Tag", instructions="English")).encode()
    key = pairing_key(tmp_path).encode()
    def mac(value):
        return hmac.new(key, value, hashlib.sha256).hexdigest()
    def request(proof):
        handler = object.__new__(handlers[0])
        handler.path = "/ask"
        handler.headers = {"Content-Length": str(len(body)), "X-Cherry-Nonce": nonce, "X-Cherry-Proof": proof}
        handler.rfile = io.BytesIO(body)
        response = []
        handler.reply = lambda status, value, *args: response.append((status, value))
        worker = threading.Thread(target=handler.do_POST, daemon=True)
        worker.start()
        deadline = time.monotonic() + 2
        while worker.is_alive() and time.monotonic() < deadline:
            callbacks.pop(0)()
            worker.join(0.01)
        return response[0]
    proof = mac(b"request:" + nonce.encode() + b":" + body)
    assert request("invalid")[0] == 403
    assert request(proof) == (200, {"text": "Good day"})
    assert request(proof)[0] == 403

def test_command_supports_summary_and_multiple_review_items():
    from thunderbird_inbox import command_result
    from thunderbird_tasks import task_file
    answer = json.dumps({"text": "HR needs the form by Friday.", "items": [
        {"kind": "task", "title": "Return form", "date": "2026-12-04", "date_evidence": "Friday", "start":"16:00"},
        {"kind": "event", "title": "Interview", "date": "2026-12-08", "date_evidence": "Tuesday"}]})
    result = command_result(answer, "Return the form by Friday. Date of interview pending.")
    task, event = result["items"]
    assert result["text"].startswith("HR")
    assert event["date"] == ""
    data = task_file(task, "demo@cherry")
    assert b"BEGIN:VTODO\r\n" in data and b"DUE:20261204T160000" in data
    assert b"VEVENT" not in data and b"ATTENDEE" not in data
    assert command_result('{"text":"Summary","items":[]}', "Summarize")["items"] == []
    with pytest.raises(ValueError):
        command_result('{"text":"","items":[{"kind":"send"}]}', "")


def test_command_tab_assets_and_permissions(tmp_path):
    import re
    from email_bridge import prepare_addon
    package, _ = prepare_addon(tmp_path)
    with zipfile.ZipFile(package) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert "browser_action" in manifest
        for page in ("panel.html", "commands.html"):
            scripts = re.findall(r'<script src="([^"]+)"', archive.read(page).decode())
            assert scripts and all(script in archive.namelist() for script in scripts)

def test_mailbox_lookup_can_request_two_events_without_selected_messages():
    from thunderbird_inbox import command_result
    from thunderbird_tasks import interpret_result
    request = "Find my Ryanair emails and make calendar events for both flights."
    assert interpret_result('{"action":"mailbox"}', request)[0] == "mailbox"
    plan = '{"search":{"term":"Ryanair","scope":"all","send":true}}'
    assert command_result(plan, request, allow_search=True) == {"search":{"term":"Ryanair","scope":"all"}}
    with pytest.raises(ValueError):
        command_result(plan, request, allow_search=False)
    items = [dict(kind="event",title=flight,date=day,date_evidence=day,start="10:00")
             for flight,day in [("FR123", "2026-12-10"), ("FR124", "2026-12-15")]]
    result = command_result(json.dumps(dict(text="Two flight legs found.", items=items)),
                            "FR123 on 2026-12-10 and FR124 on 2026-12-15")
    assert [item["title"] for item in result["items"]] == ["FR123","FR124"]


@pytest.mark.parametrize("engine", ["groq", "gemini"])
def test_translator_blocks_cloud_when_restricted(engine):
    from routing import RoutingPolicy
    from thunderbird_translate import translate
    for policy in (RoutingPolicy(local_only=True), RoutingPolicy(allowed_providers=[])):
        with pytest.raises(ValueError, match="routing blocks"):
            translate({"engine": engine}, policy)


def test_translator_offline_only_passes_text_and_languages(monkeypatch):
    from types import SimpleNamespace
    import thunderbird_translate as bridge
    from routing import RoutingPolicy

    monkeypatch.setattr(bridge.Path, "is_file", lambda self: True)
    def run(args, **kwargs):
        assert json.loads(kwargs["input"]) == ["Guten Morgen", "de", "en", "offline"]
        return SimpleNamespace(returncode=0, stdout='{"text":"Good morning","engine":"Argos"}')
    monkeypatch.setattr(bridge.subprocess, "run", run)
    request = dict(body="Guten Morgen", src="de", dst="en", engine="offline", subject="private")
    assert bridge.translate(request, RoutingPolicy(local_only=True))["text"] == "Good morning"
