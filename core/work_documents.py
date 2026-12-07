"""Document tools for a work task's captured workspace and approved task folder."""
import os
import tempfile
from pathlib import Path

import doc_manager
import file_engine
import local_agent_engine as files
from work_evidence import validate_export


def search_workspace(workspace, query):
    """List or search eligible indexed documents. Reuse study notes without a model call."""
    if not isinstance(query, str) or len(query) > 4000:
        raise ValueError("Provide a search query of up to 4,000 characters.")
    query = query.strip()
    sources = dict(workspace.sources())
    excluded = set(workspace.excluded)
    eligible = []
    for record in workspace.index.records:
        source = sources.get(record.label)
        parts = Path(record.rel).parts
        if (record.status != "ok" or record.key in excluded or source is None
                or record.path != Path(source) / record.rel
                or any(files.protected_name(p) or p.lower() in files.SKIP_DIRS for p in parts)):
            excluded.add(record.key)
        else:
            eligible.append(record.key)
    if not query:
        return {"documents": eligible[:100], "total": len(eligible)}
    hits = workspace.index.search(query, k=5, excluded=excluded)
    excerpts = [{"document": h["key"], "page": h.get("page"), "text": h["text"][:2400]} for h in hits]
    keys = [h["key"] for h in hits] or (eligible if len(eligible) == 1 else [])
    memory = workspace.index.memory
    notes = memory.study_notes(keys, limit=2) if keys and memory else []
    return {"excerpts": excerpts, "saved_study_notes": [
        {"document": h["key"], "text": h["text"]} for h in notes
    ]}


def read_document(path, offset=0):
    """Read the next part of a task-folder document using Cherry's installed extractors."""
    if type(offset) is not int or offset < 0:
        raise ValueError("Use a nonnegative integer for the document offset.")
    path = Path(path)
    if not path.is_file():
        raise ValueError("Choose a document file in the task folder.")
    pages, status, note = doc_manager.extract_pages(path)
    if status != "ok":
        raise ValueError(f"Cannot read {path.name}: {note or status}")
    text = "\n\n".join((f"Page {page}\n" if page else "") + body for page, body in pages)
    if offset > len(text):
        raise ValueError(f"Document ends at character {len(text)}.")
    end = offset + 12000
    return {"source": path.name, "text": text[offset:end], "next_offset": end if end < len(text) else None}


def export_document(path, content):
    """Render a new document and publish the completed file without replacing an existing one."""
    path = Path(path)
    writers = {".pdf": file_engine.make_pdf, ".docx": file_engine.make_docx, ".xlsx": file_engine.make_xlsx}
    write = writers.get(path.suffix.lower())
    if write is None:
        raise ValueError("Choose a .pdf, .docx, or .xlsx output file.")
    if not isinstance(content, str) or not content.strip() or len(content) > files.MAX_FILE_BYTES:
        raise ValueError(f"Supply document content of 1 to {files.MAX_FILE_BYTES:,} characters.")
    if path.exists():
        raise FileExistsError(f"File already exists: {path.name}")
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".cherry-export-") as directory:
        rendered = Path(directory) / path.name
        try:
            write(content, rendered)
        except ImportError as exc:
            raise ValueError(f"Cannot export {path.suffix}: install {exc.name}.") from exc
        if path.exists():
            raise FileExistsError(f"File already exists: {path.name}")
        validate_export(rendered)
        # Windows rename and POSIX hard-link creation each fail if the destination now exists.
        if os.name == "nt":
            rendered.rename(path)
        else:
            os.link(rendered, path)
    return {"saved": str(path)}
