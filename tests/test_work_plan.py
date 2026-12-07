import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core"))
from work_capabilities import load_progress, save_progress
from work_plan import WorkPlan


class WorkPlanTests(unittest.TestCase):
    def test_plan_and_steering_survive_trimmed_history(self):
        task = "Collect the sources and produce a report."
        plan = WorkPlan(task)
        report = Mock()
        plan.update({"steps": ["Collect sources", "Write report"]}, report)
        plan.update({"completed": 1}, report)
        plan.steer("Use German for the report.", report)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "checkpoint.json"
            roots = {"project": Path(directory)}
            save_progress(path, task, roots, [], [{"role": "user", "content": "later"}] * 40,
                          plan=plan.snapshot(), evidence={"sources": ["news"]})
            saved = load_progress(path, task, roots)
            self.assertEqual(len(saved["messages"]), 24)
            self.assertEqual(saved["evidence"], {"sources": ["news"]})
            restored = WorkPlan(task, saved["plan"])
        self.assertIn("Use German for the report.", restored.context())
        self.assertEqual(restored.pending(), ["Write report"])
        self.assertEqual(restored.lines(), ["Plan 1/2 · ✓ Collect sources", "Plan 2/2 · → Write report"])
        with self.assertRaisesRegex(ValueError, "Write report"):
            restored.complete(report)
        restored.update({"completed": 2}, report)
        restored.complete(report)
        self.assertEqual(restored.pending(), [])

    def test_simple_task_and_legacy_checkpoint_need_no_extra_steps(self):
        plan = WorkPlan("Answer a question", None)
        report = Mock()
        plan.report(report)
        plan.complete(report)
        report.assert_not_called()
        self.assertEqual(plan.context(), "")

    def test_invalid_update_leaves_plan_intact(self):
        plan = WorkPlan("- [ ] Inspect\n- [ ] Verify")
        plan.update({"completed": 1}, Mock())
        before = plan.snapshot()
        for action in ({"steps": ["Changed", "Verify"]}, {"completed": 3},
                       {"completed": True}, {"steps": ["Inspect", "Inspect"]}, {"steps": [""]}):
            with self.assertRaises(ValueError):
                plan.update(action, Mock())
            self.assertEqual(plan.snapshot(), before)
