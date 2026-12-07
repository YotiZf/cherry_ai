import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "core")]
import worknow
from plugins import cerry_local_agent as plugin
from streaming import CancelToken


class WorkNowTests(unittest.TestCase):
    def test_incremental_write_survives_later_model_failure(self):
        steps = iter([json.dumps({"tool": "write", "path": "main.py", "content": "value = 1"}),
                      json.dumps({"tool": "write", "path": "other.py", "content": "value = 2"})])
        def ask(_):
            try:
                return next(steps)
            except StopIteration:
                raise TimeoutError("Provider unavailable")
        result = worknow.execute("Build project", {"project": self.root}, ask, None, None,
                                 Mock(), self.root / "backups", True, CancelToken(), composer=True)
        self.assertEqual((self.root / "main.py").read_text(), "value = 1")
        self.assertEqual((self.root / "other.py").read_text(), "value = 2")
        self.assertIn("Provider unavailable", result)
        self.assertIn("Saved", result)

    def test_invalid_action_is_repaired_before_writing(self):
        steps = iter(["Here is the result", '{"tool":"write","path":"new.txt","content":"saved"}',
                      '{"tool":"finish","answer":"Done"}'])
        result = worknow.execute("Write file", {"project": self.root}, lambda _: next(steps),
                                 None, None, Mock(), self.root / "backups", True,
                                 CancelToken(), composer=True)
        self.assertEqual((self.root / "new.txt").read_text(), "saved")
        self.assertIn("Done", result)

    def test_work_composer_uses_own_folder_model_and_plain_history(self):
        app = Mock()
        app.ws.dir = self.root
        app.chat = {"id": "test", "title": "New chat", "messages": []}
        app.settings = {"use_agentic_models": True, "agentic_models": ["Other"]}
        app.busy = app.policy.local_only = app.convo_active = False
        app.work_folder.get.return_value = str(self.root)
        app.work_model_var.get.return_value = "Work model"
        model = dict(label="Work model", provider="test", id="work")
        agent = object.__new__(plugin.LocalAgent)
        agent.app, agent.window, agent.sessions = app, None, {"other": Mock()}
        other = dict(label="Other", provider="test", id="other")
        app.policy.allowed_providers = ["test"]
        agent.ns = dict(MODELS=[other, model], routing=Mock(), DATA_DIR=self.root,
                        web_search=Mock(), get_client=Mock(),
                        _make_assistant=lambda data: dict(role="assistant", **data))
        agent.ns["routing"].build_order.return_value = ([model], [])
        agent.run_background = lambda status, work, done, **kw: done(work(lambda _: None))
        actions = iter([{"tool": "read", "path": "sample.py"},
                        {"tool": "finish", "answer": "Updated", "changes": [
                            {"action": "write", "path": "sample.py", "content": "number = 2"}]}])
        target = self.root / "sample.py"
        target.write_text("number = 1")
        with patch.object(plugin.messagebox, "askyesno", return_value=True), patch.object(
                plugin.streaming, "run_chat", side_effect=lambda *a, **k: {"answer": json.dumps(next(actions))}):
            agent.execute_chat("Update the sample", composer=True)
        self.assertEqual(target.read_text(), "number = 2")
        self.assertEqual(app.chat["messages"][0]["content"], "Update the sample")
        self.assertEqual(app.chat["messages"][1]["model"], "Work model Work")
        self.assertEqual(app.chat["messages"][1]["content"], "Updated")
        self.assertIn("No supported test suite", "\n".join(app.chat["messages"][1]["execution"]["receipts"]))
        app.selected_model.assert_not_called()

    def test_work_composer_can_run_tests_without_edits(self):
        steps = iter([{"tool": "run_tests"}, {"tool": "finish", "answer": "Checked."}])
        with patch("project_tests.run_detected_tests", return_value="Passed (exit 0).") as run:
            result = worknow.execute("Run tests", {"project": self.root},
                lambda _: json.dumps(next(steps)), None, None, Mock(), self.root / "backups",
                True, CancelToken(), composer=True)
        run.assert_called_once()
        self.assertIn("Passed (exit 0).", result)

    def test_windows_website_launch_obeys_approval(self):
        import windows_launch

        action = {"tool": "open_website", "browser": "brave", "url": "https://www.youtube.com/"}
        with patch.object(windows_launch, "executable", return_value=Path("C:/Brave/brave.exe")), patch.object(
                windows_launch.subprocess, "Popen") as start:
            denied = windows_launch.launch(action, Mock(return_value=False), CancelToken())
            self.assertIn("error", denied)
            start.assert_not_called()
            accepted = windows_launch.launch(action, Mock(return_value=True), CancelToken())
            self.assertIn("launched", accepted)
            start.assert_called_once_with([str(Path("C:/Brave/brave.exe")), action["url"]])

    def test_agent_resumes_with_user_direction(self):
        def ask(messages):
            if messages[-1]["content"] == "Use the short version.":
                return '{"tool":"finish","answer":"Short version."}'
            return '{"tool":"ask_user","kind":"direction","question":"How long?"}'
        respond = Mock(return_value="Use the short version.")
        result = worknow.execute("Summarize", {"project": self.root}, ask, None, None,
                                 Mock(), self.root, True, CancelToken(), ask_user=respond)
        respond.assert_called_once_with("direction", "How long?")
        self.assertEqual(result, "Short version.")

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.search = Mock(return_value=[{"url": "https://example.org", "title": "Sample"}])
        self.fetch = Mock(return_value={"url": "https://example.org", "content": "Result from source"})

    def test_chat_command_executes_web_and_file_tools_and_posts_result(self):
        app = Mock()
        app.chat = {"id": "test", "title": "New chat", "messages": []}
        app.busy = app.policy.local_only = app.convo_active = False
        agent = object.__new__(plugin.LocalAgent)
        agent.window = None
        agent.app, agent.busy = app, False
        agent.root_var = Mock()
        agent.root_var.get.return_value = str(self.root)
        agent.provider_var = Mock()
        agent.provider_var.get.return_value = plugin.SOURCES[0]
        agent.ns = dict(web_search=self.search, routing=Mock(), MODELS=[], get_client=Mock(),
                        DATA_DIR=self.root, _make_assistant=lambda data: dict(role="assistant", **data))
        agent.ns["routing"].build_order.return_value = ([{"label":"Test", "provider":"test", "id":"test"}], [])
        steps = iter([dict(tool="search", query="sample"), dict(tool="fetch", url="https://example.org"),
                      dict(tool="finish", folder="desktop", answer="Report ready.", changes=[
                          dict(action="write", path="result.txt", content="Result from source")])])
        agent.run_background = lambda status, work, done, on_error, in_chat: done(work(lambda _: None))
        def respond(order, messages, *args, **kwargs):
            step = next(steps)
            if step["tool"] == "finish":
                self.assertIn("Result from source", messages[-1]["content"])
            return {"answer": json.dumps(step)}
        with patch.object(plugin.messagebox, "askyesno", return_value=True), patch.object(
                worknow, "desktop_folder", return_value=self.root), patch.object(
                plugin.streaming, "run_chat", side_effect=respond), patch(
                "plugins.cerry_web_reader.fetch_page", return_value=("https://example.org", "text/plain", "Result from source")):
            agent.execute_chat("Find sample and save the result to Desktop.")
        self.assertEqual((self.root / "result.txt").read_text(), "Result from source")
        self.assertEqual(app.chat["messages"][-1]["content"], "Report ready.")
        self.assertIn(str(self.root / "result.txt"), "\n".join(app.chat["messages"][-1]["execution"]["receipts"]))
        self.assertEqual(app.chat["messages"][-1]["role"], "assistant")
        self.assertEqual(app.chat["messages"][-1]["model"], "Test Work")
        self.assertFalse(app.busy)

    def test_edit_preserves_original_and_local_only_blocks_fetch(self):
        path = self.root / "notes.txt"
        path.write_text("before")
        steps = iter([dict(tool="fetch", url="https://example.org"), dict(tool="read", path="notes.txt"),
                      dict(tool="finish", changes=[dict(action="write", path="notes.txt", content="after")])])
        result = worknow.execute("Edit notes", {"project": self.root}, lambda _: json.dumps(next(steps)),
                                 self.search, self.fetch, Mock(), self.root / "backups", True, CancelToken())
        self.fetch.assert_not_called()
        self.assertIn(str(path), result)
        self.assertEqual(path.read_text(), "after")
        self.assertEqual(next((self.root / "backups").glob("*/notes.txt")).read_text(), "before")

    def test_stop_prevents_pending_write(self):
        token = CancelToken()
        def ask(_):
            token.cancel()
            return json.dumps(dict(tool="finish", changes=[dict(action="write", path="x", content="x")]))
        with self.assertRaisesRegex(RuntimeError, "stopped"):
            worknow.execute("create x", {"project": self.root}, ask, self.search, self.fetch,
                            Mock(), self.root / "backups", False, token)
        self.assertFalse((self.root / "x").exists())

    def test_code_changes_are_tested_after_apply_and_report_failure(self):
        target = self.root / "feature.py"
        token = CancelToken()
        action = {"tool": "finish", "changes": [
            {"action": "write", "path": "feature.py", "content": "value = 1\n"}
        ]}

        def verify(folder, changes, report, stop):
            self.assertEqual(folder, self.root)
            self.assertEqual(target.read_text(), "value = 1\n")
            self.assertIs(stop, token)
            return "Automatic test results\n\nFailed (exit 1)."

        with patch.object(worknow, "verify_changes", side_effect=verify) as check:
            result = worknow.execute("Add a feature", {"project": self.root},
                                     lambda _: json.dumps(action), None, None, Mock(),
                                     self.root / "backups", True, token)
        check.assert_called_once()
        self.assertIn("Failed (exit 1).", result)

    def test_explicit_scan_supplies_available_models_even_after_read_limit(self):
        data_dir = self.root / "ai_workspace_data"
        data_dir.mkdir()
        scan = data_dir / "provider_scan.txt"
        scan.write_text("UNAVAILABLE provider: missing — error\n" * 1000 +
                        "AVAILABLE local: first — ok\nAVAILABLE cloud: second — ok\n", encoding="utf-8")
        task = f'Go to "{data_dir}" and open provider_scan.txt. Rank the available models.'
        attachment = worknow.requested_provider_scan(task, data_dir, self.root)
        self.assertEqual(attachment, scan)
        roots = worknow.task_roots(self.root, task, read_only_scan=attachment)
        def answer(messages):
            evidence = messages[-1]["content"]
            self.assertIn("2 AVAILABLE", evidence)
            self.assertEqual(json.loads(evidence.splitlines()[-1]), {"local": ["first"], "cloud": ["second"]})
            return '{"tool":"finish","answer":"Reviewed both models."}'
        self.assertEqual(worknow.execute(task, roots, answer, None, None, Mock(), self.root, True,
                                         CancelToken(), read_only_scan=attachment), "Reviewed both models.")

    def test_explicit_folder_and_new_output_are_in_confirmation(self):
        project = self.root / "project"
        videos = self.root / "Lecture recordings"
        project.mkdir()
        videos.mkdir()
        destination = videos / "summary.pdf"
        roots = worknow.task_roots(project, f'Subtitle "{videos}" and write "{destination}".')
        self.assertEqual(list(roots.values()), [project, videos])
        self.assertEqual(worknow.task_roots(project, f'Write "{project / "new.pdf"}"'), {"project": project})

    def test_saved_document_is_reported_even_if_followup_model_fails(self):
        steps = Mock(side_effect=[json.dumps(dict(tool="export_document", path="notes.docx", content="Lecture notes")),
                                  RuntimeError("model disconnected")])
        from docx import Document
        answer = worknow.execute("Save lecture notes and summarize them", {"project": self.root},
                                 steps, None, None, Mock(), self.root / "backups", True, CancelToken())
        self.assertEqual(Document(self.root / "notes.docx").paragraphs[0].text, "Lecture notes")
        self.assertIn("model disconnected", answer)
        self.assertIn(str(self.root / "notes.docx"), answer)

    def test_work_dialog_reports_outside_chat_while_chat_is_busy(self):
        app = Mock()
        origin = {"title": "Lecture", "id": "origin", "messages": []}
        app.chat = origin
        app.busy = True
        chat_token = app.token
        app.policy.local_only = True
        agent = object.__new__(plugin.LocalAgent)
        agent.app, agent.busy, agent.window = app, False, Mock()
        agent.tabs, agent.progress_tab, agent.stop_work, agent.status = Mock(), Mock(), Mock(), Mock()
        agent.log_activity = Mock()
        agent.root_var = Mock()
        agent.root_var.get.return_value = str(self.root)
        agent.ns = dict(web_search=None, routing=Mock(), MODELS=[], get_client=Mock(), DATA_DIR=self.root,
                        _make_assistant=lambda data: dict(role="assistant", **data))
        agent.ns["routing"].build_order.return_value = ([{"label":"Local", "provider":"ollama", "id":"test"}], [])
        def change_chat(status, run, finish, on_error, in_chat):
            self.assertFalse(in_chat)
            app.chat = {"title": "Another chat", "messages": []}
            finish(run(Mock()))
        agent.run_background = change_chat
        with patch.object(plugin.messagebox, "askyesno", return_value=True), patch.object(
                worknow, "execute", return_value="Subtitle files saved.") as execute:
            agent.execute_chat("Subtitle the lectures", "/work")
        self.assertEqual(origin["messages"], [])
        self.assertTrue(app.busy)
        self.assertIs(app.token, chat_token)
        agent.log_activity.assert_called_with("Subtitle files saved.")
        app.ws.save_chat.assert_not_called()
        app.render_chat.assert_not_called()
        self.assertEqual(app.chat["messages"], [])
        self.assertTrue(execute.call_args.args[7])
        app.inp.delete.assert_not_called()

    def test_spoken_prefix_and_armed_chat_dispatch_the_task(self):
        class FakeApp:
            def send(self):
                raise AssertionError("Unexpected ordinary chat request")

            def handle_convo_text(self, text):
                self.inp.get.return_value = text
                self.send()

        plugin.install({"App": FakeApp})
        app = FakeApp.__new__(FakeApp)
        app.ws, app.chat, app.local_agent = Mock(dir=self.root), {"id": "test"}, Mock()
        app.local_agent.armed_chat = None
        app.inp, app.status = Mock(), Mock()
        app.handle_convo_text("Cherry, work now create notes.txt")
        app.local_agent.execute_chat.assert_called_once_with("create notes.txt")
        app.inp.get.return_value = "/worknow"
        app.send()
        app.handle_convo_text("Update the notes")
        app.local_agent.execute_chat.assert_called_with("Update the notes")
        self.assertIsNone(app.local_agent.armed_chat)

    def test_work_mode_routes_direct_and_voice_sends_to_work(self):
        class FakeApp:
            def send(self):
                raise AssertionError("Work task reached ordinary Chat")

            def handle_convo_text(self, text):
                self.inp.get.return_value = text
                self.send()

        plugin.install({"App": FakeApp})
        app = FakeApp.__new__(FakeApp)
        app.ws, app.chat, app.local_agent = Mock(dir=self.root), {"id": "test"}, Mock()
        app.inp, app.status = Mock(), Mock()
        app.work_mode = True
        app.guard_busy = Mock(return_value=False)
        app.inp.get.return_value = "Create calculator.py"
        app.send()
        app.local_agent.execute_chat.assert_called_with("Create calculator.py", composer=True)
        app.handle_convo_text("Run the tests")
        app.local_agent.execute_chat.assert_called_with("Run the tests", composer=True)
        app.guard_busy.return_value = True
        app.local_agent.execute_chat.reset_mock()
        app.send()
        app.local_agent.execute_chat.assert_not_called()
