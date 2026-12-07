from unittest.mock import patch

import pytest

import work_documents
import workspace


def test_search_limits_results_to_current_included_sources_and_uses_notes(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace.Workspace, "ROOT", tmp_path)
    ws = workspace.Workspace("documents")
    linked = tmp_path / "linked"
    linked.mkdir()
    (linked / "old.txt").write_text("deadline from an unlinked folder")
    for name in ("brief.txt", "hidden.txt", "secrets.txt"):
        (ws.docs / name).write_text("the deadline is Friday")
    ws.cfg["folder"] = str(linked)
    ws.reindex()
    ws.cfg["excluded"] = ["documents/hidden.txt"]
    ws.cfg["folder"] = ""
    mem = ws.index.memory
    mem.review("documents/brief.txt", mem.STUDY_PROMPT, lambda *_: "Friday", lambda _: None)
    assert work_documents.search_workspace(ws, "") == {"documents": ["documents/brief.txt"], "total": 1}
    result = work_documents.search_workspace(ws, "deadline")
    assert [row["document"] for row in result["excerpts"]] == ["documents/brief.txt"]
    assert "Friday" in result["saved_study_notes"][0]["text"]


def test_document_pagination_reconstructs_complete_text(tmp_path):
    path = tmp_path / "example.txt"
    content = "abc" * 8001
    path.write_text(content)
    chunks = []
    offset = 0
    while offset is not None:
        page = work_documents.read_document(path, offset)
        chunks.append(page["text"])
        offset = page["next_offset"]
    assert len(chunks) == 3
    assert "".join(chunks) == content
    with pytest.raises(ValueError):
        work_documents.read_document(path, -1)


def test_export_publishes_only_completed_new_document(tmp_path):
    path = tmp_path / "output" / "report.pdf"
    def fail(_content, temp):
        temp.write_bytes(b"partial")
        raise ValueError("renderer failed")
    with patch.object(work_documents.file_engine, "make_pdf", fail), pytest.raises(ValueError):
        work_documents.export_document(path, "Report")
    assert not path.exists()
    assert not list(path.parent.iterdir())
    assert work_documents.export_document(path, "Report") == {"saved": str(path)}
    before = path.read_bytes()
    with pytest.raises(FileExistsError):
        work_documents.export_document(path, "Second report")
    assert path.read_bytes() == before and before.startswith(b"%PDF")
    from pypdf import PdfReader
    assert "Report" in PdfReader(path).pages[0].extract_text()


def test_export_preserves_target_created_during_rendering(tmp_path):
    path = tmp_path / "report.pdf"
    def competing_writer(content, temp):
        temp.write_text(content)
        path.write_text("Another writer finished first")
    with patch.object(work_documents.file_engine, "make_pdf", competing_writer), pytest.raises(FileExistsError):
        work_documents.export_document(path, "My report")
    assert path.read_text() == "Another writer finished first"
