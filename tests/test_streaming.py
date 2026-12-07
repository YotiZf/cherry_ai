from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

import routing
import streaming


LOCAL = {"label": "Local", "provider": "ollama", "id": "test"}
CLOUD = {"label": "Cloud", "provider": "gemini", "id": "test"}


def error(status, text):
    exc = RuntimeError(text)
    exc.status_code = status
    return exc


def response(*deltas):
    stream = Mock()
    stream.__iter__ = Mock(return_value=iter(
        SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(**delta))]) for delta in deltas))
    return stream


def test_local_only_enforced_for_plugin_orders_and_aliases():
    alias = dict(LOCAL, label="Renamed")
    policy = routing.RoutingPolicy(local_only=True)
    assert routing.build_order([CLOUD, LOCAL, alias], CLOUD, policy)[0] == [LOCAL]
    client = Mock()
    client.return_value.chat.completions.create.return_value = response({"content": "ok"})
    assert streaming.run_chat([CLOUD, LOCAL], [], client, streaming.CancelToken(), policy)["label"] == "Local"
    client.assert_called_once_with("ollama")
    with pytest.raises(streaming.AllFailed, match="routing settings"):
        streaming.run_chat([CLOUD], [], client, streaming.CancelToken(), policy)
    client.assert_called_once_with("ollama")


def test_web_check_is_optional_and_stays_with_primary_provider():
    import ai_workspace_voice as app
    turn = SimpleNamespace(document_source="Workspace documents")
    assert not app._needs_web_decision("Please translate this text into German", turn)
    assert not app._needs_web_decision("Write a Python function to sort a list", turn)
    assert app._needs_web_decision("What is the latest release?", turn)
    turn.document_source = "Only use chat documents"
    assert not app._needs_web_decision("What is the latest release?", turn)
    lite = dict(CLOUD, id="flash-lite")
    with patch.object(streaming, "run_chat", side_effect=streaming.AllFailed("unavailable")) as ask:
        assert app._suggest_search("question", [CLOUD, LOCAL, lite], streaming.CancelToken(),
                                   routing.RoutingPolicy(), Mock()) is None
        assert ask.call_args.args[0] == [lite]
        assert ask.call_count == 1


def test_work_token_guard_is_terminal():
    from plugins.cerry_local_agent import ModelRunner
    runner = ModelRunner([CLOUD, LOCAL], {"get_client": Mock(), "work_capabilities": {}},
                         routing.RoutingPolicy(), streaming.CancelToken(), Mock())
    with patch.object(streaming, "stream_completion", side_effect=routing.InputLimitError("too long")) as call:
        with pytest.raises(streaming.AllFailed, match="too long"):
            runner([])
        call.assert_called_once()


def test_nested_job_assessment_does_not_force_tool_calls():
    from plugins.cerry_local_agent import ModelRunner
    import worknow
    token = streaming.CancelToken()
    runner = ModelRunner([CLOUD], {"get_client": Mock(), "work_capabilities": {}},
                         routing.RoutingPolicy(), token, Mock(), protocol="native")
    tasks = worknow.capabilities(runner, Mock(), Mock(), Mock(), token, False, None, "small", None)
    with patch("plugins.cerry_jobs_1.search_jobs") as jobs, patch.object(
            streaming, "run_chat", return_value={"answer": "[]"}) as call:
        tasks["search_jobs"].run({"role": "developer"}, None)
        assert jobs.call_args.args[5]([]) == "[]"
        assert not {"tools", "response_format", "gemini_work"}.intersection(call.call_args.kwargs)


def test_aliases_and_missing_keys_do_not_repeat_provider_failures():
    client = Mock(side_effect=[routing.ConfigError("missing key"), Mock()])
    models = [CLOUD, dict(CLOUD, id="different"), LOCAL, dict(LOCAL, label="Renamed")]
    with patch.object(streaming, "stream_completion", side_effect=error(429, "upstream")) as request:
        with pytest.raises(streaming.AllFailed, match="rate_limit"):
            streaming.run_chat(models, [], client, streaming.CancelToken(), routing.RoutingPolicy())
    assert client.call_count == 2 and request.call_count == 1


@pytest.mark.parametrize("status,category", [
    (400, "bad_request"), (401, "auth"), (403, "auth"), (404, "not_found"), (408, "timeout"),
    (410, "not_found"), (413, "request_too_large"), (422, "bad_request"), (429, "rate_limit"),
    (503, "server")])
def test_http_error_kinds_without_sdk(status, category):
    assert routing.classify_error(error(status, "test")) == category


def test_retry_never_mistakes_upstream_quota_errors_for_streaming_rejection():
    client = Mock()
    create = client.chat.completions.create
    create.side_effect = error(429, "upstream rate limited")
    with pytest.raises(streaming.AllFailed, match="rate_limit"):
        streaming.run_chat([CLOUD, LOCAL], [], lambda _: client, streaming.CancelToken(),
                           routing.RoutingPolicy(fallback_on=["server"]))
    create.assert_called_once()


def test_transient_service_failure_retries_once_before_first_chunk():
    token = streaming.CancelToken()
    client = Mock()
    create = client.chat.completions.create
    create.side_effect = [error(503, "upstream unavailable"), response({"content": "ready"})]
    with patch.object(token, "wait", return_value=False) as wait:
        assert streaming.stream_completion(client, "test", [], token) == ("ready", "")
    wait.assert_called_once()
    assert create.call_count == 2 and create.call_args_list[0] == create.call_args_list[1]


def test_stop_during_retry_does_not_send_another_request():
    token = streaming.CancelToken()
    client = Mock()
    create = client.chat.completions.create
    create.side_effect = error(502, "bad gateway")
    with patch.object(token, "wait", return_value=True), pytest.raises(streaming.Cancelled):
        streaming.stream_completion(client, "test", [], token)
    create.assert_called_once()


def test_busy_provider_with_retry_after_does_not_retry_early():
    client = Mock()
    exc = error(503, "too busy")
    exc.response = SimpleNamespace(headers={"retry-after":"90"})
    client.chat.completions.create.side_effect = exc
    with pytest.raises(RuntimeError, match="too busy"):
        streaming.stream_completion(client, "test", [], streaming.CancelToken())
    client.chat.completions.create.assert_called_once()


def test_partial_stream_is_not_replayed_when_connection_breaks():
    def broken():
        yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="start"))])
        raise error(503, "interrupted")
    client = Mock()
    stream = client.chat.completions.create.return_value
    stream.__iter__ = Mock(side_effect=broken)
    with pytest.raises(RuntimeError, match="interrupted"):
        streaming.stream_completion(client, "test", [], streaming.CancelToken())
    client.chat.completions.create.assert_called_once()
    stream.close.assert_called_once()


def test_reasoning_tags_can_span_chunks():
    client = Mock()
    client.chat.completions.create.return_value = response(
        *[{"content":part} for part in ("<th", "ink>", "first", " second", "</th", "ink>", "result")])
    assert streaming.stream_completion(client, "test", [], streaming.CancelToken()) == ("result", "first second")


@pytest.mark.parametrize("streaming_supported", [True, False])
def test_native_tool_arguments_are_opaque_even_with_literal_think_tags(streaming_supported):
    raw = '{"tool":"write","path":"tags.txt","content":"<think>body</think>"}'
    call = SimpleNamespace(index=0, function=SimpleNamespace(name="cherry_action", arguments=raw))
    client = Mock()
    create = client.chat.completions.create
    if streaming_supported:
        create.return_value = response({"tool_calls":[call]})
    else:
        msg = SimpleNamespace(content=None, tool_calls=[call])
        create.side_effect = [error(400, "Streaming is not supported"),
                              SimpleNamespace(choices=[SimpleNamespace(message=msg)])]
    answer, _ = streaming.stream_completion(client, "test", [], streaming.CancelToken(), tools=["action"])
    assert answer == raw
    assert create.call_args.kwargs["tools"] == ["action"]
    assert bool(create.call_args.kwargs.get("stream")) == streaming_supported


def test_reasoning_only_does_not_finish_a_turn_with_an_empty_reply():
    client = Mock()
    client.chat.completions.create.side_effect = [
        response({"reasoning_content":"planning"}), response({"content":"answer"})]
    result = streaming.run_chat([CLOUD, LOCAL], [], lambda _: client, streaming.CancelToken(),
                                routing.RoutingPolicy())
    assert result == {"answer":"answer", "label":"Local", "reasoning":""}
