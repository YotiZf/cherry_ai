"""Cerry chat: fast live answers + calm text speed (replaces cerry_typing).

Why: while an answer is being written, Cerry used to delete and redraw the WHOLE chat window about ten times per
second (and cerry_typing added more redraws). In a long chat that makes the window slow and the buttons sluggish.
Now only the answer that is being written is redrawn; everything above it stays untouched. Finished answers, links,
the text you selected and the scroll position are not touched at all while a reply is streaming.

Switch on:  "cerry_chat" in ai_workspace_data/plugins.json (remove "cerry_typing" - this plugin includes it)
Text speed: the "Text speed" box (Instant / Fast / Medium / Slow / Very slow), saved in ai_workspace_data/typing.json.
"""
import json
import queue
import time
import tkinter as tk
from tkinter import ttk

ORDER = 90          # outermost wrapper of render_chat, so it can skip the work of the wrappers below it
SPEEDS = {"Instant": 0, "Fast": 250, "Medium": 80, "Slow": 40, "Very slow": 20}   # characters per second
DEFAULT = "Instant"
TICK_MS = 30
CATCH_UP_SECONDS = 8        # if the model is far ahead, the display speeds up to catch up within about this time
MAX_HOLD_SECONDS = 25       # never delay the end of an answer longer than this


class HoldQueue(queue.Queue):
    """Same as Queue, but keeps back the final 'reply' event until the text on screen has caught up."""

    def __init__(self, should_hold):
        super().__init__()
        self.should_hold = should_hold

    def get_nowait(self):
        with self.mutex:
            first = self.queue[0] if self.queue else None
        if first is not None and first[0] == "reply" and self.should_hold():
            raise queue.Empty
        return super().get_nowait()


def install(ns):
    App = ns["App"]
    if App.__dict__.get("_cc_installed"):
        return
    App._cc_installed = True
    name = ns.get("APP_NAME", "Cherry")
    path = ns["DATA_DIR"] / "typing.json"
    try:
        saved = json.loads(path.read_text(encoding="utf-8")).get("speed", DEFAULT)
    except (OSError, ValueError):
        saved = DEFAULT
    if saved not in SPEEDS:
        saved = DEFAULT

    def cps(app):
        return SPEEDS.get(app._cc_choice.get(), 0)

    def sync(app):
        live = app.live
        if live is not app._cc_ref:
            app._cc_ref = live
            app._cc_shown = 0.0
            app._cc_hold_since = None

    def behind(app):
        live = app.live
        return live is not None and app._cc_shown < len(live["answer"]) - 1

    def should_hold(app):
        if (not cps(app) or getattr(app, "convo_active", False)
                or (app.token and app.token.is_set()) or not behind(app)):
            app._cc_hold_since = None
            return False
        now = time.monotonic()
        if app._cc_hold_since is None:
            app._cc_hold_since = now
        return now - app._cc_hold_since < MAX_HOLD_SECONDS

    def changed(app):
        choice = app._cc_choice.get()
        try:
            path.write_text(json.dumps({"speed": choice}), encoding="utf-8")
        except OSError:
            pass
        rate = SPEEDS[choice]
        app.status.set("Text speed: " + (f"{choice} (about {rate} characters per second)" if rate else "instant"))

    def tick(app):
        sync(app)
        rate = cps(app)
        live = app.live
        if rate and live is not None:
            full = len(live["answer"])
            if app._cc_shown < full:
                speed = max(rate, (full - app._cc_shown) / CATCH_UP_SECONDS)
                before = int(app._cc_shown)
                app._cc_shown = min(float(full), app._cc_shown + speed * TICK_MS / 1000.0)
                if int(app._cc_shown) != before:
                    app.render_chat(keep_view="auto")
        if (app._cc_deferred is not None and app._cc_deferred is app.chat
                and not app._cc_mouse_down and not app.chat_w.tag_ranges("sel")
                and app.chat_w.yview()[1] >= 0.99999):
            app.render_chat(keep_view="auto")
        away = (live is not None or app._cc_deferred is not None) and app.chat_w.yview()[1] < 0.99999
        if away and not app._cc_jump.winfo_manager():
            app._cc_jump.place(relx=1, rely=1, x=-12, y=-8, anchor="se")
        elif not away and app._cc_jump.winfo_manager():
            app._cc_jump.place_forget()
        app.after(TICK_MS, lambda: tick(app))

    def append_at(w, mark, text, tag):
        if text:
            w.mark_gravity(mark, "right")
            try:
                w.insert(mark, text, tag)
            finally:
                w.mark_gravity(mark, "left")

    def fast_update(app, live, shown):
        state = app._cc_state
        if not state or state["live"] is not live or state["chat"] is not app.chat:
            return False
        reasoning = live["reasoning"] if app.show_reason.get() else ""
        if len(shown) < state["answer"] or len(reasoning) < state["reason"]:
            return False
        if len(shown) == state["answer"] and len(reasoning) == state["reason"]:
            return True
        w = app.chat_w
        following = (w.yview()[1] >= 0.99999 and not app._cc_mouse_down
                     and not w.tag_ranges("sel"))
        w.config(state="normal")
        try:
            app.append_live_answer(shown[state["answer"]:])
            suffix = reasoning[state["reason"]:]
            if suffix and not state["reason"]:
                suffix = "\nReasoning:\n" + suffix
            append_at(w, "live_reason_end", suffix, "think")
        finally:
            w.config(state="disabled")
        state.update(answer=len(shown), reason=len(reasoning))
        if following:
            w.see("end")
        return True

    inner = App.render_chat

    def render_chat(app, keep_view=False, *a, **k):
        live = app.live
        if live is None:
            state = app._cc_state
            if (keep_view == "auto" and state and state["chat"] is app.chat
                    and (app._cc_mouse_down or app.chat_w.tag_ranges("sel") or app.chat_w.yview()[1] < 0.99999)):
                # Leave selected text intact through the final Markdown layout.
                if app._cc_deferred is None:
                    fast_update(app, state["live"], state["live"]["answer"])
                    w = app.chat_w
                    w.config(state="normal")
                    app.append_live_answer("", final=True)
                    w.delete("live_answer_end", "live_answer_end +2c")
                    w.config(state="disabled")
                app._cc_deferred = app.chat
                return
            app._cc_deferred = app._cc_state = None
            return inner(app, keep_view, *a, **k)
        app._cc_deferred = None
        rate = cps(app)
        if rate:
            sync(app)
        shown = live["answer"][:int(app._cc_shown)] if rate else live["answer"]
        if keep_view == "auto" and fast_update(app, live, shown):
            app._cc_fast += 1
            return
        full = live["answer"]
        live["answer"] = shown
        try:
            result = inner(app, keep_view, *a, **k)
        finally:
            live["answer"] = full
        app._cc_full += 1
        app._cc_state = dict(live=live, chat=app.chat, answer=len(shown),
                             reason=len(live["reasoning"]) if app.show_reason.get() else 0)
        return result

    original_init = App.__init__

    def init(app, *a, **k):
        app._cc_ref, app._cc_shown, app._cc_hold_since = None, 0.0, None
        app._cc_state, app._cc_fast, app._cc_full = None, 0, 0
        app._cc_mouse_down = False
        app._cc_deferred = None
        original_init(app, *a, **k)
        def jump():
            app.chat_w.tag_remove("sel", "1.0", "end")
            app.chat_w.see("end")
            if app._cc_deferred is not None:
                app.render_chat()
        app._cc_jump = ttk.Button(app.chat_w, text="↓ Latest", command=jump)
        app.chat_w.bind("<ButtonPress-1>", lambda e: setattr(app, "_cc_mouse_down", True), add="+")
        app.chat_w.bind("<ButtonRelease-1>", lambda e: setattr(app, "_cc_mouse_down", False), add="+")
        app._cc_choice = tk.StringVar(value=saved)
        strip = app.sidebar.tool_row("Response settings")
        ttk.Label(strip, text="Text speed:").pack(side="left", padx=(2, 4))
        box = ttk.Combobox(strip, textvariable=app._cc_choice, state="readonly", width=10, values=list(SPEEDS))
        box.pack(side="left")
        box.bind("<<ComboboxSelected>>", lambda e: changed(app))
        old = app.q                                  # keep the end of an answer back until it has been "typed"
        app.q = HoldQueue(lambda: should_hold(app))
        while not old.empty():
            app.q.put(old.get_nowait())
        app.after(TICK_MS, lambda: tick(app))

    App.__init__, App.render_chat = init, render_chat
