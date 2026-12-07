import json
import sys
import tempfile
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "core")]
import routing
import work_team
from plugins import cerry_local_agent as plugin
from streaming import CancelToken


class TeamTests(unittest.TestCase):
    def test_role_prompts_vary_by_assignment_and_task(self):
        prompts = [work_team.role_prompt("Fix the code", i) for i in range(4)]
        self.assertEqual(len(set(prompts)), 4)
        self.assertTrue(all("code paths" in p for p in prompts))
        self.assertIn("employer links", work_team.review_prompt("Find jobs"))
        self.assertIn("dated", work_team.role_prompt("Check the latest news", 0))

    def test_collect_bounds_concurrency_and_preserves_input_order(self):
        agents = [{"label": str(i)} for i in range(10)]
        lock = threading.Lock()
        active = peak = 0

        def run(agent, cancel):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(active, peak)
            time.sleep(.025)
            with lock:
                active -= 1
            return agent["label"]

        result = work_team.collect(agents, work_team.IMPROVE, CancelToken(), run, Mock())
        self.assertEqual(result, [a["label"] for a in agents])
        self.assertLessEqual(peak, work_team.MAX_WORKERS)

    def test_review_failures_preserve_other_reviews_and_honor_cancellation(self):
        agents = [{"label": "A"}, {"label": "B"}]

        def critique(agent, token):
            if agent["label"] == "A":
                raise TimeoutError("offline")
            return "draft correction"

        self.assertEqual(work_team.review_peers(agents, CancelToken(), critique, Mock()), ["draft correction"])
        self.assertEqual(work_team.review_peers(agents[:1], CancelToken(), critique, Mock()), [])
        stopped = CancelToken()
        stopped.cancel()
        with self.assertRaises(work_team.Cancelled):
            work_team.review_peers(agents, stopped, critique, Mock())

    def test_offline_provider_and_duplicate_labels_do_not_delay_fallback(self):
        models = [dict(provider="ollama", id="a", label="Local"),
                  dict(provider="ollama", id="b", label="Other local"),
                  dict(provider="gemini", id="a", label="Cloud"),
                  dict(provider="gemini", id="a", label="Alias")]
        runner = plugin.ModelRunner(models, {}, routing.RoutingPolicy(), CancelToken(), Mock())
        self.assertEqual(len(runner.models), 3)
        with patch.object(plugin.streaming, "classify_error", return_value="connection"), patch.object(
                plugin.streaming, "run_chat", side_effect=[plugin.streaming.AllFailed("offline"),
                                                           {"answer":"ok"}]) as call:
            self.assertEqual(runner([]), "ok")
        self.assertEqual([c.args[0][0]["label"] for c in call.call_args_list], ["Local", "Cloud"])
        self.assertEqual(runner.last_answer_model, "Cloud")

    def test_model_quota_does_not_skip_other_models_or_escape_local_only(self):
        models = [dict(provider="ollama", id="a", label="A"),
                  dict(provider="gemini", id="b", label="B"),
                  dict(provider="ollama", id="c", label="C")]
        policy = routing.RoutingPolicy(local_only=True)
        runner = plugin.ModelRunner(models, {}, policy, CancelToken(), Mock())
        with patch.object(plugin.streaming, "classify_error", return_value="rate_limit"), patch.object(
                plugin.streaming, "run_chat", side_effect=[plugin.streaming.AllFailed("quota"),
                                                           {"answer":"ok"}]) as call:
            self.assertEqual(runner([]), "ok")
        self.assertEqual([c.args[0][0]["label"] for c in call.call_args_list], ["A", "C"])
        with self.assertRaises(ValueError):
            plugin.ModelRunner([models[1]], {}, policy, CancelToken(), Mock())

    def test_cancelled_work_cannot_return_a_late_answer_or_fall_back(self):
        models = [dict(provider="ollama", id=n, label=n) for n in ("A", "B")]
        token = CancelToken()
        runner = plugin.ModelRunner(models, {}, routing.RoutingPolicy(), token, Mock())
        def finish(*args, **kwargs):
            token.cancel()
            return {"answer":"late"}
        with patch.object(plugin.streaming, "run_chat", side_effect=finish) as call:
            with self.assertRaises(plugin.streaming.Cancelled):
                runner([])
        call.assert_called_once()

    def test_shorter_context_is_reused_only_for_the_model_that_needs_it(self):
        models = [dict(provider="ollama", id=n, label=n) for n in ("A", "B")]
        runner = plugin.ModelRunner(models, {"work_capabilities": {}}, routing.RoutingPolicy(),
                                    CancelToken(), Mock())
        messages = [{"role": "user", "content": "Review project"},
                    {"role": "user", "content": "Tool result: " + "x" * 3000},
                    {"role": "assistant", "content": "read"},
                    {"role": "user", "content": "Tool result: latest"}]
        def respond(order, history, *args, **kwargs):
            if order[0]["label"] == "A" and len(history[1]["content"]) > 1200:
                error = RuntimeError("large")
                error.status_code = 413
                raise plugin.streaming.AllFailed("large") from error
            return {"answer": "ok"}
        with patch.object(plugin.streaming, "run_chat", side_effect=respond) as call:
            runner(messages)
            runner(messages)
            self.assertEqual(call.call_count, 3)
            self.assertTrue(runner.advance("handoff"))
            runner(messages)
            self.assertEqual(call.call_args.args[1], messages)

    def test_specialist_is_bounded_and_reports_waiting(self):
        lite = dict(provider="gemini", id="gemini-3.5-flash-lite", label="Lite")
        ultra = dict(provider="openrouter", id="nvidia/nemotron-3-ultra-550b-a55b", label="Ultra")
        agent = plugin.LocalAgent.__new__(plugin.LocalAgent)
        agent.ns, agent.app = {}, Mock(settings={"flash_lite_coordinator": True})
        progress, stopped = [], threading.Event()
        runner = agent.runner(lite, [lite, ultra], routing.RoutingPolicy(),
                              CancelToken(), progress.append, actions=True)
        def stalled(order, messages, client, token, *args, **options):
            self.assertEqual(order, [lite])
            self.assertNotIn("tools", options)
            if token.wait(2):
                stopped.set()
            return {"answer":"late"}
        with patch.object(plugin.ModelRunner, "REQUEST_LIMIT", .3), patch.object(
                plugin.ModelRunner, "PROGRESS_INTERVAL", .01), patch.object(
                plugin.streaming, "run_chat", side_effect=stalled):
            with self.assertRaisesRegex(plugin.streaming.AllFailed, "total response limit"):
                runner.delegate_code("draft a function")
        self.assertTrue(stopped.wait(1))
        self.assertTrue(any("waiting for first output" in message for message in progress))

    def test_selected_models_are_the_only_fallbacks(self):
        models = [dict(label=name, provider=provider, id=name) for name, provider in
                  (("A", "gemini"), ("B", "ollama"), ("C", "groq"))]
        app = Mock()
        app.selected_model.return_value = models[2]
        app.settings = {}
        agent = plugin.LocalAgent.__new__(plugin.LocalAgent)
        agent.app = app
        agent.ns = dict(MODELS=models, routing=routing, get_client=Mock())
        agent.only_selected_models = Mock()
        agent.only_selected_models.get.return_value = True
        agent.agent_list = Mock()
        list_order = [models[1], models[0], models[2]]
        agent.agent_list.get.side_effect = lambda i: list_order[i]["label"]
        agent.mode = Mock()
        agent.mode.get.return_value = plugin.FIRST_AVAILABLE
        agent.agent_list.curselection.return_value = ()
        with self.assertRaisesRegex(ValueError, "Select at least one"):
            agent.task_models(plugin.SOURCES[0], routing.RoutingPolicy())
        with self.assertRaisesRegex(ValueError, "Choose Cherry models"):
            agent.task_models(plugin.SOURCES[1], routing.RoutingPolicy())
        for indices in ((0, 1), (1,)):
            with self.subTest(indices=indices):
                agent.agent_list.curselection.return_value = indices
                policy = routing.RoutingPolicy(allow_fallback=False)
                selected, order, mode = agent.task_models(plugin.SOURCES[0], policy)
                self.assertIsNone(mode)
                runner = agent.runner(selected[0], order, policy, CancelToken(), Mock())
                with patch.object(plugin.streaming, "run_chat", side_effect=plugin.streaming.AllFailed("offline")) as run:
                    with self.assertRaises(plugin.streaming.AllFailed):
                        runner([])
                self.assertEqual([call.args[0][0] for call in run.call_args_list],
                                 [list_order[index] for index in indices])
        agent.only_selected_models.get.return_value = False
        selected, order, _ = agent.task_models(plugin.SOURCES[0], routing.RoutingPolicy())
        self.assertEqual(selected, [])
        self.assertEqual(order[0], models[2])

    def test_fastest_skips_failures_and_stops_loser(self):
        slow_started, slow_stopped = threading.Event(), threading.Event()
        def agent(model, token):
            name = model["label"]
            if name == "slow":
                token.register(slow_stopped.set)
                slow_started.set()
                slow_stopped.wait(3)
            elif name == "failed":
                raise ValueError("unavailable")
            else:
                self.assertTrue(slow_started.wait(3))
            return name
        models = [{"label": name} for name in ("failed", "slow", "winner")]
        self.assertEqual(work_team.collect(models, work_team.FASTEST, CancelToken(), agent, Mock()), ["winner"])
        self.assertTrue(slow_stopped.is_set())

    def test_multiple_work_tabs_and_review_round(self):
        try:
            app = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        app.withdraw()
        self.addCleanup(app.destroy)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        models = [dict(label=n, provider="ollama", id=n) for n in ("A", "B")]
        app.ws, app.chat = Mock(dir=root, project_dir=root, name="ws"), {"messages":[]}
        app.policy = routing.RoutingPolicy(local_only=True)
        app.settings = {}
        app.use_ws = tk.BooleanVar(app, False)
        app.document_source_var = tk.StringVar(app, "")
        app.selected_model = lambda: models[0]
        app.busy = False
        manager = plugin.LocalAgent(app, dict(MODELS=models, DATA_DIR=root, routing=routing,
                                              get_client=Mock(), web_search=Mock()))
        review_calls = []
        executions = []
        release = threading.Event()
        self.addCleanup(release.set)
        def respond(order, messages, *args, **kwargs):
            label = order[0]["label"]
            if messages[0]["content"].startswith("Review the candidate"):
                review_calls.append(label)
                return {"answer": "review by " + label}
            contents = str(messages)
            if "create result file" in contents:
                instruction = messages[0]["content"]
                if "Prepare an independent answer" not in instruction:
                    executions.append(label)
                action = {"tool":"finish", "answer":"Produce a file.", "changes":[
                    {"path":"answer.txt","action":"write","content":label}]}
                return {"answer":json.dumps(action)}
            if "independent task" in contents:
                self.assertTrue(release.wait(5))
            revised = "Peer reviews:" in contents
            answer = "revised" if revised else "draft from " + label
            return {"answer": json.dumps({"tool":"finish", "answer":answer})}
        def new(task, mode):
            manager.open(task)
            tab = manager.sessions[manager.jobs.select()]
            tab.agent_list.selection_set(0, 1)
            tab.only_selected_models.set(True)
            tab.agent_list.activate(1)
            tab.move_model(-1)
            self.assertEqual([m["label"] for m in tab.selected_agents(plugin.SOURCES[0], app.policy)],
                             ["B", "A"])
            tab.move_model(1)
            tab.mode.set(mode)
            tab.execute_chat(task, "/work")
            return tab
        def wait(tab):
            until = time.monotonic() + 5
            while tab.busy and time.monotonic() < until:
                app.update()
                time.sleep(.005)
            self.assertFalse(tab.busy)
            return tab.activity.get("1.0", "end")
        with patch.object(plugin.messagebox, "askyesno", return_value=True), patch.object(
                plugin.streaming, "run_chat", side_effect=respond):
            first = new("independent task", work_team.SEPARATE)
            second = new("combine results", work_team.IMPROVE)
            self.assertEqual(len(manager.jobs.tabs()), 2)
            self.assertIn("revised", wait(second))
            self.assertCountEqual(review_calls, ["A", "B"])
            self.assertTrue(first.busy)
            release.set()
            text = wait(first)
            self.assertIn("draft from A", text)
            self.assertIn("draft from B", text)
            self.assertNotIn("revised", text)
            writing = new("create result file", work_team.SEPARATE)
            result = wait(writing)
            self.assertEqual(executions, ["A"])
            self.assertIn("Execution result", result)
            self.assertEqual((root / "answer.txt").read_text(), "A")
            def interrupted(*args, draft=False, **kwargs):
                if draft:
                    return "propose an edit", True
                return plugin.worknow.InterruptedResult("Request interrupted", ["Saved progress"])
            with patch.object(plugin.worknow, "execute", side_effect=interrupted):
                stopped = new("resume edits", work_team.SEPARATE)
                self.assertIn("Saved progress", wait(stopped))
                self.assertEqual(stopped.status.get(), "Task stopped.")

    def test_handoff_preserves_read_results_and_one_file_write(self):
        import worknow
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            (root / "note.txt").write_text("before")
            models = [dict(label=n, provider="ollama", id=n) for n in ("A", "B")]
            runner = plugin.ModelRunner(models, {"get_client": Mock()}, routing.RoutingPolicy(),
                                        CancelToken(), Mock())
            steps = iter([{"tool":"read","path":"note.txt"},{"tool":"handoff","reason":"need help"}])
            def respond(order, messages, *args, **kwargs):
                if order[0]["label"] == "A":
                    action = next(steps)
                else:
                    self.assertIn("before", str(messages))
                    action = {"tool":"finish","answer":"done","changes":[
                        {"path":"note.txt","action":"write","content":"after"}]}
                return {"answer":json.dumps(action)}
            with patch.object(plugin.streaming, "run_chat", side_effect=respond):
                answer = worknow.execute("edit", {"project":root}, runner, None, None, Mock(),
                                         root / "backup", True, runner.token, handoff=runner.advance)
            self.assertEqual((root / "note.txt").read_text(), "after")
            self.assertIn("Saved", answer)
