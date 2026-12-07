"""Regression for workspace creation through the ingestion plugin wrapper."""
import ast
from pathlib import Path
from types import SimpleNamespace


def test_ingest_forwards_workspace_creation_options():
    source = Path(__file__).resolve().parents[1] / "plugins" / "cerry_ingest.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    wrapper = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "load_ws")
    calls = []
    def original(app, name, chat_id, **kwargs):
        calls.append((name, chat_id, kwargs, app._ing_auto))
        return "created"
    namespace = {"original_load": original}
    exec(compile(ast.Module(body=[wrapper], type_ignores=[]), str(source), "exec"), namespace)
    app = SimpleNamespace()
    assert namespace["load_ws"](app, "Research", project_folder="project") == "created"
    assert calls == [("Research", None, {"project_folder": "project"}, True)]
    assert app._ing_auto is False
