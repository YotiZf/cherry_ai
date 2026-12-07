# -*- coding: utf-8 -*-
"""
Created on Thu Oct 29 14:50:36 2026

@author: panaj
"""

import math
import re
import tkinter as tk
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from tkinter import ttk, scrolledtext

if __package__:
    from .file_scan import iter_files
else:
    from file_scan import iter_files

TEXT_EXT = {".txt", ".md", ".py", ".r", ".csv", ".tsv", ".json", ".yaml", ".yml",
            ".log", ".tex", ".html", ".ini", ".cfg", ".sh", ".ipynb"}
SUPPORTED = TEXT_EXT | {".pdf", ".docx"}
SKIP_DIRS = {"__pycache__", "node_modules", "venv", ".venv"}
MAX_FILE_MB = 30


def tokenize(text):
    return re.findall(r"\w+", text.lower())


def extract_pages(path: Path):
    """Return (pages, status, note). pages = [(page_number_or_None, text)]."""
    ext = path.suffix.lower()
    try:
        size = path.stat().st_size
    except OSError as e:
        return [], "error", str(e)
    if size > MAX_FILE_MB * 1024 * 1024:
        return [], "too_large", f"{size / 1e6:.1f} MB (limit {MAX_FILE_MB} MB)"
    if ext not in SUPPORTED:
        return [], "unsupported", f"File type '{ext or 'none'}' is not read"
    try:
        if ext == ".pdf":
            try:
                import pymupdf
                with pymupdf.open(path) as pdf:
                    if pdf.needs_pass:
                        return [], "error", "Password-protected PDF. Attach an unlocked copy."
                    total = len(pdf)
                    pages = [(p.number + 1, p.get_text()) for p in pdf]
            except Exception:
                from pypdf import PdfReader
                reader = PdfReader(str(path))
                if reader.is_encrypted and not reader.decrypt(""):
                    return [], "error", "Password-protected PDF. Attach an unlocked copy."
                total = len(reader.pages)
                pages = [(i + 1, pg.extract_text() or "") for i, pg in enumerate(reader.pages)]
            pages = [(n, t) for n, t in pages if t.strip()]
            if not pages:
                return [], "empty", f"{total} pages, no extractable text (scanned PDF?)"
            return pages, "ok", f"{total} pages"
        if ext == ".docx":
            try:
                from docx import Document
            except ImportError:
                return [], "error", "python-docx is not installed"
            doc = Document(str(path))
            text = "\n".join(p.text for p in doc.paragraphs)
            for table in doc.tables:
                for row in table.rows:
                    text += "\n" + " | ".join(c.text for c in row.cells)
            pages = [(None, text)]
        else:
            pages = [(None, path.read_text(encoding="utf-8", errors="ignore"))]
    except Exception as e:
        return [], "error", f"{type(e).__name__}: {str(e)[:100]}"
    if not any(t.strip() for _, t in pages):
        return [], "empty", "File contains no text"
    return pages, "ok", ""


def read_full_text(path: Path) -> str:
    pages, status, _ = extract_pages(Path(path))
    return "\n".join(t for _, t in pages) if status == "ok" else ""


def preview_text(path: Path, limit=8000):
    pages, status, note = extract_pages(Path(path))
    if status != "ok":
        return f"[{status}] {note}"
    out = []
    for n, t in pages:
        out.append((f"--- page {n} ---\n" if n else "") + t)
    text = "\n\n".join(out)
    return text[:limit] + ("\n\n[... preview truncated ...]" if len(text) > limit else "")


@dataclass
class ScanRecord:
    key: str
    label: str
    rel: str
    path: Path
    status: str = "ok"
    note: str = ""
    size: int = 0
    chars: int = 0
    chunks: int = 0


class DocumentIndex:
    def __init__(self, memory=None, sources=()):
        self.memory = memory
        self.records = memory.records(sources) if memory else []
        self._chunks = None if memory else []
        self._postings = {}
        self.avg_len = 1.0

    @property
    def df(self):
        """Document frequencies for consumers of the in-memory index."""
        return Counter({term: len(ids) for term, ids in self._postings.items()})

    @property
    def chunks(self):
        if self._chunks is None:
            keys = {r.key for r in self.records}
            with self.memory.connect() as db:
                chunks = []
                for key, name, page, text in db.execute("SELECT key,name,page,text FROM passages ORDER BY rowid"):
                    if key in keys:
                        words = tokenize(text)
                        chunks.append((key, name, page, text, Counter(words), len(words)))
                self._chunks = chunks
        return self._chunks

    def full_text(self, path):
        if self.memory:
            record = next(r for r in self.records if r.path == Path(path))
            _, pages = self.memory.document(record.key)
            return "\n\n".join((f"Page {page}\n" if page else "") + text for page,text in pages)
        return read_full_text(path)

    def build(self, sources, chunk_words=220, overlap=40, selected_keys=None):
        """sources: list of (label, folder). Hidden files/folders (e.g. .env) are never read."""
        if self.memory:
            self.memory.refresh(sources, extract_pages, chunk_words, overlap, SKIP_DIRS, MAX_FILE_MB, selected_keys=selected_keys)
            self.records = self.memory.records(sources)
            self._chunks = None
            return
        records, chunks = [], []
        for label, folder in sources:
            folder = Path(folder)
            for path in iter_files(folder, lambda name: name in SKIP_DIRS or name.startswith(".")):
                rel = path.relative_to(folder)
                pages, status, note = extract_pages(path)
                try:
                    size = path.stat().st_size
                except OSError:
                    size = 0
                rec = ScanRecord(key=f"{label}/{rel.as_posix()}", label=label, rel=rel.as_posix(),
                                 path=path, status=status, note=note, size=size)
                step = chunk_words - overlap
                for page_no, text in pages:
                    rec.chars += len(text)
                    words = text.split()
                    for i in range(0, len(words), step):
                        piece = " ".join(words[i:i + chunk_words])
                        toks = tokenize(piece)
                        if toks:
                            chunks.append((rec.key, path.name, page_no, piece, Counter(toks), len(toks)))
                            rec.chunks += 1
                        if i + chunk_words >= len(words):
                            break
                records.append(rec)
        postings = {}
        for index, chunk in enumerate(chunks):
            for term in chunk[4]:
                postings.setdefault(term, []).append(index)
        avg = (sum(c[5] for c in chunks) / len(chunks)) if chunks else 1.0
        self.records, self._chunks, self._postings, self.avg_len = records, chunks, postings, avg

    def active_files(self, excluded=()):
        return [r.rel for r in self.records if r.status == "ok" and r.key not in excluded]

    def search(self, query, k=6, excluded=()):
        if self.memory:
            return self.memory.search(query, self.records, k, excluded)
        q = set(tokenize(query))
        chunks = self.chunks
        n = len(chunks)
        if not q or n == 0:
            return []
        k1, b = 1.5, 0.75
        candidates = set()
        weights = {}
        for term in q:
            ids = self._postings.get(term, ())
            if ids:
                candidates.update(ids)
                weights[term] = math.log(1 + (n - len(ids) + 0.5) / (len(ids) + 0.5))
        scored = []
        for index in sorted(candidates):
            key, name, page, text, tf, length = chunks[index]
            if key in excluded:
                continue
            s = 0.0
            for t, idf in weights.items():
                f = tf.get(t)
                if f:
                    s += idf * f * (k1 + 1) / (f + k1 * (1 - b + b * length / self.avg_len))
            if s > 0:
                scored.append((s, key, name, page, text))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [{"score": s, "key": key, "file": name, "page": page, "text": text}
                for s, key, name, page, text in scored[:k]]


class DocumentPanel(tk.Toplevel):
    """Table of all files: tick/untick to include them, see scan problems, preview text."""

    def __init__(self, parent, get_state, set_excluded, rescan, open_docs, review=None, ask=None,
                 add_documents=None, from_chat=None):
        super().__init__(parent)
        self.title("Documents")
        self.geometry("900x460")
        self.get_state, self.set_excluded = get_state, set_excluded
        self.rescan, self.open_docs = rescan, open_docs
        self._recs = {}

        self.summary = tk.StringVar()
        header = ttk.Frame(self, padding=6)
        header.pack(fill="x")
        if add_documents:
            ttk.Button(header, text="Add documents…", command=add_documents).pack(side="left", padx=2)
        if from_chat:
            ttk.Button(header, text="Add from this chat…", command=from_chat).pack(side="left", padx=2)
        ttk.Label(header, textvariable=self.summary, padding=6).pack(side="left")

        cols = ("use", "file", "status", "detail", "chunks")
        self.tree = ttk.Treeview(self, columns=cols, show="headings", selectmode="extended")
        for c, text, width in (("use", "Use", 50), ("file", "File", 330), ("status", "Status", 90),
                               ("detail", "Detail", 320), ("chunks", "Chunks", 60)):
            self.tree.heading(c, text=text)
            self.tree.column(c, width=width, anchor="center" if c in ("use", "chunks") else "w")
        self.tree.tag_configure("bad", foreground="#b3261e")
        self.tree.tag_configure("off", foreground="#888888")
        self.tree.pack(fill="both", expand=True, padx=6)
        self.tree.bind("<Button-1>", self._on_click)
        self.tree.bind("<Double-1>", lambda e: self.preview())

        bar = ttk.Frame(self, padding=6)
        bar.pack(fill="x")
        ttk.Button(bar, text="Select all", command=self.select_all).pack(side="left", padx=2)
        ttk.Button(bar, text="Select none", command=self.select_none).pack(side="left", padx=2)
        ttk.Button(bar, text="Preview", command=self.preview).pack(side="left", padx=2)
        def selected_action(action):
            def invoke():
                sel = self.tree.selection()
                if sel:
                    action(sel[0])
                else:
                    self.summary.set("Select a document first.")
            return invoke
        if ask:
            ttk.Button(bar, text="Ask a question", command=selected_action(ask)).pack(side="left", padx=2)
        if review:
            ttk.Button(bar, text="Review whole document", command=selected_action(review)).pack(side="left", padx=2)
        ttk.Button(bar, text="Re-scan", command=lambda: self.rescan(selected_keys=list(self.tree.selection()))).pack(side="left", padx=2)
        ttk.Button(bar, text="Open folder", command=self.open_docs).pack(side="left", padx=2)
        ttk.Label(bar, text="Click the box to include/exclude a file. Double-click previews it.",
                  foreground="#666").pack(side="right")
        self.refresh()

    def refresh(self):
        index, excluded = self.get_state()
        self._recs = {r.key: r for r in index.records}
        self.tree.delete(*self.tree.get_children())
        ok = included = 0
        for r in index.records:
            if r.status == "ok":
                ok += 1
                used = r.key not in excluded
                included += used
                mark, tag = ("☑" if used else "☐"), ("" if used else "off")
            else:
                mark, tag = "–", "bad"
            self.tree.insert("", "end", iid=r.key, tags=(tag,),
                             values=(mark, f"[{r.label}] {r.rel}", r.status, r.note, r.chunks))
        self.summary.set(f"{len(index.records)} files found, {ok} readable, {included} included, "
                         f"{len(index.records) - ok} skipped or unreadable.")

    def _on_click(self, event):
        if self.tree.identify_region(event.x, event.y) != "cell":
            return
        if self.tree.identify_column(event.x) != "#1":
            return
        row = self.tree.identify_row(event.y)
        rec = self._recs.get(row)
        if rec and rec.status == "ok":
            _, excluded = self.get_state()
            excluded ^= {row}
            self.set_excluded(excluded)
            self.refresh()

    def select_all(self):
        self.set_excluded(set())
        self.refresh()

    def select_none(self):
        index, _ = self.get_state()
        self.set_excluded({r.key for r in index.records if r.status == "ok"})
        self.refresh()

    def preview(self):
        sel = self.tree.selection()
        rec = self._recs.get(sel[0]) if sel else None
        if not rec:
            return
        from source_viewer import EXTENSIONS
        if Path(rec.path).suffix.lower() in EXTENSIONS and hasattr(self.master, "open_source"):
            self.master.open_source(rec.path)
            self.master.lift()
            return
        win = tk.Toplevel(self)
        win.title(f"Preview - {rec.rel}")
        win.geometry("720x480")
        box = scrolledtext.ScrolledText(win, wrap="word")
        box.pack(fill="both", expand=True)
        try:
            text = self.get_state()[0].full_text(rec.path) if rec.status == "ok" else rec.note
        except (ValueError, OSError, StopIteration) as exc:
            text = str(exc)
        box.insert("1.0", text[:8000] + ("\n[Preview truncated]" if len(text)>8000 else ""))
        box.config(state="disabled")
