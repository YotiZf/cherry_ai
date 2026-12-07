"""Read-only source previews for the Tk chat."""
import queue
import re
import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, scrolledtext, ttk
from urllib.parse import unquote, urljoin, urlsplit

from public_web import read_prefix


EXTENSIONS = {".pdf", ".md", ".markdown", ".tex", ".latex"}
LINK = re.compile(r"\[([^\]\n]+)\]\((<[^>\n]+>|(?:[^()\s]|\([^()\n]*\))+)\)"
                  r"|https?://[^\s<>\"']+", re.I)


def link_runs(text):
    start = 0
    for match in LINK.finditer(text):
        label, target = match.groups()
        if target:
            target = target.strip("<>")
        else:
            target = match.group().rstrip(".,;:!?]")
            while target.endswith(")") and target.count(")") > target.count("("):
                target = target[:-1]
            label = target
        if not (is_web(target) or Path(target).suffix.lower() in EXTENSIONS):
            continue
        yield text[start:match.start()], None
        yield label, target
        start = match.end() if match[1] else match.start() + len(target)
    yield text[start:], None


def is_web(target):
    return str(target).lower().startswith(("https://", "http://"))


def bind_links(box, callback, color):
    box.tag_configure("source_link", foreground=color, underline=True)
    def click(_event):
        for tag in box.tag_names("current"):
            if tag.startswith("target:"):
                callback(tag[7:])
                break
    box.tag_bind("source_link", "<Button-1>", click)
    box.tag_bind("source_link", "<Enter>", lambda _: box.configure(cursor="hand2"))
    box.tag_bind("source_link", "<Leave>", lambda _: box.configure(cursor=""))


def load_source(target):
    """Fetch only on demand. Return the final address for relative web links."""
    media = ""
    if is_web(target):
        import httpx
        with httpx.stream("GET", target, follow_redirects=True, timeout=15) as reply:
            reply.raise_for_status()
            target = str(reply.url)
            media = reply.headers.get("content-type", "").split(";")[0].lower()
            limit = 32 * 1024 * 1024
            data = read_prefix(reply, limit + 1)
            if len(data) > limit:
                raise ValueError("This download exceeds the 32 MB preview limit.")
            encoding = reply.encoding or "utf-8"
        suffix = Path(urlsplit(target).path).suffix.lower()
    else:
        path = Path(target)
        suffix = path.suffix.lower()
        if suffix not in EXTENSIONS:
            raise ValueError("Choose a PDF, Markdown, or LaTeX file.")
        if suffix == ".pdf":
            return target, "pdf", path
        with path.open("rb") as stream:
            data = stream.read(2_000_001)
        encoding = "utf-8-sig"
    if data.startswith(b"%PDF-") or media == "application/pdf":
        return target, "pdf", data
    if len(data) > 2_000_000:
        raise ValueError("This text exceeds the 2 MB preview limit.")
    if media in ("text/html", "application/xhtml+xml") or (is_web(target) and not media and not suffix):
        from bs4 import BeautifulSoup, NavigableString
        soup = BeautifulSoup(data, "html.parser")
        root = soup.find("main") or soup.find("article") or soup.body or soup
        for item in root.select("script,style,noscript,template,svg,form"):
            item.decompose()
        runs = []
        for node in root.descendants:
            if isinstance(node, NavigableString) and type(node) is NavigableString:
                anchor = node.find_parent("a", href=True)
                url = urljoin(target, anchor["href"]) if anchor else ""
                runs.append((re.sub(r"\s+", " ", str(node)), url if is_web(url) else None))
            elif node.name in ("p", "br", "div", "li", "h1", "h2", "h3", "tr"):
                runs.append(("\n", None))
        return target, "web", runs
    if suffix not in EXTENSIONS and media not in ("text/plain", "text/markdown", "application/x-tex", "text/x-tex"):
        raise ValueError("This file type has no reading preview.")
    return target, "text", data.decode(encoding, errors="replace")


class SourceViewer(ttk.Frame):
    def __init__(self, app, target):
        super().__init__(app.chat_w.frame)
        self.app = app
        self.document = None
        self.poll = None
        self.history = []
        self.place(relwidth=1, relheight=1)
        self.lift()
        bar = ttk.Frame(self)
        bar.pack(fill="x")
        ttk.Button(bar, text="‹ Chat", command=self.destroy).pack(side="left")
        self.back = ttk.Button(bar, text="Back", command=self.go_back)
        self.back.pack(side="left")
        self.address = ttk.Entry(bar)
        self.address.pack(side="left", fill="x", expand=True, padx=4)
        self.address.bind("<Return>", lambda _: self.open(self.address.get().strip()))
        ttk.Button(bar, text="Open", command=lambda: self.open(self.address.get().strip())).pack(side="left")
        ttk.Button(bar, text="Choose file…", command=self.choose).pack(side="left")
        self.body = ttk.Frame(self)
        self.body.pack(fill="both", expand=True)
        self.generation = 0
        self.back.state(["disabled"])
        self.address.focus_set()
        if target:
            self.open(target)
        else:
            ttk.Label(self.body, text="Paste a web address above or choose a PDF, Markdown, or LaTeX file.",
                      padding=16).pack(anchor="w")

    def choose(self):
        path = filedialog.askopenfilename(parent=self, filetypes=[
            ("PDF, Markdown and LaTeX", "*.pdf *.md *.markdown *.tex *.latex")])
        if path:
            self.open(path)

    def reset(self):
        if self.poll is not None:
            self.after_cancel(self.poll)
            self.poll = None
        for child in self.body.winfo_children():
            child.destroy()
        if self.document is not None:
            self.document.close()
            self.document = None
        self._answer_widgets = []
        self.photo = None

    def destroy(self):
        self.reset()
        super().destroy()

    def go_back(self):
        self.history.pop()
        self.open(self.history.pop())

    def open(self, target):
        if not target:
            return
        target = str(target)
        self.reset()
        self.history.append(target)
        self.back.state(["!disabled" if len(self.history) > 1 else "disabled"])
        self.address.delete(0, "end")
        self.address.insert(0, target)
        self.generation += 1
        generation = self.generation
        result = queue.Queue()
        def read():
            try:
                result.put(load_source(target))
            except Exception as exc:
                result.put(exc)
        threading.Thread(target=read, daemon=True).start()
        pending = ttk.Label(self.body, text="Loading…", padding=12)
        pending.pack()
        def finish():
            self.poll = None
            if generation != self.generation:
                return
            try:
                value = result.get_nowait()
            except queue.Empty:
                self.poll = self.after(60, finish)
                return
            pending.destroy()
            try:
                if isinstance(value, Exception):
                    raise value
                self.current, kind, data = value
                self.address.delete(0, "end")
                self.address.insert(0, self.current)
                if kind == "pdf":
                    self.show_pdf(data)
                else:
                    self.show_text(kind, data)
            except Exception as exc:
                self.reset()
                ttk.Label(self.body, text=f"Could not display this source.\n{exc}", padding=12).pack()
            if is_web(target):
                ttk.Button(self.body, text="Open in browser", command=lambda: webbrowser.open(target)).pack(
                    side="bottom", before=self.body.winfo_children()[0])
        self.poll = self.after(10, finish)

    def follow(self, target):
        if is_web(self.current):
            url = urljoin(self.current, target)
            if is_web(url):
                self.open(url)
        else:
            self.open(target if is_web(target) else Path(self.current).parent / unquote(target))

    def show_text(self, kind, data):
        self.chat_w = box = scrolledtext.ScrolledText(self.body, wrap="word", padx=16, pady=12)
        box.pack(fill="both", expand=True)
        original = self.app.chat_w
        box.configure(font=original.cget("font"), bg=original.cget("bg"), fg=original.cget("fg"))
        for tag in ("markdown_heading", "markdown_bold", "markdown_code", "markdown_code_block"):
            if tag not in original.tag_names():
                continue
            for opt in ("font", "background"):
                val = original.tag_cget(tag, opt)
                if val:
                    box.tag_configure(tag, **{opt: val})
        bind_links(box, self.follow, original.tag_cget("link", "foreground"))
        if kind == "web":
            for label, url in data:
                box.insert("end", label, ("source_link", "target:" + url) if url else ())
            if not box.get("1.0", "end").strip():
                box.insert("end", "This page has no readable text. Open it in your browser for the full site.")
        else:
            self.theme_name = self.app.theme_name
            self.status = self.app.status
            path = urlsplit(self.current).path if is_web(self.current) else self.current
            if Path(path).suffix.lower() in (".tex", ".latex"):
                data = re.sub(r"\\begin\{(equation\*?|displaymath)\}(.*?)\\end\{\1\}",
                              lambda m: r"\[" + m[2] + r"\]", data, flags=re.S)
            # Source previews retain table markup and do not own chat table widgets.
            type(self.app).insert_markdown_body(self, data, "bot")
        box.configure(state="disabled")

    def insert_markdown_text(self, *args, **kwargs):
        type(self.app).insert_markdown_text(self, *args, **kwargs)

    def show_pdf(self, data):
        import pymupdf as fitz
        from PIL import Image, ImageTk
        self.document = doc = fitz.open(data) if isinstance(data, Path) else fitz.open(stream=data, filetype="pdf")
        if doc.needs_pass or not len(doc):
            raise ValueError("The PDF is locked or has no pages.")
        controls = ttk.Frame(self.body)
        controls.pack(fill="x")
        canvas = tk.Canvas(self.body, highlightthickness=0)
        scroll = ttk.Scrollbar(self.body, command=canvas.yview)
        scroll.pack(side="right", fill="y")
        canvas.configure(yscrollcommand=scroll.set)
        canvas.pack(fill="both", expand=True)
        index = 0
        def page(delta):
            nonlocal index
            index = max(0, min(len(doc) - 1, index + delta))
            sheet = doc[index]
            scale = min(max(320, self.winfo_width()-32) / max(1, sheet.rect.width),
                        2, 2200 / max(1, sheet.rect.height))
            pix = sheet.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csRGB, alpha=False)
            self.photo = ImageTk.PhotoImage(Image.frombytes("RGB", (pix.width, pix.height), pix.samples), master=canvas)
            canvas.delete("all")
            canvas.create_image(0, 0, anchor="nw", image=self.photo)
            canvas.configure(scrollregion=canvas.bbox("all"))
            canvas.yview_moveto(0)
            position.configure(text=f"Page {index+1} of {len(doc)}")
            prev.state(["disabled" if index == 0 else "!disabled"])
            nxt.state(["disabled" if index == len(doc)-1 else "!disabled"])
        prev = ttk.Button(controls, text="Previous", command=lambda: page(-1))
        position = ttk.Label(controls, padding=4)
        nxt = ttk.Button(controls, text="Next", command=lambda: page(1))
        for widget in (prev, position, nxt):
            widget.pack(side="left")
        canvas.bind("<MouseWheel>", lambda e: canvas.yview_scroll(-int(e.delta / 120), "units"))
        page(0)
