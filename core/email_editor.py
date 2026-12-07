"""Cherry's draft-only email editor."""
import json
import os
import queue
import threading
import tkinter as tk
from copy import deepcopy
from tkinter import ttk, scrolledtext

import email_bridge
import routing
import streaming


def draft_messages(request, style=""):
    instruction = (
        "Prepare an email draft from the user's instructions. Return JSON with string fields subject and body. "
        "Use the requested language, preserve supplied facts, and leave unknown details out. "
        "Your only output is text for review. Never claim to have sent, booked or contacted anyone."
    )
    return [{"role": "system", "content": instruction + "\n" + style}, {"role": "user", "content": request}]


def parse_draft(answer):
    text = answer.strip()
    if text.startswith("```") and text.endswith("```"):
        text = text.partition("\n")[2][:-3]
    data = json.loads(text)
    if not isinstance(data, dict) or not all(isinstance(data.get(k), str) for k in ("subject", "body")) or not data["body"].strip():
        raise ValueError("The model returned an incomplete draft. Try again or enter the message below.")
    return data["subject"].replace("\n", " ").strip(), data["body"].strip()


def open_editor(app, request, models, get_client, directory):
    win = tk.Toplevel(app)
    win.title("Cherry · Email draft")
    win.geometry("670x660")
    frame = ttk.Frame(win, padding=12)
    frame.pack(fill="both", expand=True)
    status = tk.StringVar(value="Uses Cherry's selected model. You can also write directly below.")
    recipient, subject = tk.StringVar(), tk.StringVar()

    def label(text):
        ttk.Label(frame, text=text).pack(anchor="w", pady=(5, 2))

    label("Instructions for Cherry")
    notes = scrolledtext.ScrolledText(frame, height=4, wrap="word")
    notes.pack(fill="x")
    notes.insert("1.0", request)
    generate = ttk.Button(frame, text="Generate draft")
    generate.pack(anchor="w", pady=4)
    fields = []
    for title, variable in (("To (optional)", recipient), ("Subject", subject)):
        label(title)
        entry = ttk.Entry(frame, textvariable=variable)
        entry.pack(fill="x")
        fields.append(entry)
    label("Email body")
    body = scrolledtext.ScrolledText(frame, wrap="word", height=12)
    body.pack(fill="both", expand=True)
    ttk.Label(frame, textvariable=status, wraplength=620).pack(anchor="w", pady=6)
    buttons = ttk.Frame(frame)
    buttons.pack(fill="x")
    save = ttk.Button(buttons, text="Save to Thunderbird Drafts")
    save.pack(side="right")
    token = streaming.CancelToken()
    working = False

    def run(job, success, message):
        nonlocal working
        if working:
            return
        working = True
        status.set(message)
        generate.state(["disabled"])
        save.state(["disabled"])
        for editor in (body, notes, *fields):
            editor.configure(state="disabled")
        results = queue.Queue()

        def worker():
            try:
                results.put((True, job()))
            except Exception as exc:
                results.put((False, str(exc)))

        def poll():
            nonlocal working
            try:
                ok, value = results.get_nowait()
            except queue.Empty:
                win.after(100, poll)
                return
            working = False
            for editor in (body, notes, *fields):
                editor.configure(state="normal")
            generate.state(["!disabled"])
            save.state(["!disabled"])
            if ok:
                success(value)
            else:
                status.set(value)

        threading.Thread(target=worker, daemon=True).start()
        win.after(100, poll)

    def draft():
        prompt = notes.get("1.0", "end-1c").strip()
        if not prompt:
            status.set("Enter instructions or write the email directly below.")
            return
        policy = deepcopy(app.policy)
        try:
            order, _ = routing.build_order(models, app.selected_model(), policy)
            style = app._style.chat_block("Draft an email. " + prompt) if hasattr(app, "_style") else ""
        except Exception as exc:
            status.set(str(exc))
            return

        def generate_text():
            result = streaming.run_chat(order, draft_messages(prompt, style), get_client, token, policy)
            return parse_draft(result["answer"])

        def preview(value):
            title, message = value
            subject.set(title)
            body.delete("1.0", "end")
            body.insert("1.0", message)
            status.set("Review the draft and enter the recipient if you wish.")

        run(generate_text, preview, "Preparing draft with " + order[0]["label"] + "…")

    def addon():
        try:
            path, _ = email_bridge.prepare_addon(directory)
            os.startfile(str(path.parent))
            status.set("In Thunderbird, open Add-ons and Themes → gear → Install Add-on From File. Choose Cherry-Drafts.xpi from the folder that just opened.")
        except (OSError, ValueError) as exc:
            status.set(str(exc))

    def store():
        message = body.get("1.0", "end-1c").strip()
        if not message:
            status.set("Enter an email body before saving.")
            return
        fields = {"to": recipient.get().strip(), "subject": subject.get().strip(), "body": message}

        def write():
            _, key = email_bridge.prepare_addon(directory)
            email_bridge.save_draft(fields, key)

        def saved(_):
            app.status.set("Saved to Thunderbird Drafts.")
            win.destroy()

        run(write, saved, "Waiting for Thunderbird to save in the default account’s Drafts folder…")

    def close():
        if working:
            status.set("Please wait for the current operation to finish.")
        else:
            win.destroy()

    generate.configure(command=draft)
    save.configure(command=store)
    ttk.Button(buttons, text="Set up Thunderbird add-on", command=addon).pack(side="left")
    win.protocol("WM_DELETE_WINDOW", close)
    if request:
        win.after_idle(draft)

def open_thunderbird(app, request, models, get_client, directory, *, event_details=None):
    from datetime import date
    from uuid import uuid4
    import thunderbird_tasks as tasks

    win = tk.Toplevel(app)
    win.title("Cherry · Thunderbird")
    frame = ttk.Frame(win, padding=12)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text="What would you like to do in Thunderbird?").pack(anchor="w")
    notes = scrolledtext.ScrolledText(frame, height=5, width=74, wrap="word")
    notes.pack(fill="both", expand=True, pady=5)
    notes.insert("1.0", request)
    actions = ttk.Frame(frame)
    actions.pack(fill="x")
    status = tk.StringVar()
    ttk.Label(frame, textvariable=status, wraplength=570).pack(anchor="w", pady=6)
    result_area = ttk.Frame(frame)
    result_area.pack(fill="both", expand=True)
    cancel = streaming.CancelToken()
    history = []

    def prompt():
        return notes.get("1.0", "end-1c").strip()

    def clear():
        for widget in result_area.winfo_children():
            widget.destroy()

    def email():
        open_editor(app, prompt(), models, get_client, directory)
        win.destroy()

    def event(values):
        clear()
        entries = {}
        for label, key in (("Event title", "title"), ("Calendar to select in Thunderbird", "calendar"),
                           ("Date (YYYY-MM-DD)", "date"), ("Start (local HH:MM, blank for all day)", "start"),
                           ("End time (optional)", "end"), ("End date (optional)", "end_date"),
                           ("Location", "location")):
            row = ttk.Frame(result_area)
            row.pack(fill="x", pady=2)
            ttk.Label(row, text=label, width=36).pack(side="left")
            if key == "calendar":
                names = tasks.calendar_names()
                entry = ttk.Combobox(row, state="readonly", values=["", *names])
                entry.set(next((n for n in names if n.casefold() == values.get(key, "").casefold()), ""))
            else:
                entry = ttk.Entry(row)
                entry.insert(0, values.get(key, ""))
            entry.pack(fill="x", expand=True)
            entries[key] = entry
        uid = str(uuid4()) + "@cherry.local"

        def open_import():
            fields = {k: entry.get().strip() for k, entry in entries.items()}
            try:
                tasks.open_event(fields, uid)
            except (OSError, ValueError) as exc:
                status.set(str(exc))
                return
            calendar = fields["calendar"] or "your calendar"
            status.set(f"Choose {calendar} in Thunderbird and finish importing the event.")
        ttk.Button(result_area, text="Open event in Thunderbird", command=open_import).pack(anchor="e", pady=5)
        status.set("Which day is the event? Enter the date below." if not values.get("date")
                   else "Review the event, then choose its destination in Thunderbird.")
        if not values.get("date"):
            entries["date"].focus_set()

    def interpret():
        request_text = prompt()
        if not request_text:
            status.set("Describe your request, or choose Calendar event or Email draft.")
            return
        try:
            policy = deepcopy(app.policy)
            order, _ = routing.build_order(models, app.selected_model(), policy)
        except (RuntimeError, StopIteration) as exc:
            status.set(str(exc) or "Choose a model in Cherry.")
            return
        messages = tasks.interpret_messages(request_text, date.today())
        messages[1:1] = history
        combined = "\n".join(m["content"] for m in messages if m["role"] == "user")
        status.set("Using " + order[0]["label"] + "…")
        clear()
        for button in actions.winfo_children():
            button.state(["disabled"])
        notes.configure(state="disabled")
        results = queue.Queue()

        def work():
            try:
                if not history and tasks.explicit_mailbox_request(request_text):
                    action, details = "mailbox", None
                else:
                    reply = streaming.run_chat(order, messages, get_client, cancel, policy)
                    action, details = tasks.interpret_result(reply["answer"], combined)
                if action == "mailbox":
                    email_bridge.open_mailbox_command(combined, email_bridge.pairing_key(directory))
                    action, details = "answer", "Your request is open in Thunderbird’s Cherry commands tab."
                results.put(((action, details), None))
            except Exception as exc:
                results.put((None, str(exc)))
        threading.Thread(target=work, daemon=True).start()

        def poll():
            try:
                value, error = results.get_nowait()
            except queue.Empty:
                win.after(100, poll)
                return
            for button in actions.winfo_children():
                button.state(["!disabled"])
            notes.configure(state="normal")
            if error:
                status.set(error + " Choose an action below or retry.")
                return
            action, details = value
            if action == "draft":
                open_editor(app, combined, models, get_client, directory)
                win.destroy()
            elif action == "event":
                event(details)
            else:
                status.set("Clarification" if action == "clarify" else "Answer")
                output = scrolledtext.ScrolledText(result_area, wrap="word", height=9, width=74)
                output.pack(fill="both", expand=True)
                output.insert("1.0", details)
                output.configure(state="disabled")
                history.extend([{"role": "user", "content": request_text},
                                {"role": "assistant", "content": details}])
                notes.delete("1.0", "end")
                notes.focus_set()
        win.after(100, poll)

    for label, callback in (("Ask Cherry", interpret), ("Calendar event", lambda: event({})), ("Email draft", email)):
        ttk.Button(actions, text=label, command=callback).pack(side="left", padx=(0, 5))
    def close():
        cancel.cancel()
        win.destroy()
    win.protocol("WM_DELETE_WINDOW", close)
    if event_details is not None:
        event(event_details)
        win.lift()
    elif request:
        win.after_idle(interpret)
    else:
        notes.focus_set()
