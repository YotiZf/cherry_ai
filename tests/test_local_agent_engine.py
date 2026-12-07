import sys
import json
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core"))
import local_agent_engine as agent


class LocalAgentTests(unittest.TestCase):
    def test_discovery_prunes_generated_trees_and_preserves_path_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            for name in ("a/nested.py", "NODE_MODULES/dependency.js", "a.py", ".github/work.yml"):
                path = root / name
                path.parent.mkdir(exist_ok=True)
                path.touch()
            (root / "large.bin").write_bytes(b"x" * (agent.MAX_FILE_BYTES + 1))
            with patch("file_scan.os.scandir", wraps=agent.os.scandir) as scan:
                _, files, skipped = agent.gather(root)
            self.assertNotIn(root / "NODE_MODULES", [Path(call.args[0]) for call in scan.call_args_list])
            self.assertEqual([f["path"] for f in files], [".github/work.yml", "a/nested.py", "a.py"])
            self.assertEqual(skipped, ["large.bin (size limit)"])

    def test_gather_skips_secrets_and_generated_folders(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "main.py").write_text("print('hi')", encoding="utf-8")
            (root / ".env").write_text("SECRET=x", encoding="utf-8")
            (root / "src").mkdir()
            (root / "src" / "config.pem").write_text("key", encoding="utf-8")
            (root / ".git").mkdir()
            (root / ".git" / "config").write_text("internal", encoding="utf-8")
            _, files, _ = agent.gather(root)
            self.assertEqual([item["path"] for item in files], ["main.py"])

    def test_proposal_rejects_parent_traversal_and_protected_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            for path in ("../outside.py", ".env"):
                raw = json.dumps({"changes": [{"path": path, "action": "write", "content": "x"}]})
                with self.assertRaises(ValueError):
                    agent.parse_proposal(raw, tmp, [])

    def test_apply_makes_backup_and_rejects_stale_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "project"
            root.mkdir()
            target = root / "main.py"
            target.write_text("old", encoding="utf-8")
            _, files, _ = agent.gather(root)
            proposal = agent.parse_proposal('{"changes":[{"path":"main.py","action":"write","content":"new"}]}', root, files)
            backup = agent.apply_changes(root, proposal["changes"], Path(tmp) / "backups")
            self.assertEqual(target.read_text(encoding="utf-8"), "new")
            self.assertEqual((backup / "main.py").read_text(encoding="utf-8"), "old")

            _, files, _ = agent.gather(root)
            proposal = agent.parse_proposal('{"changes":[{"path":"main.py","action":"delete"}]}', root, files)
            target.write_text("changed outside agent", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "changed since"):
                agent.apply_changes(root, proposal["changes"], Path(tmp) / "backups")


class WorkTransactionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "project"
        self.root.mkdir()
        self.backups = self.root.parent / "backups"
        (self.root / "a.txt").write_bytes(b"old\r\n")
        (self.root / "b.txt").write_bytes(b"second")

    def batch(self, edits):
        _, files, _ = agent.gather(self.root)
        items = [dict(action="delete" if text is None else "write", path=name, content=text)
                 for name, text in edits.items()]
        changes = agent.parse_proposal(json.dumps({"changes": items}), self.root, files)["changes"]
        backup = agent.apply_changes(self.root, changes, self.backups)
        return [("Deleted " if text is None else "Saved ") + str(self.root / name)
                + "\nBackup folder: " + str(backup) for name, text in edits.items()]

    def test_batch_rollback_restores_replacements_deletions_and_new_files(self):
        replace = agent.os.replace

        def fail_final(source, target):
            if target == self.root / "b.txt":
                raise PermissionError("locked")
            return replace(source, target)

        (self.root / "gone.txt").write_bytes(b"recover me")
        with patch.object(agent.os, "replace", side_effect=fail_final), self.assertRaises(PermissionError):
            self.batch({"a.txt": "new", "gone.txt": None, "notes/new.txt": "new", "b.txt": "fail"})
        self.assertEqual((self.root / "a.txt").read_bytes(), b"old\r\n")
        self.assertEqual((self.root / "gone.txt").read_bytes(), b"recover me")
        self.assertEqual((self.root / "b.txt").read_bytes(), b"second")
        self.assertFalse((self.root / "notes").exists())
        self.assertFalse(list(self.root.rglob(".cherry-*")))

    def test_external_change_between_publications_survives_rollback(self):
        publish = agent._publish

        def intervene(path, staged, expected):
            publish(path, staged, expected)
            if path.name == "a.txt" and path.read_bytes() == b"new":
                (self.root / "b.txt").write_bytes(b"user change")

        with patch.object(agent, "_publish", side_effect=intervene), self.assertRaises(RuntimeError):
            self.batch({"a.txt": "new", "b.txt": "new"})
        self.assertEqual((self.root / "a.txt").read_bytes(), b"old\r\n")
        self.assertEqual((self.root / "b.txt").read_bytes(), b"user change")

    def test_undo_multiple_steps_and_restore_exact_original_bytes(self):
        receipts = self.batch({"a.txt": "new", "b.txt": None, "created.txt": "new file"})
        receipts += self.batch({"a.txt": "final", "created.txt": "another edit"})
        plan = agent.undo_plan(receipts, self.backups)
        self.assertEqual(len(plan), 3)
        self.assertIn("Remove " + str(self.root / "created.txt"), plan)
        recovery = agent.undo_changes(receipts, self.backups)
        self.assertEqual((self.root / "a.txt").read_bytes(), b"old\r\n")
        self.assertEqual((self.root / "b.txt").read_bytes(), b"second")
        self.assertFalse((self.root / "created.txt").exists())
        self.assertEqual((recovery / "created.txt").read_bytes(), b"another edit")
        with self.assertRaises(RuntimeError):
            agent.undo_changes(receipts, self.backups)

    def test_change_after_undo_confirmation_blocks_all_edits(self):
        receipts = self.batch({"a.txt": "new", "b.txt": "new"})
        self.assertTrue(agent.undo_plan(receipts, self.backups))
        (self.root / "b.txt").write_bytes(b"user change")
        with self.assertRaisesRegex(RuntimeError, "changed since"):
            agent.undo_changes(receipts, self.backups)
        self.assertEqual((self.root / "a.txt").read_bytes(), b"new")
        self.assertEqual((self.root / "b.txt").read_bytes(), b"user change")

    def test_unrelated_intervening_edit_is_preserved(self):
        receipts = self.batch({"a.txt": "new"})
        (self.root / "a.txt").write_bytes(b"user change")
        receipts += self.batch({"a.txt": "last"})
        with self.assertRaisesRegex(RuntimeError, "between task steps"):
            agent.undo_changes(receipts, self.backups)

    def test_missing_receipt_and_tampered_backup_cannot_restore(self):
        receipts = self.batch({"a.txt": "new", "b.txt": "new"})
        with self.assertRaises(ValueError):
            agent.undo_changes(receipts[:1], self.backups)
        next(self.backups.glob("*/b.txt")).write_bytes(b"tampered")
        with self.assertRaises(RuntimeError):
            agent.undo_changes(receipts, self.backups)
        self.assertEqual((self.root / "a.txt").read_bytes(), b"new")

    def test_binary_transfer_and_undo_across_roots(self):
        dest = self.root.parent / "destination"
        dest.mkdir()
        data = bytes(range(256)) * 100
        source = self.root / "raw.bin"
        source.write_bytes(data)
        for move in (False, True):
            receipts = agent.transfer_file(self.root, "raw.bin", dest, "sub/raw.bin", self.backups, move=move)
            self.assertEqual((dest / "sub/raw.bin").read_bytes(), data)
            self.assertEqual(source.exists(), not move)
            agent.undo_changes(receipts, self.backups)
            self.assertEqual(source.read_bytes(), data)
            self.assertFalse((dest / "sub/raw.bin").exists())

    def test_transfer_refuses_overwrite_traversal_and_cancelled_tasks(self):
        with self.assertRaises(FileExistsError):
            agent.transfer_file(self.root, "a.txt", self.root, "b.txt", self.backups, move=True)
        for path in ["../bad.txt", "a.txt:stream", ".env", "NUL", ".git/config"]:
            with self.assertRaises(ValueError):
                agent.transfer_file(self.root, "a.txt", self.root, path, self.backups)
        stop = Event()
        stop.set()
        with self.assertRaises(InterruptedError):
            agent.transfer_file(self.root, "a.txt", self.root, "c.txt", self.backups, move=True, stop=stop)
        self.assertFalse((self.root / "c.txt").exists())
        self.assertEqual((self.root / "a.txt").read_bytes(), b"old\r\n")
