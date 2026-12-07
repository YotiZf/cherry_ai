"""Keep the composer controls reachable at narrow widths and high display scaling."""

ORDER = 200


def install(ns):
    app_class = ns["App"]
    build = app_class.build_ui

    def build_ui(app):
        build(app)
        toolbar = app.send_btn.master
        buttons = toolbar.pack_slaves()
        actions = (app.stop_btn, app.send_btn)
        left = [button for button in buttons if button not in actions]
        # Keep the send group on the right, with other actions wrapping as a unit.
        for button in buttons:
            button.pack_forget()
        for col, button in enumerate(left):
            button.grid(row=0, column=col, padx=1)
        toolbar.columnconfigure(len(left), weight=1)

        def arrange(_event=None):
            needed = sum(button.winfo_reqwidth() + 2 for button in buttons)
            row = int(toolbar.winfo_width() < needed)
            if app.send_btn.grid_info().get("row") == row:
                return
            start = 0 if row else len(left) + 1
            for col, button in enumerate(actions, start):
                button.grid(row=row, column=col, sticky="w" if row else "e", padx=1)
        toolbar.bind("<Configure>", arrange, add="+")
        for button in buttons:
            button.bind("<Configure>", arrange, add="+")
        app.after_idle(arrange)

    app_class.build_ui = build_ui
