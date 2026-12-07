import threading
import time
import tkinter as tk
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from tkinter import scrolledtext, ttk

import pytest

from source_viewer import SourceViewer, link_runs


def test_link_labels_and_punctuation():
    links = link_runs("See [my notes](<two words.md>) or https://example.org/A_(B).")
    assert [(label, url) for label, url in links if url] == [
        ("my notes", "two words.md"), ("https://example.org/A_(B)", "https://example.org/A_(B)")]


def test_viewer_navigation(tmp_path):
    pdf = pytest.importorskip("pymupdf")
    from ai_workspace_voice import App
    (tmp_path / "notes.md").write_text("# Notes\n[Paper](paper.pdf)")
    (tmp_path / "math.tex").write_text(r"\begin{equation}\frac{1}{2}\end{equation}")
    (tmp_path / "index.html").write_text('<main><a href="paper.pdf">Paper</a></main>')
    with pdf.open() as doc:
        doc.new_page()
        doc.new_page()
        doc.save(tmp_path / "paper.pdf")
    app = App.__new__(App)
    try:
        tk.Tk.__init__(app)
    except tk.TclError:
        pytest.skip("Tk display unavailable")
    app.withdraw()
    app.theme_name = "light"
    app.status = tk.StringVar(app)
    app.chat_w = scrolledtext.ScrolledText(app)
    app.chat_w.pack()
    app.chat_w.tag_configure("link", foreground="blue")
    app.chat_w.insert("end", "Conversation")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            view = SourceViewer(app, str(tmp_path / "notes.md"))

            def loaded():
                deadline = time.monotonic() + 30
                while view.poll is not None and time.monotonic() < deadline:
                    app.update()
                    time.sleep(.01)
                assert view.poll is None
                for item in view.body.winfo_children():
                    if isinstance(item, ttk.Label):
                        assert not item.cget("text").startswith("Could not"), item.cget("text")

            loaded()
            assert view.chat_w.tag_ranges("target:paper.pdf")
            view.follow("paper.pdf")
            loaded()
            controls = view.body.winfo_children()[0]
            prev, position, nxt = controls.winfo_children()
            nxt.invoke()
            assert position.cget("text") == "Page 2 of 2"
            view.go_back()
            loaded()
            view.open(tmp_path / "math.tex")
            loaded()
            assert any(isinstance(w, tk.Label) and w.cget("image") for w in view._answer_widgets)
            base = f"http://127.0.0.1:{server.server_port}/"
            view.open(base + "index.html")
            loaded()
            assert view.chat_w.tag_ranges("target:" + base + "paper.pdf")
            view.follow("paper.pdf")
            loaded()
            assert len(view.document) == 2
            view.destroy()
            assert app.chat_w.get("1.0", "end-1c") == "Conversation"
        finally:
            server.shutdown()
            app.destroy()
