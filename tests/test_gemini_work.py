import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core"))
import streaming
from plugins.cerry_local_agent import LocalAgent, ModelRunner
from routing import RoutingPolicy
from work_capabilities import check_model


def reply(*actions):
    calls = []
    for i, action in enumerate(actions):
        data = dict(id=f"call-{i}", type="function",
                    extra_content={"google": {"thought_signature": "signed"}},
                    function=dict(name="cherry_action", arguments=json.dumps(action)))
        calls.append(SimpleNamespace(id=data["id"], function=SimpleNamespace(**data["function"]),
                                     model_dump=Mock(return_value=data)))
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(tool_calls=calls))])


def runner_for(client, protocol=None):
    model = dict(provider="gemini", id="gemini-3.7-flash", label="Flash")
    return ModelRunner([model], {"get_client": lambda _: client, "work_capabilities": {}},
                       RoutingPolicy(allow_fallback=False), streaming.CancelToken(), Mock(), protocol)


def test_signed_work_test_with_previous_failed_profile():
    client = Mock()
    runner = runner_for(client)
    runner.ns["work_capabilities"][json.dumps(["gemini", "gemini-3.7-flash"])] = {"status": "failed"}

    def create(messages, stream, **options):
        assert not stream
        if len(messages) == 2:
            return reply(dict(tool="read", path="source.txt"))
        assert messages[2]["tool_calls"][0]["extra_content"]["google"]["thought_signature"] == "signed"
        assert messages[3]["role"] == "tool" and messages[3]["tool_call_id"] == "call-0"
        if len(messages) in (4, 6):
            return reply(dict(tool="write", path="copy.txt", content=json.loads(messages[3]["content"])["content"]))
        if len(messages) == 8:
            return reply(dict(tool="finish", answer="Done"))
        assert messages[-1]["role"] == "user" and messages[-2]["role"] == "tool"
        assert json.loads(messages[-2]["content"])["failed"] == 1
        return reply(dict(tool="finish", answer="FAIL"))

    client.chat.completions.create.side_effect = create
    assert all(check_model(runner, runner.token, Mock()).values())
    assert client.chat.completions.create.call_count == 5


def test_multiple_calls_never_execute_as_one():
    client = Mock()
    actions = reply(dict(tool="write", path="a"), dict(tool="write", path="b"))
    client.chat.completions.create.return_value = actions
    runner = runner_for(client, "native")
    with pytest.raises(streaming.AllFailed, match="exactly one"):
        runner([dict(role="user", content="test")])
    assert client.chat.completions.create.call_count == 2


def test_permission_reply_and_no_signature_after_history_change():
    client = Mock()
    runner = runner_for(client)
    create = client.chat.completions.create
    create.side_effect = [reply(dict(tool="ask_user", question="Proceed?", kind="permission")),
                          reply(dict(tool="finish", answer="Stopped"))]
    messages = [dict(role="user", content="test")]
    action = runner(messages)
    messages.extend([dict(role="assistant", content=action), dict(role="user", content="Denied")])
    runner(messages)
    wire = create.call_args.kwargs["messages"]
    assert json.loads(wire[-1]["content"]) == {"user_reply": "Denied"}
    assert messages[-1]["role"] == "user"
    messages[1]["content"] = "shortened"
    assert next(iter(runner.gemini_sessions.values())).history(messages) == messages


@pytest.mark.parametrize("status, attempts", [(503, 2), (429, 1)])
def test_transient_retry_respects_quota(status, attempts):
    client = Mock()
    error = RuntimeError("unavailable")
    error.status_code = status
    client.chat.completions.create.side_effect = error
    runner = runner_for(client, "native")
    with pytest.raises(streaming.AllFailed):
        runner([dict(role="user", content="test")])
    assert client.chat.completions.create.call_count == attempts


@pytest.mark.parametrize("mid", ["gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-3.6-flash",
                                "gemini-3.7-flash", "gemini-3.8-flash", "gemini-4-hydrogen"])
def test_work_uses_selected_gemini_directly(mid):
    model = dict(provider="gemini", id=mid, label=mid)
    ultra = dict(provider="openrouter", id="nvidia/nemotron-3-ultra-550b-a55b:free", label="Ultra")
    client = Mock()
    client.chat.completions.create.return_value = reply(dict(tool="finish", answer="Done"))
    agent = LocalAgent.__new__(LocalAgent)
    agent.app = SimpleNamespace(settings={})
    agent.ns = {"MODELS": [model, ultra], "get_client": Mock(return_value=client)}
    def build(order):
        return agent.runner(model, order, RoutingPolicy(), streaming.CancelToken(), Mock(), actions=True)
    runner = build([model, ultra])
    assert json.loads(runner([dict(role="user", content="test")]))["answer"] == "Done"
    agent.ns["get_client"].assert_called_once_with("gemini")
    request = client.chat.completions.create.call_args.kwargs
    assert request["model"] == mid and request["tools"]
    agent.app.settings["flash_lite_coordinator"] = True
    assert build([model]).model == model
    assert build([model, ultra]).model == (ultra if mid.endswith("-lite") else model)


def test_work_deadline_with_token_plugin():
    from threading import Lock
    from plugins.cerry_deadline import GuardedClient
    from plugins.cerry_tokens import Client
    guarded = GuardedClient(Mock(), {"enabled": True, "seconds": 30}, Mock())
    wrapped = Client(guarded, "gemini", {}, Lock(), Mock())
    work = wrapped.for_work()
    assert isinstance(work, Client)
    assert work.deadline() == 90
    assert wrapped.deadline() == 30
