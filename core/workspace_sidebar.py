"""Chat navigation, application menus and panels for installed plugin controls."""
import tkinter as tk
from tkinter import ttk

SECTIONS = {
    "Response settings": ("Response settings", "Adjust writing style, reply speed, web search and time limits."),
    "Memory": ("Memory and notes", "Choose what Cherry remembers across chats and workspaces."),
    "Workspace settings": ("Workspace and document sources", "Choose which documents to use and edit workspace instructions."),
    "Model settings": ("Models and routing", "Manage providers, fallback models and local-only access."),
    "Token control": ("Token usage and limits", "Control how much context Cherry sends to a model."),
    "Display": ("Appearance and text size", "Change the theme, text size and what appears in replies."),
    "Notifications": ("Notifications and system tray", "Choose when Cherry alerts you and what happens when you close the window."),
    "Audio and voice": ("Voice and transcription settings", "Choose a voice, microphone language and transcription model."),
}

class WorkspaceSidebar:
    def __init__(self, app, settings, save):
        self.app, self.settings, self.save = app, settings, save
        width = settings.get("sidebar_width", 268)
        self.width = max(200, min(460, width)) if isinstance(width, int) else 268
        self.panel = ttk.Frame(app, width=self.width, style="Sidebar.TFrame")
        self.panel.pack(side="left", fill="y")
        self.panel.pack_propagate(False)
        self.rail = ttk.Frame(app, width=5, cursor="sb_h_double_arrow", style="Sidebar.TFrame")
        self.rail.pack(side="left", fill="y")
        self.toggle = ttk.Button(app, text="‹", width=2, style="Toggle.Quiet.TButton", command=self.toggle_panel)
        self.preview = False
        self.hover_job = None
        for widget in (self.rail, self.toggle):
            widget.bind("<Enter>", self.schedule_preview)
        app.bind("<Leave>", self.schedule_close, add="+")
        self.rail.bind("<ButtonPress-1>", self.start_drag)
        self.rail.bind("<B1-Motion>", self.drag)
        self.rail.bind("<ButtonRelease-1>", self.finish_drag)
        self.navigation = ttk.Frame(self.panel, padding=(12, 12, 6, 8), style="Sidebar.TFrame")
        self.navigation.pack(fill="both", expand=True)
        self.sections = {}
        self.rows = []
        self.menubar = tk.Menu(app)
        self.menus = {}
        for title in ("File", "Edit", "Functions", "Tools"):
            menu = tk.Menu(self.menubar, tearoff=False)
            self.menubar.add_cascade(label=title, menu=menu)
            self.menus[title] = menu
        app.configure(menu=self.menubar)
        self.documents = tk.Menu(self.menus["File"], tearoff=False)
        self._history_caches = {}
        self.expanded = set()
        self.rows_by_id = {}
        self.collapsed = False
        if settings.get("sidebar_collapsed"):
            self.set_collapsed(True)

    def build_navigation(self, temporary_chat, open_documents):
        app, nav = self.app, self.navigation
        file = self.menus["File"]
        for label, fn in (("New chat", app.new_chat), ("Temporary chat", temporary_chat),
                          ("Search chats…", self.search_chats), ("New workspace…", app.new_ws),
                          ("All workspaces…", self.show_all_workspaces)):
            file.add_command(label=label, command=fn)
        file.add_cascade(label="Documents", menu=self.documents)
        file.add_separator()
        for label, fn in (("Manage workspace documents…", app.open_doc_panel),
                          ("Open documents folder", open_documents), ("Link a folder…", app.link_folder),
                          ("Re-scan documents…", app.choose_document_scan)):
            self.documents.add_command(label=label, command=fn)

        for label, fn, style in (("＋   New chat", app.new_chat, "NewChat"),
                                 ("⌕    Search chats", self.search_chats, "Sidebar"),
                                 ("◌    Temporary chat", temporary_chat, "Sidebar")):
            ttk.Button(nav, text=label, command=fn, style=style + ".TButton").pack(fill="x", pady=2)
        heading = ttk.Frame(nav, style="Sidebar.TFrame")
        heading.pack(fill="x", pady=(16, 4))
        ttk.Label(heading, text="Workspaces", style="Section.TLabel").pack(side="left", padx=6)
        ttk.Button(heading, text="Show all", style="Small.TButton", command=self.show_all_workspaces).pack(side="right")
        ttk.Button(nav, text="Find a tool       Ctrl+K", style="Sidebar.TButton",
                   command=self.find_action).pack(side="bottom", fill="x", pady=(6, 0))
        tree = self.tree = ttk.Treeview(nav, show="tree", selectmode="browse", style="Chats.Treeview")
        tree.column("#0", minwidth=40, width=120, stretch=True)
        scroll = ttk.Scrollbar(nav, command=tree.yview, style="Slim.Vertical.TScrollbar")
        scroll.pack(side="right", fill="y")
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(fill="both", expand=True)
        tree.bind("<ButtonRelease-1>", self.open_row)
        tree.bind("<Return>", self.open_row)
        tree.bind("<Delete>", self.delete_current)

    def apply_theme(self, t):
        s = ttk.Style(self.app)
        s.configure("Toggle.Quiet.TButton", font=("Segoe UI", 14), padding=(2, 0))
        s.configure("Sidebar.TFrame", background=t["panel"])
        s.configure("Section.TLabel", background=t["panel"], foreground=t["muted"], font=("Segoe UI", 10, "bold"))
        for name, bg, fg, font in (("Sidebar", "panel", "fg", ("Segoe UI", 10)),
                                   ("NewChat", "select", "link", ("Segoe UI", 10, "bold")),
                                   ("Small", "panel", "link", ("Segoe UI", 9))):
            style = name + ".TButton"
            s.configure(style, anchor="w", background=t[bg], foreground=t[fg], font=font,
                        padding=(8, 6), borderwidth=0, relief="flat", width=0)
            s.map(style, background=[("active", t["btn_active"])])
        tree = self.tree
        s.layout("Chats.Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
        s.configure("Chats.Treeview", background=t["panel"], fieldbackground=t["panel"],
                    rowheight=max(30, round(self.app.winfo_fpixels("24p"))), font=("Segoe UI", 10), indent=14)
        tree.tag_configure("workspace", font=("Segoe UI", 10, "bold"))
        tree.tag_configure("section", foreground=t["muted"], font=("Segoe UI", 10, "bold"))
        tree.tag_configure("more", foreground=t["link"], font=("Segoe UI", 9))
        tree.tag_configure("active", foreground=t["link"])

    def delete_current(self, _event):
        app = self.app
        if self.rows_by_id.get(self.tree.focus()) == ("chat", app.ws.name, app.chat["id"]):
            app.delete_chat()
        return "break"

    def open_row(self, event):
        tree, app = self.tree, self.app
        if event.keysym == "Return":
            row = tree.focus()
        else:
            row = tree.identify_row(event.y)
            if "indicator" in tree.identify_element(event.x, event.y):
                return
        if row not in self.rows_by_id:
            return
        kind, owner, cid = self.rows_by_id[row]
        if kind == "more":
            self.expanded.symmetric_difference_update({owner})
        elif not app.guard_busy(browse=True):
            if owner != app.ws.name:
                app.load_ws(owner, cid)
                return
            if cid and cid != app.chat["id"]:
                chat = app.ws.load_chat(cid)
                app.drop_empty_chat()
                app.set_chat(chat)
                return
        self.refresh()

    def refresh(self):
        from workspace import chat_history
        tree, app = self.tree, self.app
        groups, recent = chat_history(self.settings.get("recent_chat_locations", []), self._history_caches)
        current = (app.ws.name, app.chat["id"])
        top = tree.yview()[0]
        collapsed = {owner for row, (kind, owner, _) in self.rows_by_id.items()
                     if kind == "workspace" and not tree.item(row, "open")}
        tree.delete(*tree.get_children())
        self.rows_by_id.clear()
        selected = None

        def add(kind, owner, cid, title, parent=""):
            nonlocal selected
            active = (owner, cid) == current
            tags = (kind, "active") if active else (kind,)
            if kind == "chat" and (owner, cid) in app._background_replies:
                title = "●   " + title
            row = tree.insert(parent, "end", text=title, tags=tags, open=owner not in collapsed)
            self.rows_by_id[row] = kind, owner, cid
            if active and not selected:
                selected = row
            return row

        for owner, chats in groups.items():
            parent = add("workspace", owner, None, owner)
            expanded = owner in self.expanded
            for cid, title in chats if expanded else chats[:4]:
                add("chat", owner, cid, title, parent)
            if len(chats) > 4:
                add("more", owner, None, "Show less" if expanded else f"Show {len(chats) - 4} more", parent)
        tree.insert("", "end", text="Recent chats", tags=("section",))
        for (owner, cid), title in recent:
            add("chat", owner, cid, title if owner == app.ws.name else f"{title}  ·  {owner}")
        if selected:
            tree.selection_set(selected)
            tree.focus(selected)
        tree.yview_moveto(top)

    def tool_row(self, title):
        """Keep plugin widgets alive in a reusable settings or tool window."""
        if title not in self.sections:
            win = tk.Toplevel(self.app)
            win.withdraw()
            heading, hint = SECTIONS.get(title, (title, ""))
            win.title(f"Cherry · {heading}")
            header = ttk.Frame(win, padding=(14, 12, 14, 8))
            header.pack(fill="x")
            ttk.Label(header, text=heading, font=("Segoe UI", 13, "bold")).pack(anchor="w")
            if hint:
                ttk.Label(header, text=hint, style="Muted.TLabel", wraplength=500).pack(anchor="w", pady=(4, 0))
            win.bind("<Escape>", lambda _: win.withdraw())
            win.protocol("WM_DELETE_WINDOW", win.withdraw)
            self.sections[title] = win
        row = ttk.Frame(self.sections[title], padding=(12, 4))
        row.pack(fill="x")
        self.rows.append(row)
        return row

    def open_section(self, title):
        win = self.sections[title]
        win.deiconify()
        win.lift()

    def finish_tools(self):
        app = self.app
        file, edit, functions, tools = self.menus.values()
        documents = self.documents
        edit.add_command(label="Rename chat…", command=app.rename_chat)
        edit.add_command(label="Delete chat…", command=app.delete_chat)
        documents.add_command(label="Preview sources…", command=app.open_source)
        documents.add_separator()
        documents.add_command(label="Attach files to current chat…", command=app.attach)
        if getattr(app, "_chat_memory", None) is not None:
            documents.add_command(label="Manage chat documents…", command=app._chat_memory.panel)
        edit.add_separator()
        def edit_focus(event):
            widget = app.focus_get()
            if widget is not None:
                widget.event_generate(event)
        for label in ("Cut", "Copy", "Paste", "Select All"):
            edit.add_command(label=label, command=lambda e=label.replace(" ", ""): edit_focus("<<" + e + ">>"))

        buttons = {}
        keywords = {}
        for row in self.rows:
            title = next(name for name, window in self.sections.items() if row.master is window)
            for widget in row.winfo_children():
                if isinstance(widget, (ttk.Button, ttk.Label, ttk.Checkbutton)):
                    label = str(widget.cget("text"))
                    keywords.setdefault(title, []).append(label)
                    if isinstance(widget, ttk.Button):
                        buttons[label] = widget.invoke
            controls = row.pack_slaves()
            # Wrap wide plugin toolbars into shorter rows in their own panel.
            col = line = used = 0
            for widget in controls:
                widget.pack_forget()
            for widget in controls:
                width = widget.winfo_reqwidth() + 8
                if col and used + width > 620:
                    line += 1
                    col = used = 0
                widget.grid(row=line, column=col, sticky="w", padx=3, pady=2)
                col += 1
                used += width
        def add_buttons(menu, actions):
            for key, label in actions:
                if key in buttons:
                    menu.add_command(label=label, command=buttons[key])

        file.add_separator()
        add_buttons(file, [("⬇ Export answer...", "Export last answer…"), ("⬇ Export chat...", "Export chat…"),
                           ("Backup / Restore...", "Back up or restore Cherry…")])
        add_buttons(edit, [("📋 Copy answer", "Copy last answer")])
        add_buttons(documents, [("Import workspace files...", "Import files into workspace…")])
        functions.add_command(label="Find a setting or tool…", accelerator="Ctrl+K", command=self.find_action)
        app.bind("<Control-k>", self.find_action, add="+")
        app.inp.bind("<Control-k>", self.find_action)
        app.chat_w.bind("<Control-k>", self.find_action)
        functions.add_separator()
        functions.add_command(label="Chat models…", command=app.choose_chat_models)
        if hasattr(app, "local_agent"):
            functions.add_command(label="Work models…", command=lambda: app.choose_chat_models(agentic=True))
            functions.add_command(label="Test Work model abilities…", command=app.test_work_models)
        self.action_hints = {}
        for title in ("Model settings", "Token control", "Response settings", "Memory", "Workspace settings",
                      "Audio and voice", "Display", "Notifications"):
            if title not in self.sections:
                continue
            if title in ("Response settings", "Display"):
                functions.add_separator()
            heading, hint = SECTIONS[title]
            functions.add_command(label=heading + "…", command=lambda name=title: self.open_section(name))
            self.action_hints[heading + "…"] = hint + " " + " ".join(keywords.get(title, []))
        for title in sorted(self.sections.keys() - SECTIONS.keys() - {"Agents", "Files and images", "Chat and export", "Jobs"}):
            functions.add_command(label=title + "…", command=lambda name=title: self.open_section(name))

        add_buttons(tools, [("Cherry Work...", "Background work and code previews…"),
                            ("GitHub...", "GitHub repositories…"), ("Run code...", "Run code…")])
        tools.add_command(label="Run project tests…", command=app.open_project_tests)
        tools.add_separator()
        tools.add_command(label="Study documents…", command=app.open_study)
        add_buttons(tools, [("Audio / video tasks...", "Analyze audio and video…"), ("Files...", "Workspace files…")])
        if "Files and images" in self.sections:
            tools.add_command(label="Images and attachments…", command=lambda: self.open_section("Files and images"))
            self.action_hints["Images and attachments…"] = "generate picture paste screenshot " + " ".join(keywords["Files and images"])
        if "Jobs" in self.sections:
            tools.add_command(label="Jobs and applications…", command=lambda: self.open_section("Jobs"))
            self.action_hints["Jobs and applications…"] = "job search CV cover letter " + " ".join(keywords["Jobs"])
        self.action_hints["Back up or restore Cherry…"] = "backup restore data"
        self.action_hints["Re-scan documents…"] = "rescan index depth thorough study"
        tools.add_separator()
        tools.add_command(label="Command guide…", command=app.show_command_list)
        commands = tk.Menu(tools, tearoff=False)
        tools.add_cascade(label="Insert a chat command", menu=commands)
        for command, description in app.available_commands():
            self.action_hints[command] = description
            name = command.split()[0]
            commands.add_command(label=command, command=lambda prefix=name: self.compose_command(prefix))

    def find_action(self, _event=None):
        existing = getattr(self, "finder", None)
        if existing is not None and existing.winfo_exists():
            existing.lift()
            self.find_entry.focus_set()
            return "break"
        win = self.finder = tk.Toplevel(self.app)
        win.title("Find a setting or tool")
        win.transient(self.app)
        frame = ttk.Frame(win, padding=14)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="Search settings, tools and commands").pack(anchor="w")
        query = tk.StringVar(win)
        entry = self.find_entry = ttk.Entry(frame, textvariable=query)
        entry.pack(fill="x", pady=(5, 10))
        body = ttk.Frame(frame)
        body.pack(fill="both", expand=True)
        results = ttk.Treeview(body, columns=("name", "path"), show="headings", height=12, selectmode="browse")
        for key, heading, width in (("name", "Action", 310), ("path", "Where to find it", 230)):
            results.heading(key, text=heading)
            results.column(key, width=width)
        scroll = ttk.Scrollbar(body, command=results.yview)
        scroll.pack(side="right", fill="y")
        results.configure(yscrollcommand=scroll.set)
        results.pack(fill="both", expand=True)
        actions = []

        def collect(menu, path):
            for index in range((menu.index("end") or 0) + 1):
                if menu.type(index) == "separator":
                    continue
                label = menu.entrycget(index, "label")
                if menu.type(index) == "cascade":
                    collect(menu.nametowidget(menu.entrycget(index, "menu")), path + " → " + label)
                elif label != "Find a setting or tool…":
                    terms = " ".join((label, path, self.action_hints.get(label, ""))).casefold()
                    actions.append((label, path, terms, menu, index))
        for title, menu in self.menus.items():
            collect(menu, title)

        def refresh(*_):
            results.delete(*results.get_children())
            terms = query.get().casefold().split()
            for i, (label, path, words, _, _) in enumerate(actions):
                if all(term in words for term in terms):
                    results.insert("", "end", iid=str(i), values=(label, path))
            rows = results.get_children()
            if rows:
                results.selection_set(rows[0])
                results.focus(rows[0])
            hint.configure(text="Enter to open  ·  Esc to close" if rows else "No matches. Try a shorter search.")

        def invoke(_event=None):
            if results.selection():
                _, _, _, menu, index = actions[int(results.selection()[0])]
                win.destroy()
                menu.invoke(index)
            return "break"

        hint = ttk.Label(frame, style="Muted.TLabel")
        hint.pack(anchor="w", pady=(8, 0))
        query.trace_add("write", refresh)
        entry.bind("<Down>", lambda _: results.focus_set())
        results.bind("<Double-1>", invoke)
        win.bind("<Return>", invoke)
        win.bind("<Escape>", lambda _: win.destroy())
        refresh()
        entry.focus_set()
        return "break"

    def search_chats(self):
        from workspace import global_chat_history
        existing = getattr(self, "chat_search", None)
        if existing is not None and existing.winfo_exists():
            existing.lift()
            return
        win = self.chat_search = tk.Toplevel(self.app)
        win.title("Search chats")
        win.geometry("650x520")
        win.configure(background=ttk.Style(win).lookup("TFrame", "background"))
        panel = ttk.Frame(win, padding=14)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text="Search chats", font=("Segoe UI", 14, "bold")).pack(anchor="w")
        ttk.Label(panel, text="Search chat titles and workspace names across all workspaces.",
                  style="Muted.TLabel").pack(anchor="w", pady=(4, 8))
        query = tk.StringVar(win)
        search = ttk.Entry(panel, textvariable=query)
        search.pack(fill="x", pady=(0, 10))
        frame = ttk.Frame(panel)
        frame.pack(fill="both", expand=True)
        table = ttk.Treeview(frame, columns=("chat", "workspace"), show="headings", selectmode="browse")
        table.heading("chat", text="Chat")
        table.heading("workspace", text="Workspace")
        table.column("chat", width=370)
        table.column("workspace", width=170)
        scrollbar = ttk.Scrollbar(frame, command=table.yview)
        scrollbar.pack(side="right", fill="y")
        table.configure(yscrollcommand=scrollbar.set)
        table.pack(fill="both", expand=True)
        records = global_chat_history(self.settings.get("recent_chat_locations", []), self._history_caches)
        count = ttk.Label(panel)
        count.pack(anchor="w", pady=6)
        def refresh(*_):
            table.delete(*table.get_children())
            terms = query.get().casefold().split()
            for i, ((owner, cid), title) in enumerate(records):
                if all(term in (title + " " + owner).casefold() for term in terms):
                    table.insert("", "end", iid=str(i), values=(title, owner))
            children = table.get_children()
            count.configure(text=f"{len(children)} chats")
            if children:
                table.selection_set(children[0])
        def open_selected(_event=None):
            selected = table.selection()
            if selected and not self.app.guard_busy(browse=True):
                (owner, cid), _ = records[int(selected[0])]
                if (owner, cid) != (self.app.ws.name, self.app.chat["id"]):
                    self.app.load_ws(owner, chat_id=cid)
                win.destroy()
            return "break"
        query.trace_add("write", refresh)
        table.bind("<Double-1>", open_selected)
        win.bind("<Return>", open_selected)
        win.bind("<Escape>", lambda _: win.destroy())
        ttk.Button(panel, text="Open chat", command=open_selected).pack(anchor="e")
        refresh()
        search.focus_set()

    def show_all_workspaces(self):
        from workspace import list_workspaces
        existing = getattr(self, "workspace_browser", None)
        if existing is not None and existing.winfo_exists():
            existing.destroy()
        win = self.workspace_browser = tk.Toplevel(self.app)
        win.title("All workspaces")
        win.geometry("500x520")
        win.configure(background=ttk.Style(win).lookup("TFrame", "background"))
        panel = ttk.Frame(win, padding=14)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text="All workspaces", font=("Segoe UI", 14, "bold")).pack(anchor="w")
        query = tk.StringVar(win)
        search = ttk.Entry(panel, textvariable=query)
        search.pack(fill="x", pady=10)
        table_frame = ttk.Frame(panel)
        table_frame.pack(fill="both", expand=True)
        table = ttk.Treeview(table_frame, columns=("name",), show="headings", selectmode="browse")
        table.heading("name", text="Workspace")
        table.column("name", width=360)
        scroll = ttk.Scrollbar(table_frame, command=table.yview)
        scroll.pack(side="right", fill="y")
        table.configure(yscrollcommand=scroll.set)
        table.pack(fill="both", expand=True)
        names = list_workspaces()
        def refresh(*_):
            table.delete(*table.get_children())
            for name in names:
                if query.get().casefold() in name.casefold():
                    table.insert("", "end", values=(name,))
            children = table.get_children()
            if children:
                table.selection_set(next((i for i in children if table.item(i, "values")[0] == self.app.ws.name), children[0]))
        def open_selected(_event=None):
            selected = table.selection()
            if selected and not self.app.guard_busy(browse=True):
                self.app.load_ws(table.item(selected[0], "values")[0])
                win.destroy()
            return "break"
        query.trace_add("write", refresh)
        table.bind("<Double-1>", open_selected)
        win.bind("<Return>", open_selected)
        ttk.Button(panel, text="Open workspace", command=open_selected).pack(anchor="e", pady=(10, 0))
        refresh()
        search.focus_set()

    def compose_command(self, command):
        self.app.inp.insert("1.0", command + " ")
        self.app.inp.focus_set()
        self.app.inp.mark_set("insert", "end-1c")

    def set_collapsed(self, collapsed):
        if self.collapsed == collapsed:
            return
        self.collapsed = collapsed
        if collapsed:
            self.panel.pack_forget()
        else:
            self.panel.pack(side="left", fill="y", before=self.rail)
        self.toggle.configure(text="›" if collapsed else "‹")

    def persist(self):
        self.settings.update(sidebar_width=self.width, sidebar_collapsed=self.collapsed)
        self.save(self.settings)

    def toggle_panel(self):
        if self.preview:
            self.preview = False
            self.toggle.configure(text="‹")
        else:
            self.set_collapsed(not self.collapsed)
        self.persist()

    def schedule_preview(self, _event):
        if self.collapsed and self.hover_job is None:
            self.hover_job = self.app.after(350, self.show_preview)

    def pointer_inside(self, widget):
        x, y = self.app.winfo_pointerxy()
        return (0 <= x - widget.winfo_rootx() < widget.winfo_width()
                and 0 <= y - widget.winfo_rooty() < widget.winfo_height())

    def show_preview(self):
        self.hover_job = None
        if self.collapsed and self.pointer_inside(self.rail):
            self.set_collapsed(False)
            self.preview = True
            self.toggle.configure(text="+")

    def schedule_close(self, _event):
        if self.preview and self.hover_job is None:
            self.hover_job = self.app.after(220, self.close_preview)

    def close_preview(self):
        self.hover_job = None
        if self.preview and not (self.pointer_inside(self.panel) or self.pointer_inside(self.rail)):
            self.preview = False
            self.set_collapsed(True)

    def start_drag(self, event):
        self.preview = False
        if not self.collapsed:
            self.toggle.configure(text="‹")
        self.offset = event.x_root - (0 if self.collapsed else self.panel.winfo_width())

    def drag(self, event):
        width = event.x_root - self.offset
        self.set_collapsed(width < 90)
        if not self.collapsed:
            self.width = max(200, min(width, 460, self.app.winfo_width() // 3))
            self.panel.configure(width=self.width)

    def finish_drag(self, _event):
        self.persist()
