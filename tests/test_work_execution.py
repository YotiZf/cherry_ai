"""Verify Work as a loop, with scripted model actions and real temporary files."""
import json
import queue
import shutil
import sys
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core"))
import local_agent_engine as files
import project_tests
import streaming
import worknow
from work_evidence import Evidence, requested_outputs


def run(root, task, actions, *, roots=None, search=None, fetch=None, **options):
    remaining = iter(actions)
    def ask(messages):
        try:
            action = next(remaining)
        except StopIteration:
            raise TimeoutError("provider disconnected")
        return json.dumps(action(messages) if callable(action) else action)
    return worknow.execute(task, roots or {"project":root}, ask, search, fetch, Mock(),
                           root / "backups", not (search or fetch), streaming.CancelToken(),
                           checkpoint=root / "progress.json", **options)


def finish(answer="Done"):
    return dict(tool="finish", answer=answer, changes=[])


def write(name, text="Report"):
    return dict(tool="write", path=name, content=text)


@pytest.mark.parametrize("composer", [False, True])
def test_premature_finish_is_rejected_and_repaired(tmp_path, composer):
    task = "Create report.txt in this folder"
    claim = finish("Saved report.txt")
    answer = run(tmp_path, task, [claim] * 3, composer=composer)
    assert isinstance(answer, worknow.InterruptedResult)
    assert "Missing requested" in answer.answer and not (tmp_path / "report.txt").exists()
    def correct(messages):
        assert "Missing requested" in messages[-1]["content"]
        return write("report.txt")
    result = run(tmp_path, task, [claim, correct, claim], composer=composer)
    assert result.answer == "Saved report.txt" and (tmp_path / "report.txt").read_text() == "Report"
    assert json.loads((tmp_path / "progress.json").read_text())["messages"] == []


def test_explicit_names_not_inputs():
    assert requested_outputs('Read input.txt and create "First Report.txt", next.txt and final.csv.') == {
        "first report.txt", "next.txt", "final.csv"}
    assert not requested_outputs("Don't create report.txt or edit anything.")
    assert not requested_outputs("Create a summary from notes.txt.")
    assert requested_outputs("Update src/module.py") == {"module.py"}


def test_wrong_file_wrong_folder_and_extra_claims(tmp_path):
    desktop = tmp_path / "Desktop"
    desktop.mkdir()
    evidence = Evidence()
    evidence.record("project", "report.txt", "hash")
    assert evidence.missing("Create report.txt and b.txt", "Done", True)
    assert evidence.missing("Create report.txt", "Saved bonus.txt", True)
    assert evidence.missing("Save report.txt on my Desktop", "Done", True,
                            {"project":tmp_path, "desktop":desktop})
    assert evidence.missing("Create report.txt", "Tests passed.", True)


@pytest.mark.parametrize("disappear", [False, True])
def test_file_changed_between_turns_blocks_resume_completion(tmp_path, disappear):
    task = "Create report.txt"
    partial = run(tmp_path, task, [write("report.txt")])
    assert isinstance(partial, worknow.InterruptedResult)
    path = tmp_path / "report.txt"
    if disappear:
        path.unlink()
    else:
        path.write_text("changed outside Cherry")
    result = run(tmp_path, task, [finish()] * 3, resume=True)
    assert isinstance(result, worknow.InterruptedResult) and "missing or changed" in result.answer
    if not disappear:
        assert path.read_text() == "changed outside Cherry"


def test_directions_invalidate_pending_action_and_survive_resume(tmp_path):
    directions = queue.SimpleQueue()
    def change_target(_):
        directions.put("Save new.txt instead")
        return write("old.txt")
    def check_steering(messages):
        assert "Save new.txt instead" in messages[-1]["content"]
        return write("new.txt")
    task = "Create old.txt"
    plan = dict(tool="plan", steps=["Write file", "Review result"])
    result = run(tmp_path, task, [plan, change_target, check_steering, dict(tool="plan", completed=1)],
                 directions=directions)
    assert result.plan["directions"] == ["Save new.txt instead"]
    assert not (tmp_path / "old.txt").exists()
    def mark(messages):
        assert "Unfinished" in messages[-1]["content"] or "remaining plan steps" in messages[-1]["content"]
        return dict(tool="plan", completed=2)
    result = run(tmp_path, task, [finish(), mark, finish("Saved new.txt")], resume=True)
    assert result.answer == "Saved new.txt" and result.plan["completed"] == 2
    assert (tmp_path / "new.txt").read_text() == "Report"


def test_real_docx_and_spreadsheet_exports_reopened(tmp_path):
    actions = [dict(tool="export_document", path="report.docx", content="# Report\nUseful content"),
               dict(tool="export_document", path="data.xlsx", content="a,b\n1,2"), finish()]
    result = run(tmp_path, "Create report.docx and data.xlsx", actions)
    assert result.answer == "Done", result
    assert len(result.receipts) == 2


def test_unreadable_export_fails_verification(tmp_path):
    action = dict(tool="export_document", path="broken.docx", content="Hello")
    def retry(messages):
        assert "Could not reopen" in messages[-1]["content"]
        return finish()
    with patch("work_documents.file_engine.make_docx", side_effect=lambda text, path: path.write_text(text)):
        result = run(tmp_path, "Export broken.docx", [action, retry, finish()])
    assert isinstance(result, worknow.InterruptedResult)
    assert "Missing requested" in result.answer and not result.receipts
    assert not (tmp_path / "broken.docx").exists()


def test_research_rejects_unknown_url_and_preserves_read_source(tmp_path):
    url = "https://example.org/article"
    def correct(messages):
        assert "unsupported citations" in messages[-1]["content"]
        return finish("Answer from " + url)
    result = run(tmp_path, "Search the web for a report",
                 [finish(), dict(tool="search", query="report"), dict(tool="fetch", url=url),
                  finish("Results https://unread.example"), correct],
                 search=lambda q:[{"title":"Article", "url":url}],
                 fetch=lambda address:{"url":address, "content":"Page", "title":"Article"})
    assert result.sources == [dict(url=url, title="Article", kind="page")]
    assert result.answer.endswith(url)


def test_transfer_draft_never_writes_and_single_executor_can_undo(tmp_path):
    original = tmp_path / "source.pdf"
    original.write_bytes(b"sample")
    action = dict(tool="move_file", path=original.name, to_path="archive/out.pdf")
    task = "Move source.pdf to archive/out.pdf"
    approve = Mock(return_value=True)
    _, pending = run(tmp_path, task, [action, finish()], draft=True, approve_launch=approve)
    assert pending and original.exists()
    approve.assert_not_called()
    result = run(tmp_path, task, [action, finish("Moved source.pdf")], approve_launch=approve)
    assert result.answer == "Moved source.pdf" and not original.exists()
    assert len(worknow.summarize_edits(result.receipts)) == 2
    files.undo_changes(result.receipts, tmp_path / "backups")
    assert original.read_bytes() == b"sample" and not (tmp_path / "archive/out.pdf").exists()


def test_declined_move_cannot_be_claimed(tmp_path):
    original = tmp_path / "source.pdf"
    original.write_bytes(b"sample")
    action = dict(tool="move_file", path=original.name, to_path="archive/out.pdf")
    result = run(tmp_path, "Move source.pdf", [action] + [finish("Moved source.pdf")] * 3,
                 approve_launch=Mock(return_value=False))
    assert isinstance(result, worknow.InterruptedResult) and original.exists()


def test_passing_checks_require_positive_runner_counts(tmp_path):
    (tmp_path / "test_empty.py").touch()
    for output, kind in [("1 skipped in 0.1s", project_tests.FailedChecks),
                         ("2 passed in 0.01s", project_tests.PassedChecks)]:
        with patch.object(project_tests, "run_with_dependencies", return_value=("Passed (exit 0).", output)):
            result = project_tests.run_detected_tests(tmp_path, Mock(), streaming.CancelToken())
        assert isinstance(result, kind)
    assert project_tests._has_passing_tests(["node", "--test"], "# pass 2\n# fail 0")
    assert not project_tests._has_passing_tests(["node", "--test"], "# pass 0\n# skipped 2")


@pytest.mark.skipif(not shutil.which("node"), reason="Node unavailable")
def test_javascript_syntax_only(tmp_path):
    path = tmp_path / "app.cjs"
    for body, kind in [("function (", project_tests.FailedChecks),
                       ("throw new Error('never executed')", project_tests.UnverifiedChecks)]:
        path.write_text(body)
        result = project_tests.verify_changes(tmp_path, [{"target":path}], Mock(), streaming.CancelToken())
        assert isinstance(result, kind) and "JavaScript syntax" in result


def test_screen_capture_only_with_approval_and_single_model():
    from plugins.cerry_local_agent import ModelRunner
    from routing import RoutingPolicy
    from PIL import Image
    model = dict(label="Vision", id="vision", provider="ollama")
    ns = dict(get_client=Mock(), work_is_vision=lambda m: True)
    runner = ModelRunner([model], ns, RoutingPolicy(local_only=True), streaming.CancelToken(), Mock())
    with patch("PIL.ImageGrab.grab", return_value=Image.new("RGB", (4, 4))) as grab, patch.object(
            streaming, "run_chat", return_value={"answer":"Visible error message"}) as request:
        assert "error" in runner.inspect_screen("Read the error", lambda _:False)
        grab.assert_not_called()
        answer = runner.inspect_screen("Read the error", lambda _:True)
        assert answer["observation"] == "Visible error message" and "base64" not in str(answer)
        assert request.call_args.args[0] == [model]
        grab.assert_called_once()


def test_chat_steers_only_its_own_work():
    from ai_workspace_voice import App
    app = Mock()
    app.busy = True
    app.chat = app._reply_chat = {"messages":[]}
    app.token = streaming.CancelToken()
    app.token.work_directions = queue.SimpleQueue()
    assert App.steer_work(app, "Use shorter headings")
    assert app.token.work_directions.get_nowait() == "Use shorter headings"
    app.chat = {"messages":[]}
    assert not App.steer_work(app, "Go elsewhere")
    assert app.token.work_directions.empty()


def test_chat_command_checkpoint_preferences_and_undo(tmp_path, monkeypatch):
    import ai_workspace_voice as ui
    import routing
    from plugins import cerry_local_agent as plugin
    monkeypatch.setattr(ui, "DATA_DIR", tmp_path)
    monkeypatch.setattr(plugin.messagebox, "askyesno", Mock(return_value=True))
    app = Mock()
    app.ws.dir = tmp_path
    app.ws.name = "example"
    app.ws.read.return_value = "Use short headings."
    app.use_ws.get.return_value = True
    app.use_workspace_memory.get.return_value = False
    app._undo_running = app.busy = app.convo_active = False
    app.guard_busy.return_value = False
    app.chat = {"id":"here", "title":"New chat", "messages":[]}
    app.settings = {}
    app.policy = routing.RoutingPolicy(local_only=True)
    model = dict(label="Local", provider="ollama", id="local")
    app.selected_model.return_value = model
    app.work_model_var.get.return_value = model["label"]
    agent = plugin.LocalAgent.__new__(plugin.LocalAgent)
    agent.window, agent.app = None, app
    agent.root_var = Mock()
    agent.root_var.get.return_value = str(tmp_path)
    agent.ns = dict(MODELS=[model], DATA_DIR=tmp_path, get_client=Mock(), routing=routing,
                    web_search=Mock(), _make_assistant=ui._make_assistant)
    agent.run_background = lambda status, work, done, **kw: done(work(kw["on_progress"]))
    actions = iter([dict(tool="plan", steps=["Write note", "Check note"]),
                    write("note.txt"), dict(tool="plan", completed=2), finish()])
    def respond(order, messages, *args, **kwargs):
        assert any("Use short headings" in m["content"] for m in messages)
        return {"answer":json.dumps(next(actions))}
    with patch.object(streaming, "run_chat", side_effect=respond):
        agent.execute_chat("Create note.txt")
    execution = app.chat["messages"][-1]["execution"]
    assert execution["plan"]["completed"] == 2 and not execution["stopped"]
    path = tmp_path / "work_tasks" / (execution["task_id"] + ".json")
    assert json.loads(path.read_text())["status"] == "finished"
    assert (tmp_path / "note.txt").exists()
    callbacks = queue.SimpleQueue()
    app.after.side_effect = lambda delay, fn: callbacks.put(fn)
    ui.App.undo_work_changes(app, execution)
    import time
    until = time.monotonic() + 5
    while app._undo_running and time.monotonic() < until:
        time.sleep(.005)
        callbacks.get(timeout=1)()
    assert execution["undone"] and not (tmp_path / "note.txt").exists()
    assert json.loads(path.read_text())["status"] == "undone"
    ui.App.resume_work_task(app)
    app.local_agent.execute_chat.assert_not_called()


def test_delete_decline_keeps_all_files_pending(tmp_path):
    path = tmp_path / "notes.txt"
    path.write_text("before")
    action = dict(tool="finish", changes=[dict(action="delete", path=path.name),
                                          dict(action="write", path="after.txt", content="changed")])
    approve = Mock(return_value=False)
    result = run(tmp_path, "Delete notes.txt", [dict(tool="read", path=path.name), action, finish(), finish()],
                 approve_launch=approve)
    approve.assert_called_once()
    assert isinstance(result, worknow.InterruptedResult)
    assert path.read_text() == "before" and not (tmp_path / "after.txt").exists()


def test_test_claim_after_syntax_only_is_rejected(tmp_path):
    result = run(tmp_path, "Write main.py", [write("main.py", "print(2)")] + [finish("Tests passed.")] * 3)
    assert isinstance(result, worknow.InterruptedResult)
    assert "Python syntax passed" in result and "No passing test run" in result


def test_read_only_direction_stops_pending_and_subsequent_writes(tmp_path):
    directions = queue.SimpleQueue()
    def interrupt(_):
        directions.put("Don't save any files. Just answer here.")
        return write("old.txt")
    result = run(tmp_path, "Create old.txt", [interrupt, write("another.txt"),
                 dict(tool="finish", changes=[dict(action="write", path="old.txt", content="no")]),
                 finish("Here is the text.")], directions=directions)
    assert result.answer == "Here is the text."
    assert not list(tmp_path.glob("*.txt"))


def test_local_text_prompt_expands_on_request_and_keeps_context(tmp_path):
    seen = []
    def ask(messages):
        seen.append(messages[0]["content"])
        if len(seen) == 1:
            return '{"tool":"more_tools"}'
        if len(seen) == 2:
            return json.dumps(write("result.txt"))
        return json.dumps(finish())
    ask.model = {"provider":"ollama"}
    result = worknow.execute("Create result.txt", {"project":tmp_path}, ask, None, None,
                             Mock(), tmp_path / "backups", True, streaming.CancelToken())
    assert result.answer == "Done"
    assert "more_tools" in seen[0] and len(seen[0]) < len(seen[1]) / 3
    assert "export_document" in seen[1] and seen[1] == seen[2]
    from work_capabilities import file_prompt
    assert not file_prompt("Export notes.txt to report.pdf", {})
    assert not file_prompt("Move notes.txt to Desktop", {})


def test_short_qwen_file_actions_use_json_and_leave_analysis_alone():
    from plugins.cerry_local_agent import ModelRunner
    from routing import RoutingPolicy
    from work_capabilities import file_prompt
    model = dict(label="Local", id="qwen3.5:2b", provider="ollama")
    runner = ModelRunner([model], {"get_client":Mock()}, RoutingPolicy(local_only=True),
                         streaming.CancelToken(), Mock())
    prompt = file_prompt("Read source.txt and create result.txt", {"project":None})
    assert "input.txt" not in prompt and not file_prompt("Analyze sales.csv", {})
    with patch.object(runner, "_request", return_value={"answer":"{}"}) as call:
        runner([dict(role="system", content=prompt)])
        assert call.call_args.args[1] == {"reasoning_effort":"none", "response_format":{"type":"json_object"}}
        runner([dict(role="system", content="Analyze these results")])
        assert call.call_args.args[1] == {}


def test_model_echoed_absolute_path_stays_in_approved_folder(tmp_path):
    target = tmp_path / "source.txt"
    target.write_text("before")
    answer = run(tmp_path, "Update source.txt", [dict(tool="read", path=str(target)),
                 write(str(target), "after"), finish()])
    assert answer.answer == "Done" and target.read_text() == "after"
    for outside in [tmp_path.parent / "other.txt", tmp_path / ".." / "other.txt", tmp_path / "key.env"]:
        with pytest.raises(ValueError):
            worknow.task_path(tmp_path, worknow.relative_argument(tmp_path, str(outside)))


@pytest.mark.parametrize("explicit", [False, True])
def test_logical_project_name_is_not_an_extra_directory(tmp_path, explicit):
    task = "Create project/report.txt" if explicit else "Create report.txt"
    actions = iter([write("project/report.txt"), finish()])
    def ask(messages):
        return json.dumps(next(actions))
    ask.model = {"provider":"ollama"}
    result = worknow.execute(task, {"project":tmp_path}, ask, None, None, Mock(),
                             tmp_path / "backups", True, streaming.CancelToken())
    target = tmp_path / "project" / "report.txt" if explicit else tmp_path / "report.txt"
    assert result.answer == "Done" and target.read_text() == "Report"
