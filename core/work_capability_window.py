"""User-initiated model checks with network calls on a worker thread."""
from copy import deepcopy
from datetime import datetime, timezone
from queue import Empty, SimpleQueue
from threading import Thread
from pathlib import Path
from time import monotonic
import tkinter as tk
from tkinter import ttk, scrolledtext

import routing
import streaming
from work_capabilities import check_model, model_key


class WorkCapabilityWindow(tk.Toplevel):
    def __init__(self, app, namespace, save_settings, *, models=None, on_complete=None):
        super().__init__(app)
        self.title("Test Work models")
        self.geometry("760x540")
        self.app, self.ns, self.save_settings = app, namespace, save_settings
        self.on_complete = on_complete
        self.token = None
        self.results = []
        self.events = SimpleQueue()
        frame = ttk.Frame(self, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="Select models to test reading, writing, action recovery and test-result interpretation.",
                  wraplength=700).pack(anchor="w")
        ttk.Label(frame, text="Tests send API requests. Files stay in a temporary test folder. Generated code is never executed.",
                  wraplength=700, style="Muted.TLabel").pack(anchor="w", pady=6)
        candidates = namespace["MODELS"] if models is None else models
        self.models = [m for m in candidates if not app.policy.local_only or routing.is_local(m)]
        self.list = tk.Listbox(frame, selectmode="extended", exportselection=False, height=7)
        self.list.pack(fill="x")
        profiles = app.settings.get("work_capabilities", {})
        for model in self.models:
            profile = profiles.get(model_key(model), {})
            self.list.insert("end", f"{model['label']} — {profile.get('status', 'untested')} · {profile.get('protocol', 'plain')}")
        controls = ttk.Frame(frame)
        controls.pack(fill="x", pady=6)
        self.run_button = ttk.Button(controls, text="Test selected", command=self.start)
        self.run_button.pack(side="left")
        ttk.Button(controls, text="Select all", command=lambda: self.list.selection_set(0, "end")).pack(side="left", padx=6)
        ttk.Button(controls, text="Test all", command=self.test_all).pack(side="left", padx=6)
        ttk.Button(controls, text="Stop", command=self.stop).pack(side="left")
        self.output = scrolledtext.ScrolledText(frame, wrap="word", state="disabled")
        self.output.pack(fill="both", expand=True)
        self.protocol("WM_DELETE_WINDOW", self.close)

    def log(self, text):
        self.output.configure(state="normal")
        self.output.insert("end", text + "\n")
        self.output.see("end")
        self.output.configure(state="disabled")

    def start(self):
        if self.token or not self.list.curselection():
            return
        from plugins.cerry_local_agent import ModelRunner
        selected = [self.models[i] for i in self.list.curselection()]
        policy = deepcopy(self.app.policy)
        if policy.local_only:
            selected = [model for model in selected if routing.is_local(model)]
        if not selected:
            self.log("Local only is enabled. Select a local model.")
            return
        policy.allow_fallback = False
        self.token = token = streaming.CancelToken()
        self.results = []
        self.run_button.configure(state="disabled")
        def worker():
            try:
                for model in selected:
                    if token.is_set():
                        break
                    started = monotonic()
                    profile = {"status": "failed", "checked_at": datetime.now(timezone.utc).isoformat(),
                               "attempts": []}
                    for protocol in ("native", "json", "plain"):
                        if token.is_set():
                            break
                        self.events.put(("log", f"{model['label']} · testing {protocol}"))
                        runner = ModelRunner([model], self.ns, policy, token,
                                             lambda message: self.events.put(("log", message)), protocol=protocol)
                        try:
                            checks = check_model(runner, token, lambda message: self.events.put(("log", message)))
                        except Exception as exc:
                            profile["attempts"].append({"protocol": protocol, "error": str(exc)[:500]})
                            self.events.put(("log", f"{protocol} failed: {str(exc)[:500]}"))
                            profile["error"] = str(exc)[:500]
                            cause = exc.__cause__
                            while cause and cause.__cause__:
                                cause = cause.__cause__
                            if cause and streaming.classify_error(cause) in (
                                    "auth", "config", "rate_limit", "not_found", "connection"):
                                break
                        else:
                            profile.update(status="passed", protocol=protocol, checks=checks)
                            profile.pop("error", None)
                            break
                    if not token.is_set():
                        profile["elapsed_seconds"] = round(monotonic() - started, 1)
                        self.events.put(("profile", (model, profile)))
            finally:
                self.events.put(("done", None))
        Thread(target=worker, daemon=True).start()
        self.after(100, self.poll)

    def poll(self):
        while True:
            try:
                kind, data = self.events.get_nowait()
            except Empty:
                self.after(100, self.poll)
                return
            if kind == "done":
                stopped = self.token.is_set()
                self.token = None
                self.run_button.configure(state="normal")
                from workspace import write_atomic
                path = Path(self.ns["DATA_DIR"]) / "agentic_scan.txt"
                try:
                    write_atomic(path, format_report(self.results, stopped))
                except OSError as exc:
                    self.log(f"Could not save agentic report: {exc}")
                else:
                    self.log(f"Agentic report saved to {path}")
                if self.on_complete:
                    callback, self.on_complete = self.on_complete, None
                    self.log(callback(self.results, stopped))
                self.log("Checks stopped." if stopped else
                         "Checks finished. Passing protocols are used automatically for Work actions.")
                return
            if kind == "profile":
                model, profile = data
                self.results.append((model, profile))
                self.app.settings.setdefault("work_capabilities", {})[model_key(model)] = profile
                self.save_settings(self.app.settings)
                index = self.models.index(model)
                self.list.delete(index)
                self.list.insert(index, f"{model['label']} — {profile['status']} · {profile.get('protocol', 'plain')}")
            else:
                self.log(data)

    def test_all(self):
        if not self.token:
            self.list.selection_set(0, "end")
            self.start()

    def stop(self):
        if self.token:
            self.token.cancel()

    def close(self):
        if self.token:
            self.stop()
            self.log("Stopping. Close again after checks stop.")
        else:
            self.destroy()


def format_report(results, stopped=False):
    rows = ["Agentic model scan", datetime.now(timezone.utc).isoformat(),
            "Passed means isolated file reading, writing, action recovery and test-result interpretation passed.",
            "Tests use each model directly. Coordinator assistance is not included.",
            "Interrupted scan; only completed tests are listed." if stopped else "Scan completed.", ""]
    for model, profile in results:
        rows.append(f"{profile['status'].upper():7} {model['provider']}: {model['id']} — "
                    f"{model['label']} — {profile.get('elapsed_seconds', '?')}s — "
                    f"protocol {profile.get('protocol', 'none')}")
        for attempt in profile.get("attempts", []):
            rows.append(f"  {attempt['protocol']}: {attempt['error']}")
    passed = sum(profile["status"] == "passed" for _, profile in results)
    rows.append(f"\n{passed} passed of {len(results)} completed model tests.")
    return "\n".join(rows) + "\n"
