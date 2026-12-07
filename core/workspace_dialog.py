"""Choose how a new workspace connects to local files."""
import re
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, simpledialog, ttk


class NewWorkspaceDialog(simpledialog.Dialog):
    def __init__(self, parent, root):
        self.root = root
        super().__init__(parent, "New workspace")

    def body(self, master):
        style = ttk.Style(self)
        bg = style.lookup("TFrame", "background") or self.master.cget("background")
        fg = style.lookup("TLabel", "foreground") or "#202124"
        field = style.lookup("TEntry", "fieldbackground") or bg
        self.configure(background=bg)
        # simpledialog creates a plain Tk frame, outside the ttk theme.
        master.configure(background=bg, padx=12, pady=10)
        style.configure("Workspace.TRadiobutton", background=bg, foreground=fg,
                        padding=(0, 5), indicatorbackground=field)
        style.map("Workspace.TRadiobutton", background=[("active", bg)],
                  foreground=[("active", fg)])
        style.configure("Workspace.TEntry", foreground=fg, fieldbackground=field, padding=7)
        style.map("Workspace.TEntry", foreground=[("disabled", fg)],
                  fieldbackground=[("disabled", bg)])
        ttk.Label(master, text="Create a workspace", font=("Segoe UI", 14, "bold")).pack(anchor="w")
        ttk.Label(master, text="Keep related chats and documents together.",
                  style="Muted.TLabel").pack(anchor="w", pady=(4, 18))
        self.name = tk.StringVar(master)
        self.mode = tk.StringVar(master, value="default")
        self.folder = tk.StringVar(master)
        self.error = tk.StringVar(master)
        ttk.Label(master, text="Workspace name").pack(anchor="w")
        name = ttk.Entry(master, textvariable=self.name, width=48, style="Workspace.TEntry")
        name.pack(fill="x", pady=(2, 8))
        ttk.Radiobutton(master, text="Default workspace", variable=self.mode, value="default", style="Workspace.TRadiobutton",
                        command=self.update_mode).pack(anchor="w")
        ttk.Radiobutton(master, text="Work in a directory", variable=self.mode, value="directory", style="Workspace.TRadiobutton",
                        command=self.update_mode).pack(anchor="w")
        ttk.Label(master, text="Default stores documents in Cherry. A directory links an existing folder.",
                  style="Muted.TLabel", wraplength=410).pack(anchor="w", pady=(4, 8))
        row = ttk.Frame(master)
        row.pack(fill="x", pady=6)
        self.path = ttk.Entry(row, textvariable=self.folder, style="Workspace.TEntry")
        self.path.pack(side="left", fill="x", expand=True)
        self.browse = ttk.Button(row, text="Browse...", command=self.choose)
        self.browse.pack(side="right", padx=(6, 0))
        ttk.Label(master, textvariable=self.error, wraplength=410).pack(anchor="w")
        self.update_mode()
        return name

    def buttonbox(self):
        row = ttk.Frame(self, padding=(20, 12))
        row.pack(fill="x")
        ttk.Button(row, text="Cancel", command=self.cancel).pack(side="right")
        ttk.Button(row, text="Create workspace", command=self.ok, style="Accent.TButton").pack(side="right", padx=6)
        self.bind("<Return>", self.ok)
        self.bind("<Escape>", self.cancel)

    def update_mode(self):
        state = "normal" if self.mode.get() == "directory" else "disabled"
        self.path.configure(state=state)
        self.browse.configure(state=state)
        self.error.set("")

    def choose(self):
        path = filedialog.askdirectory(parent=self, title="Choose project directory", mustexist=True)
        if path:
            self.folder.set(path)
            if not self.name.get().strip():
                self.name.set(Path(path).name)

    def validate(self):
        name = re.sub(r"[^\w\- ]", "", self.name.get()).strip()
        if not name:
            self.error.set("Enter a workspace name using letters, numbers, spaces, underscores, or hyphens.")
            return False
        if (self.root / name).exists():
            self.error.set("A workspace with this name already exists.")
            return False
        folder = None
        if self.mode.get() == "directory":
            try:
                raw = self.folder.get().strip()
                if not raw:
                    raise ValueError
                path = Path(raw).expanduser().resolve(strict=True)
                if not path.is_dir():
                    raise ValueError
                folder = str(path)
            except (OSError, RuntimeError, ValueError):
                self.error.set("Choose an existing project directory.")
                return False
        self.selection = name, folder
        return True

    def apply(self):
        self.result = self.selection
