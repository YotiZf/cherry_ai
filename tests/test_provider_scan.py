import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core"))
from plugins.cerry_models import Manager
from routing import RoutingPolicy
from research import catalog


@pytest.mark.parametrize("choice", [True, False, None])
def test_keyed_scan(tmp_path, choice):
    mgr = Manager.__new__(Manager)
    mgr.app = SimpleNamespace(policy=RoutingPolicy(local_only=True))
    mgr.window = None
    mgr.tests = {}
    mgr.ns = {"DATA_DIR": tmp_path, "save_settings": Mock()}
    mgr.providers = {"ollama": {"local": True}, "cloud": {"local": False}}
    mgr.entries = [dict(provider="ollama", id="a", label="Known")]
    mgr.reload_keys = Mock()
    mgr.key_ok = Mock(return_value=True)
    mgr.list_remote = Mock(return_value=["a", "b", "c", "offline"])
    mgr.test_model = Mock(side_effect=["ok 1s", "ok 2s", "ok 3s", "error"])
    mgr.run_bg = lambda job, done: done(job(), None)
    path = tmp_path / "provider_scan.txt"
    with patch("plugins.cerry_models.messagebox") as box, patch(
            "work_capability_window.WorkCapabilityWindow") as window:
        box.askyesnocancel.return_value = choice
        mgr.scan_providers()
        if choice is None:
            mgr.list_remote.assert_not_called()
            assert not path.exists()
            return
        mgr.list_remote.assert_called_once_with("ollama")
        if not choice:
            window.assert_not_called()
            assert "Work:" not in path.read_text(encoding="utf-8")
            return
        window.return_value.test_all.assert_called_once()
        kwargs = window.call_args.kwargs
        a, b, c = kwargs["models"]
        assert [a["label"], b["label"], c["label"]] == ["Known", "ollama: b", "ollama: c"]
        kwargs["on_complete"]([(a, dict(status="passed", protocol="json", elapsed_seconds=4)),
                               (b, dict(status="failed", elapsed_seconds=3))], True)
        assert not mgr._scanning
        report = path.read_text(encoding="utf-8")
        assert "stopped: 1 passed of 2 tested" in report
        assert "Work: PASSED (4s) json" in report
        assert "Work: FAILED (3s)" in report
        assert "Work: NOT TESTED" in report and "Work: SKIPPED" in report
        assert len(catalog([], path, mgr.app.policy)[1]) == 3
