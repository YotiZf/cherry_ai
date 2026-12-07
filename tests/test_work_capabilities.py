import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core"))
import streaming
import worknow
from work_capabilities import check_model, load_progress, parse_action, protocol_options


def test_native_tool_arguments_are_assembled():
    def chunk(name=None, arguments=None):
        function = SimpleNamespace(name=name, arguments=arguments)
        delta = SimpleNamespace(content=None, tool_calls=[SimpleNamespace(index=0, function=function)])
        return SimpleNamespace(choices=[SimpleNamespace(delta=delta)])
    stream = Mock()
    stream.__iter__ = Mock(return_value=iter([
        chunk("cherry_action", '{"tool":"'),
        chunk(arguments='read","path":"file.py"}')]))
    client = Mock()
    client.chat.completions.create.return_value = stream
    answer, _ = streaming.stream_completion(client, "test", [], streaming.CancelToken(), **protocol_options("native"))
    assert parse_action(answer) == {"tool": "read", "path": "file.py"}
    stream.close.assert_called_once()


def test_capability_check_executes_isolated_read_write():
    def respond(messages):
        if len(messages) == 2:
            return '{"tool":"read","path":"source.txt"}'
        last = messages[-1]["content"]
        if "test_status" in last:
            return '{"tool":"finish","answer":"FAIL"}'
        if "saved" in last:
            return '{"tool":"finish","answer":"Done"}'
        content = next(json.loads(m["content"].removeprefix("Tool result: "))["content"]
                       for m in messages if m["content"].startswith('Tool result: {"content"'))
        return json.dumps(dict(tool="write", path="copy.txt", content=content))
    result = check_model(respond, streaming.CancelToken(), Mock())
    assert all(result.values())


def test_checkpoint_resume_rereads_files_and_preserves_receipts(tmp_path):
    root = tmp_path.resolve()
    checkpoint = root / "progress.json"
    actions = iter(['{"tool":"write","path":"saved.txt","content":"first"}'])
    def interrupted(_):
        try:
            return next(actions)
        except StopIteration:
            raise TimeoutError("connection lost")
    worknow.execute("Do task", {"project": root}, interrupted, None, None, Mock(), root / "backup",
                    True, streaming.CancelToken(), composer=True, checkpoint=checkpoint)
    saved = load_progress(checkpoint, "Do task", {"project": root})
    assert saved["status"] == "interrupted"
    assert (root / "saved.txt").read_text() == "first"
    with pytest.raises(ValueError):
        load_progress(checkpoint, "Different task", {"project": root})
    def resumed(messages):
        assert any("Resume the unfinished task" in m["content"] for m in messages)
        return '{"tool":"finish","answer":"Finished after inspecting saved state"}'
    answer = worknow.execute("Do task", {"project": root}, resumed, None, None, Mock(), root / "backup",
                             True, streaming.CancelToken(), composer=True, checkpoint=checkpoint, resume=True)
    assert "Saved" in answer and "Finished after" in answer
    assert load_progress(checkpoint, "Do task", {"project": root})["status"] == "finished"


def test_work_uses_only_the_tested_protocol():
    from plugins.cerry_local_agent import ModelRunner
    from routing import RoutingPolicy
    from work_capabilities import model_key
    model = {"label": "Model", "provider": "test", "id": "test"}
    ns = {"get_client": Mock(), "work_capabilities": {model_key(model): {"protocol": "native"}}}
    runner = ModelRunner([model], ns, RoutingPolicy(), streaming.CancelToken(), Mock())
    with patch.object(streaming, "run_chat", return_value={"answer": '{"tool":"finish","answer":"done"}'}) as call:
        runner([])
    assert call.call_args.kwargs["tools"] == protocol_options("native")["tools"]


def run_work(root, actions, **kwargs):
    steps = iter(actions)
    def ask(messages):
        action = next(steps)
        return json.dumps(action(messages) if callable(action) else action)
    return worknow.execute("Build a project", {"project": root}, ask, None, None,
                           Mock(), root / "backups", True, streaming.CancelToken(),
                           composer=True, checkpoint=root / "progress.json", **kwargs)


def test_protected_file_cannot_trigger_provider_loop(tmp_path):
    (tmp_path / "key.env").write_text("private-value")
    approve, handoff = Mock(), Mock()
    write = {"tool":"write", "path":"key.env", "content":"overwrite"}
    answer = run_work(tmp_path, [write, write], handoff=handoff, approve_empty_env=approve)
    assert isinstance(answer, worknow.InterruptedResult)
    assert "Resume task" in answer
    assert (tmp_path / "key.env").read_text() == "private-value"
    progress = (tmp_path / "progress.json").read_text()
    assert "private-value" not in progress and "overwrite" not in progress
    approve.assert_not_called()
    handoff.assert_not_called()


@pytest.mark.parametrize("approved", [True, False])
def test_empty_file_requires_consent_and_binary_placeholder_rejected(tmp_path, approved):
    approve = Mock(return_value=approved)
    run_work(tmp_path, [{"tool":"empty_env", "path":"key.env"},
                        {"tool":"write", "path":"icon.png", "content":""},
                        {"tool":"finish", "answer":"Remaining work: icon."}], approve_empty_env=approve)
    approve.assert_called_once()
    assert (tmp_path / "key.env").exists() == approved
    if approved:
        assert (tmp_path / "key.env").read_bytes() == b""
    assert not (tmp_path / "icon.png").exists()


def test_real_pytest_failure_repaired_before_completion(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    finish = {"tool":"finish", "answer":"Done"}
    def repair(messages):
        assert "Failed (exit 1)" in messages[-1]["content"]
        return {"tool":"write", "path":"calculator.py", "content":"def add(a,b): return a + b\n"}
    answer = run_work(tmp_path, [
        {"tool":"write", "path":"calculator.py", "content":"def add(a,b): return a-b\n"},
        {"tool":"write", "path":"test_calculator.py",
         "content":"from calculator import add\ndef test_add(): assert add(2,3)==5\n"},
        finish, repair, finish])
    assert "Passed (exit 0)" in answer and "1 passed" in answer
    assert json.loads((tmp_path / "progress.json").read_text())["status"] == "finished"


def test_resume_checks_saved_python_even_without_suite(tmp_path):
    run_work(tmp_path, [{"tool":"write","path":"bad.py","content":"if :"}])
    finish = {"tool":"finish","answer":"It passed"}
    answer = run_work(tmp_path, [finish, finish], resume=True)
    assert "Python syntax failed" in answer
    assert isinstance(answer, worknow.InterruptedResult)
    assert "It passed" not in answer


def test_large_file_targeted_replacement_preserves_unread_bytes(tmp_path):
    source = tmp_path / "main.py"
    original = b"# comment\r\n" * 3000 + b"def score():\r\n    return 17\r\n"
    source.write_bytes(original)
    def replace(messages):
        page = json.loads(messages[-1]["content"].removeprefix("Tool result: "))
        assert page["offset"] > 0 and len(page["content"]) < 24000
        assert "return 17" in page["content"]
        return dict(tool="replace", path="main.py", old_text="def score():\n    return 17",
                    content="def score():\n    return 18")
    answer = run_work(tmp_path, [dict(tool="read", path="main.py", query="def score"), replace,
                                 dict(tool="finish", answer="Updated.")])
    assert source.read_bytes() == original.replace(b"17", b"18")
    assert "Python syntax passed" in answer
    assert next((tmp_path / "backups").glob("*/main.py")).read_bytes() == original


@pytest.mark.parametrize("step", [
    dict(tool="write", content="bad"),
    dict(tool="replace", old_text="hidden", content="bad"),
    dict(tool="replace", old_text="repeat", content="bad"),
])
def test_partial_read_cannot_truncate_or_edit_unread_or_ambiguous_text(tmp_path, step):
    source = tmp_path / "file.txt"
    original = "repeat" * 5000 + "hidden"
    source.write_text(original)
    answer = run_work(tmp_path, [dict(tool="read", path="file.txt"), dict(step, path="file.txt"),
                                 dict(tool="finish", answer="No edits applied.")])
    assert source.read_text() == original
    assert "Saved " not in answer


def test_unchanged_test_loop_executes_once_and_pauses(tmp_path):
    with patch("project_tests.run_detected_tests", return_value="Passed (exit 0).") as run:
        result = run_work(tmp_path, [{"tool":"run_tests"}] * 5)
    run.assert_called_once()
    assert isinstance(result, worknow.InterruptedResult)
    assert "without progress" in result


def test_noop_write_does_not_duplicate_receipts_or_backup(tmp_path):
    write = dict(tool="write", path="result.txt", content="same")
    answer = run_work(tmp_path, [write, write, dict(tool="finish", answer="Done")])
    backups = [p for p in (tmp_path / "backups").iterdir() if p.is_dir()]
    assert len(backups) == 1
    journal = backups[0].with_suffix(".json")
    assert set((tmp_path / "backups").iterdir()) == {backups[0], journal}
    assert len(json.loads(journal.read_text())) == 1
    assert len(answer.receipts) == 1


def test_replacement_does_not_overwrite_newer_edits(tmp_path):
    source = tmp_path / "source.txt"
    source.write_text("before")
    def replace(_):
        source.write_text("newer")
        return dict(tool="replace", path="source.txt", old_text="before", content="changed")
    answer = run_work(tmp_path, [dict(tool="read", path="source.txt"), replace,
                                 dict(tool="finish", answer="Skipped stale edit")])
    assert source.read_text() == "newer"
    assert not answer.receipts


def test_paged_read_after_write_keeps_complete_snapshot(tmp_path):
    source = "a" * 5000 + "end"
    def update(messages):
        page = json.loads(messages[-1]["content"].removeprefix("Tool result: "))
        assert page["offset"] == 3000
        return dict(tool="write", path="source.txt", content="done")
    answer = run_work(tmp_path, [
        dict(tool="write", path="source.txt", content=source),
        dict(tool="read", path="source.txt", query="end"),
        update, dict(tool="finish", answer="Done")])
    assert (tmp_path / "source.txt").read_text() == "done"
    assert len(answer.receipts) == 2


def test_compaction_retains_task_decisions_and_latest_action():
    from work_capabilities import compact_history
    text = "a" * 25000
    read = dict(role="assistant", content='{"tool":"read","path":"file.py"}')
    output = dict(role="user", content="Tool result: " + json.dumps(text))
    instruction = dict(role="user", content=text)
    history = [instruction, read, output, instruction, read, output]
    compact_history(history, start=1)
    assert history[0] == history[3] == instruction
    assert len(history[2]["content"]) < 1000
    assert history[-2:] == [read, output]


def test_failed_explicit_checks_survive_resume_until_verified(tmp_path):
    from project_tests import FailedChecks
    with patch("project_tests.run_detected_tests", return_value=FailedChecks("Failed (exit 1).")):
        run_work(tmp_path, [{"tool":"run_tests"}])
    finish = {"tool":"finish", "answer":"All passed!"}
    result = run_work(tmp_path, [finish], resume=True)
    assert isinstance(result, worknow.InterruptedResult)
    assert "All passed!" not in result
    with patch("project_tests.run_detected_tests", return_value="Passed (exit 0)."):
        result = run_work(tmp_path, [{"tool":"run_tests"}, finish], resume=True)
    assert result.answer == "All passed!"


def test_nested_python_syntax_error_cannot_be_cleared_by_explicit_run(tmp_path):
    answer = run_work(tmp_path, [{"tool":"write", "path":"src/bad.py", "content":"if :"},
                                 {"tool":"run_tests"}, {"tool":"finish", "answer":"It passed"}])
    assert "Python syntax failed" in answer
    assert isinstance(answer, worknow.InterruptedResult)


def test_retry_format_before_provider_switch():
    from plugins.cerry_local_agent import ModelRunner
    from routing import RoutingPolicy
    from work_capabilities import model_key
    model = dict(label="A", provider="test", id="a")
    ns = {"get_client": Mock(), "work_capabilities": {model_key(model): {"protocol":"native"}}}
    runner = ModelRunner([model], ns, RoutingPolicy(allow_fallback=False), streaming.CancelToken(), Mock())
    def respond(*args, **kwargs):
        if "tools" in kwargs:
            raise streaming.AllFailed("unsupported tools")
        return {"answer":'{"tool":"finish","answer":"Done"}'}
    with patch.object(streaming, "run_chat", side_effect=respond) as call, patch.object(
            streaming, "classify_error", return_value="bad_request"):
        runner([])
        runner([])
    assert call.call_count == 3
    for request in call.call_args_list[1:]:
        assert request.kwargs["response_format"] == {"type":"json_object"}


def test_work_deadline_does_not_change_chat():
    from plugins.cerry_deadline import GuardedClient
    client = GuardedClient(Mock(), {"enabled":True, "seconds":30}, Mock())
    assert client.for_work().deadline() == 90
    assert client.deadline() == 30


def test_retired_endpoint_is_not_unknown():
    import routing
    error = RuntimeError("gone")
    error.status_code = 410
    assert routing.classify_error(error) == "not_found"


def test_large_context_retry_preserves_instructions():
    from plugins.cerry_local_agent import ModelRunner
    from routing import RoutingPolicy
    model = dict(label="A", provider="test", id="a")
    runner = ModelRunner([model], {"work_capabilities":{}}, RoutingPolicy(), streaming.CancelToken(), Mock())
    messages = [{"role":"user","content":"Keep this instruction" * 100},
                {"role":"user","content":"Tool result: " + "x"*4000},
                {"role":"assistant","content":"read"}, {"role":"user","content":"latest"}]
    def respond(order, history, *args, **kwargs):
        if len(history[1]["content"]) > 1200:
            error = RuntimeError("large")
            error.status_code = 413
            raise streaming.AllFailed("large") from error
        assert history[0] == messages[0] and history[-2:] == messages[-2:]
        return {"answer":"ok"}
    with patch.object(streaming, "run_chat", side_effect=respond):
        assert runner(messages) == "ok"
    assert len(messages[1]["content"]) > 4000
