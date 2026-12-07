import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "core")]
import work_computer as computer
from streaming import CancelToken
from worknow import task_path


class ComputerActionsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.roots = {"project": self.root / "source", "desktop": self.root / "desktop"}
        for folder in self.roots.values():
            folder.mkdir()
        self.source = self.roots["project"] / "example data.pdf"
        self.source.write_bytes(b"\0binary\xff")
        self.token = CancelToken()
        self.approve = Mock(return_value=True)

    def perform(self, tool, **overrides):
        action = {"tool": tool, "path": self.source.name, "to_folder": "desktop",
                  "to_path": "archive/result.pdf", **overrides}
        return computer.perform(action, self.roots, task_path, self.root / "backups", self.token, self.approve)

    def test_scoped_binary_copy_and_approved_move(self):
        first = self.perform("copy_file")
        self.assertEqual(Path(first["saved"]).read_bytes(), self.source.read_bytes())
        self.approve.assert_not_called()
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.perform("move_file")
        self.approve.return_value = False
        self.assertIn("error", self.perform("move_file", to_path="other.pdf"))
        self.assertTrue(self.source.exists())
        self.approve.return_value = True
        result = self.perform("move_file", to_path="other.pdf")
        self.assertFalse(self.source.exists())
        self.assertEqual(Path(result["saved"]).read_bytes(), b"\0binary\xff")
        self.assertEqual(len(result["receipts"]), 2)

    def test_cancel_during_approval_and_protected_paths(self):
        self.approve.side_effect = lambda _: self.token.cancel() or True
        with self.assertRaises(InterruptedError):
            self.perform("move_file")
        self.assertTrue(self.source.exists())
        self.assertEqual(list(self.roots["desktop"].iterdir()), [])
        self.token = CancelToken()
        for name in ("../escape.txt", "key.env", ".git/config"):
            with self.assertRaises(ValueError):
                self.perform("copy_file", to_path=name)

    @patch.object(computer, "WINDOWS", True)
    def test_open_checks_extension_and_approval(self):
        with patch.object(os, "startfile", create=True) as launch:
            (self.source.parent / "script.cmd").touch()
            with self.assertRaises(ValueError):
                self.perform("open_document", path="script.cmd")
            self.approve.return_value = False
            self.assertIn("error", self.perform("open_document"))
            launch.assert_not_called()
            self.approve.return_value = True
            self.assertIn("receipts", self.perform("open_document"))
            launch.assert_called_once_with(str(self.source))

    @patch.object(computer, "WINDOWS", True)
    def test_select_filename_with_spaces_without_shell(self):
        with patch.dict(os.environ, {"SystemRoot": str(self.root)}), patch.object(
                computer.subprocess, "Popen") as start:
            self.perform("reveal_file")
            start.assert_called_once_with([str(self.root / "explorer.exe"), "/select,", str(self.source)])

    def test_named_folder_only_for_explicit_scope(self):
        with patch.object(computer, "_known_folder", return_value=self.root) as resolve:
            self.assertEqual(computer.named_folders("Summarize my documents for me."), {})
            resolve.assert_not_called()
            self.assertEqual(computer.named_folders("Move the report from Downloads to Documents."),
                             {"downloads": self.root, "documents": self.root})

    @patch.object(computer, "WINDOWS", True)
    def test_public_page_controls_and_confirmed_get_search(self):
        body = """
          <a href="/news">News</a><a href="javascript:noop()">Unsafe link</a>
          <form method="get" action="/search?old=ignored">
            <label for="q">Find jobs</label><input id="q" name="q" type="search">
            <input type="hidden" name="token" value="sensitive"><input type="password" value="private">
            <select name="country"><option>Denmark</option></select>
          </form>"""
        action = {"tool": "inspect_page", "url": "https://example.org/"}
        args = (self.roots, task_path, self.root / "backups", self.token, self.approve)
        with patch("plugins.cerry_web_reader.fetch_page", return_value=(action["url"], "text/html", body)) as fetch:
            with self.assertRaisesRegex(ValueError, "Local only"):
                computer.perform(action, *args, local_only=True)
            fetch.assert_not_called()
            page = computer.perform(action, *args, local_only=False)
            self.assertEqual(page["links"], [{"label": "News", "url": "https://example.org/news"}])
            self.assertEqual(page["forms"][0]["fields"][0]["label"], "Find jobs")
            self.assertEqual(page["forms"][0]["fields"][1]["options"], ["Denmark"])
            self.assertNotIn("sensitive", str(page))
            self.assertNotIn("private", str(page))
            action.update(tool="open_site_search", query="data science & biology")
            with patch.object(os, "startfile", create=True) as launch:
                self.approve.return_value = False
                self.assertIn("error", computer.perform(action, *args, local_only=False))
                launch.assert_not_called()
                self.approve.return_value = True
                self.assertIn("receipts", computer.perform(action, *args, local_only=False))
                launch.assert_called_once_with("https://example.org/search?q=data+science+%26+biology")
                self.assertIn(launch.call_args.args[0], self.approve.call_args.args[0])

    @patch.object(computer, "WINDOWS", True)
    def test_offsite_and_post_actions_are_ineligible_for_site_search(self):
        page = """
            <form method="post" action="/search"><input type="search" name="q"></form>
            <form method="get" action="//other.example/search"><input type="search" name="q"></form>"""
        action = {"tool": "open_site_search", "url": "https://example.org/", "query": "job"}
        with patch("plugins.cerry_web_reader.fetch_page", return_value=(action["url"], "text/html", page)):
            with self.assertRaisesRegex(ValueError, "No compatible"):
                computer.perform(action, self.roots, task_path, self.root, self.token, self.approve, local_only=False)
        self.approve.assert_not_called()
