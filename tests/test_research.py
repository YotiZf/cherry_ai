"""Research handoffs with simulated model responses and real local Python execution."""
from pathlib import Path
import gc
import json
from io import BytesIO
import sys
import tempfile
from threading import Barrier, Event
import time
import tkinter as tk
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core"))
import research
import research_window
import routing


class ResearchTests(unittest.TestCase):
    def setUp(self):
        # Release Tk cycles on the main thread after the window cleanup runs.
        self.addCleanup(gc.collect)

    def test_scan_prefers_work_success_and_keeps_manual_choices(self):
        with tempfile.TemporaryDirectory() as tmp:
            scan = Path(tmp) / "provider_scan.txt"
            scan.write_text("AVAILABLE gemini: chat - ok 1s | Work: FAILED\n"
                            "AVAILABLE groq: llama-prompt-guard - ok 1s\n"
                            "AVAILABLE groq: worker — ok 2s | Work: PASSED (5s) native", encoding="utf-8")
            models, labels = research.catalog([], scan, routing.RoutingPolicy())
            self.assertEqual(labels, ["groq: worker", "gemini: chat"])
            self.assertIn("groq: llama-prompt-guard", models)

    def test_compaction_preserves_inputs_and_approval(self):
        source = dict(path="file.csv", excerpt="header" + "0" * 8000 + "end", partial=False)
        payload = dict(inputs=[source, dict(path="plot.png", image=True)], assignment={"criteria":"units"})
        smaller = research.compact_evidence(payload)
        short = smaller["inputs"][0]
        self.assertTrue(short["partial"] and short["excerpt"].startswith("header") and short["excerpt"].endswith("end"))
        self.assertLess(len(short["excerpt"]), 3100)
        self.assertFalse(source["partial"])
        self.assertEqual(smaller["assignment"], payload["assignment"])
        self.assertEqual(smaller["inputs"][1], payload["inputs"][1])
        self.assertIsNone(research.compact_evidence(dict(inputs=[])))

    def test_parallel_drafts_and_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = tk.Tk()
            app.withdraw()
            self.addCleanup(app.destroy)
            app.ws = type("Workspace", (), dict(name="demo", dir=Path(tmp), project_dir=Path(tmp)))()
            app.policy = routing.RoutingPolicy(local_only=True)
            app.model_var = tk.StringVar(value="Local")
            win = research_window.Research(app, [dict(label="Local", provider="ollama", id="local")], None, tmp)
            win.withdraw()
            errors = []
            win.error = errors.append
            app.report_callback_exception = lambda typ, exc, tb: errors.append(exc)
            def wait():
                until = time.monotonic() + 10
                while win.busy and time.monotonic() < until:
                    app.update()
                    time.sleep(.005)
                self.assertFalse(win.busy)
                self.assertFalse(errors, errors)

            tasks = win.project["tasks"]
            for deps in ([], [], [1, 2]):
                tasks.append(research.task(win.project, "Builder", "Report", "Local", "Local",
                                           "Check units", depends=deps, language="Markdown"))
            win.approve(True)
            wait()
            barrier = Barrier(2, timeout=4)
            calls = []
            def answer(label, system, payload, token, effort):
                n = payload["assignment"]["number"]
                if "verdict" in system:
                    if n == 3:
                        self.assertIn("final_review", payload)
                    return json.dumps(dict(verdict="Passed", report="Checked"))
                calls.append(n)
                if n in (1, 2) and calls.count(n) == 1:
                    barrier.wait()
                    if n == 2:
                        raise TimeoutError("busy")
                    return "invalid JSON"
                if n == 3:
                    self.assertEqual([u["task"] for u in payload["upstream"]], [1, 2])
                return json.dumps(dict(content=f"Report {n}"))

            with patch.object(win, "ask", side_effect=answer):
                win.advance()
                wait()
                self.assertEqual([t["status"] for t in tasks], ["Passed", "Retry draft", "Approved"])
                self.assertEqual(calls.count(1), 2)
                self.assertEqual(calls.count(2), 1)
                win.advance()
                wait()
                self.assertEqual([t["status"] for t in tasks], ["Passed"] * 3)
                self.assertEqual([len(t["history"]) for t in tasks], [1, 1, 1])
                self.assertEqual(calls.count(1), 2)

            completed = Event()
            def stop_second(item, token, sources):
                if item["number"] == 1:
                    completed.set()
                    return dict(note="draft", content="First")
                completed.wait(2)
                token.cancel()
                raise research_window.streaming.Cancelled()
            for t in tasks:
                t["status"] = "Approved"
            with patch.object(win, "draft", side_effect=stop_second), patch.object(
                    research, "evidence", wraps=research.evidence) as read:
                win.advance()
                wait()
                self.assertEqual(read.call_count, 1)
                self.assertEqual([t["status"] for t in tasks], ["Ready for HR", "Approved", "Approved"])

    def test_search_abstract_and_citation(self):
        article = dict(source="MED", id="123", title="Pathway", abstractText="<i>Test</i> &amp; results")
        data = json.dumps({"resultList":{"result":[article]}}).encode()
        with patch.object(research, "urlopen", return_value=BytesIO(data)) as fetch:
            paper, = research.search_papers("SMAD2 OR SMAD3")
        self.assertIn("SMAD2+OR+SMAD3", fetch.call_args.args[0])
        self.assertEqual(paper["abstract"], "Test & results")
        self.assertTrue(paper["url"].endswith("/MED/123"))

    def test_specialist_dependency(self):
        project = research.new_project(Path.cwd())
        for n in range(3):
            project["tasks"].append(research.task(project, "Builder", "Work", "A", "B", "Profile"))
        first, second, helper = project["tasks"]
        first["depends"] = [3]
        second["depends"] = [1]
        with self.assertRaisesRegex(ValueError, "circular"):
            research.validate(dict(helper, depends=[2]), project["tasks"])
        self.assertEqual(research.invalidate(project, 3), {1, 2, 3})

    def test_scan_and_local_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            scan = Path(tmp) / "provider_scan.txt"
            scan.write_text("UNAVAILABLE gemini: bad - error\nAVAILABLE   gemini: fast - ok 1s\n"
                            "AVAILABLE   ollama: local - ok 2s")
            configured = [dict(label="Local", id="local", provider="ollama")]
            models, matches = research.catalog(configured, scan, routing.RoutingPolicy(local_only=True))
            self.assertEqual(list(models), ["Local"])
            self.assertEqual(matches, ["Local"])

    def test_profile_and_dependency_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            with self.assertRaises(ValueError):
                research.save_profile(folder, "../escape", "text")
            research.save_profile(folder, "My Usta", "Analyse")
            with self.assertRaises(ValueError):
                research.save_profile(folder, "My Usta", "Overwrite")
            with self.assertRaises(ValueError):
                research.parse_plan(research.new_project(folder),
                                    '{"tasks":[{"instructions":"x","depends":[1]}]}',
                                    research.profiles(folder), ["Local"])

    def test_approved_workflow(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = tk.Tk()
            app.withdraw()
            self.addCleanup(app.destroy)
            app.ws = type("Workspace", (), dict(name="demo", dir=Path(tmp), project_dir=Path(tmp)))()
            app.policy = routing.RoutingPolicy(local_only=True)
            app.model_var = tk.StringVar(value="Local")
            win = research_window.Research(app, [dict(label="Local", provider="ollama", id="local")], None, tmp)
            win.withdraw()
            errors = []
            win.error = errors.append
            app.report_callback_exception = lambda typ, exc, tb: errors.append(exc)

            def wait():
                until = time.monotonic() + 10
                while win.busy and time.monotonic() < until:
                    app.update()
                    time.sleep(.01)
                self.assertFalse(win.busy)
                self.assertFalse(errors, errors)

            win.choose_role(blank=True)
            win.role_name.insert(0, "My Usta")
            win.role_body.insert("1.0", "Check the time units.")
            win.save_role()
            win.goal.insert("1.0", "Create a test file, then report.")
            plan = dict(tasks=[dict(title="Write", usta="My Usta", instructions="Create output"),
                               dict(title="Summary", instructions="Report", language="Markdown", depends=[1])])
            passed = dict(verdict="Passed", report="Checked")
            replies = [plan, dict(note="Script", content="from pathlib import Path\nPath('out.txt').write_text('ok')"),
                       passed, dict(note="Report", content="Done"), passed, passed]
            with patch.object(win, "ask", side_effect=[json.dumps(r) for r in replies]) as ask, \
                    patch.object(research_window.messagebox, "askyesno", return_value=True):
                win.create_plan()
                wait()
                first, second = win.project["tasks"]
                win.edit_task(first)
                dialog = win.grab_current()
                def descendants(widget):
                    for child in widget.winfo_children():
                        yield child
                        yield from descendants(child)
                widgets = list(descendants(dialog))
                title = next(w for w in widgets if w.winfo_class() == "TEntry")
                title.insert("end", " output")
                next(w for w in widgets if w.winfo_class() == "TButton" and w["text"] == "Save task").invoke()
                self.assertEqual(first["title"], "Write output")
                win.tree.selection_set("2")
                win.approve(False)
                wait()
                win.advance()
                self.assertEqual(first["status"], "Draft")
                self.assertEqual(ask.call_count, 1)
                win.approve(True)
                wait()
                win.advance()
                wait()
                self.assertEqual(first["status"], "Review code")
                self.assertIn("Check the time units.", ask.call_args.args[1])
                win.run_script()
                wait()
                self.assertEqual(second["status"], "Passed")
                self.assertIn("final_review", ask.call_args.args[2])
                self.assertEqual((Path(first["folder"]) / "out.txt").read_text(), "ok")
                self.assertIn("out.txt", str(ask.call_args.args[2]))
                win.show_task(first)
                win.code.insert("end", "\n# Updated by user")
                win.save_revision()
                self.assertEqual(len(first["history"]), 2)
                self.assertEqual(second["status"], "Draft")
                self.assertNotIn("Updated by user", Path(first["history"][0]["path"]).read_text())
                win.run_script()
                wait()
                self.assertEqual(first["status"], "Passed")
                (Path(first["folder"]) / "out.txt").write_text("changed")
                with self.assertRaises(ValueError):
                    research.check_files(win.project)
                self.assertEqual(second["status"], "Draft")
