import queue
from types import SimpleNamespace
from unittest.mock import Mock

from ai_workspace_voice import App


def test_work_can_finish_while_another_chat_is_active(tmp_path, monkeypatch):
    from plugins import cerry_local_agent as plugin
    import routing
    import ai_workspace_voice
    monkeypatch.setattr(ai_workspace_voice, "save_settings", Mock())
    monkeypatch.setattr(plugin.messagebox, "askyesno", Mock(return_value=True))
    app = Mock()
    app._source_viewer = app.typed_followup = app.realtime_voice = app._reply_live = app.live = None
    app._background_replies, app.settings = {}, {}
    app.convo_active = app.busy = False
    app._reply_fields = App._reply_fields
    app.reply_state.side_effect = lambda: App.reply_state(app)
    app.use_reply_state.side_effect = lambda state: App.use_reply_state(app, state)
    app.chat = first = {"id":"a", "messages":[], "title":"First"}
    app.ws = Mock(dir=tmp_path)
    app.ws.name = "project"
    app.work_folder.get.return_value = str(tmp_path)
    app.work_model_var.get.return_value = "Work"
    app.policy = routing.RoutingPolicy()
    agent = plugin.LocalAgent.__new__(plugin.LocalAgent)
    agent.app, agent.window = app, None
    agent.ns = dict(MODELS=[dict(label="Work", provider="ollama", id="local")], DATA_DIR=tmp_path,
                    routing=routing, _make_assistant=lambda reply: dict(role="assistant", **reply))
    agent.run_background = Mock()
    agent.execute_chat("Check this project", composer=True)
    finish = agent.run_background.call_args.args[2]
    assert not App.guard_busy(app, browse=True)
    second = {"id":"b", "title":"Second", "messages":[]}
    App.set_chat(app, second)
    assert not app.busy and ("project","a") in app._background_replies
    app.token = active = Mock()
    app.busy = True
    finish("Inspection complete")
    assert app.busy and app.token is active
    assert not app._background_replies
    assert first["messages"][-1]["content"] == "Inspection complete"
    assert not second["messages"]
    app.ws.save_chat.assert_called_with(first)


def test_background_reply_saves_to_its_own_workspace():
    app = Mock()
    app.q = queue.Queue()
    app._reply_ws = SimpleNamespace(name="visible")
    app.chat = app._reply_chat = {"id": "same-id", "messages": []}
    app.busy = True
    app.live_dirty = False
    visible_token = app.token
    app._reply_fields = App._reply_fields
    app.reply_state.side_effect = lambda: App.reply_state(app)
    app.use_reply_state.side_effect = lambda state: App.use_reply_state(app, state)
    app.finish_generation.side_effect = lambda *args: App.finish_generation(app, *args)
    origin = {"id": "same-id", "title": "Background", "messages": []}
    workspace = Mock()
    app._background_replies = {
        ("background", "same-id"): dict(app.reply_state(), _reply_chat=origin,
            _reply_ws=SimpleNamespace(name="background"), turn=SimpleNamespace(workspace=workspace),
            _reply_live={"label": "Test", "answer": "", "reasoning": ""}),
    }
    app.q.put(("delta", ("background", "same-id"), "answer", "Done"))
    app.q.put(("reply", ("background", "same-id"), None, {"content": "Done", "model": "Test"}))

    App.poll(app)

    workspace.save_chat.assert_called_once_with(origin)
    assert origin["messages"][0]["content"] == "Done"
    assert app.chat["messages"] == []
    assert app.busy and app.token is visible_token
    assert not app._background_replies
