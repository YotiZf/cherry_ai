"""Interpret Thunderbird requests and prepare events for Thunderbird's import dialog."""
import configparser
import json
import os
import re
import shutil
import subprocess
from datetime import date, datetime, time, timezone
from pathlib import Path


def explicit_mailbox_request(request):
    return bool(re.match(r"\s*(?:please\s+)?(?:find|search|look for|read|summari[sz]e)\b[^\n.!?]{0,160}\b(?:emails?|messages?|inbox|mailbox)\b", request, re.I))


def interpret_messages(request, today):
    return [{"role": "system", "content": (
        f"Today is {today.isoformat()} (user's local date). Interpret the user's Thunderbird request. "
        "Return a single JSON object. Choose exactly one action: mailbox, draft, event, answer, clarify. "
        "Use mailbox whenever the request requires finding or reading stored messages, including "
        "creating one or more events from flight confirmations or replying based on previous emails. "
        "The paired Thunderbird add-on can search these for you. This takes priority over event or draft. "
        "Use draft only for writing, editing, replying to, or sending an email (sending means draft only). "
        "Use event for creating a calendar entry even when its date or title is missing; the event editor will ask. "
        "An email asking someone for a meeting is a draft. "
        "For event include string fields title, calendar, date (YYYY-MM-DD), date_evidence (quote the user's "
        "date phrase exactly), start and end (24-hour HH:MM, local time), end_date (only for a specified "
        "end date), location. Leave missing, ambiguous or unknown fields empty. A time alone is not a date. "
        "Keep supplied calendar names and event details. Correct obvious place-name spelling without inventing a venue. "
        "Use clarify for ambiguous or multiple actions, or unsupported event details such as recurring events, "
        "attendees, alarms or explicit non-local time zones. Ask a focused question or explain the limitation in text. "
        "Use answer for translation, summarizing supplied messages, explanations and other questions. "
        "For answer put the actual response in text. You can only see the user's supplied text. "
        "For inbox information choose mailbox. Never claim any action was performed."
    )}, {"role": "user", "content": request}]


def decode_object(answer):
    text = answer.strip()
    if text.startswith("```") and text.endswith("```"):
        text = text.partition("\n")[2][:-3]
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("Cherry needs a structured response. Try again or choose an action.")
    return data


def interpret_result(answer, request):
    data = decode_object(answer)
    action = data.get("action")
    if action in ("draft", "mailbox"):
        return action, {}
    if action == "event":
        keys = ("title", "calendar", "date", "start", "end", "end_date", "location")
        fields = {k: data[k].strip() if isinstance(data.get(k), str) else "" for k in keys}
        evidence = data.get("date_evidence")
        has_evidence = isinstance(evidence, str) and evidence.strip() and evidence.casefold() in request.casefold()
        clock_only = re.fullmatch(r"(?:at\s+)?\d{1,2}(?::\d\d)?\s*(?:o['’ ]?clock|am|pm|uhr)?",
                                  evidence.strip(), re.I) if has_evidence else False
        if not has_evidence or clock_only:
            fields["date"] = ""
        return action, fields
    if action in ("answer", "clarify") and isinstance(data.get("text"), str) and data["text"].strip():
        return action, data["text"].strip()
    raise ValueError("Cherry could not identify a single action. Rephrase or choose an action.")


def escape_text(value):
    return value.replace("\\", "\\\\").replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n").replace(";", "\\;").replace(",", "\\,")


def folded(line):
    parts, current, size = [], "", 0
    for char in line:
        width = len(char.encode("utf-8"))
        if size + width > 75:
            parts.append(current)
            current, size = " ", 1
        current += char
        size += width
    return "\r\n".join(parts + [current])


def event_file(fields, uid):
    title = fields["title"].strip()
    if not title or not fields["date"]:
        raise ValueError("Enter the event title and date (YYYY-MM-DD).")
    day = date.fromisoformat(fields["date"])
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Cherry//Calendar//EN", "BEGIN:VEVENT",
             "UID:" + uid, "DTSTAMP:" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
             "SUMMARY:" + escape_text(title), "LOCATION:" + escape_text(fields["location"])]
    if fields["start"]:
        def stamp(day, clock):
            if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", clock):
                raise ValueError("Enter local times as HH:MM.")
            return datetime.combine(day, time.fromisoformat(clock)).strftime("%Y%m%dT%H%M%S")
        start = stamp(day, fields["start"])
        lines.append("DTSTART:" + start)
        if fields["end_date"] and not fields["end"]:
            raise ValueError("Enter an end time for the specified end date.")
        if fields["end"]:
            end = stamp(date.fromisoformat(fields["end_date"]) if fields["end_date"] else day, fields["end"])
            if end <= start:
                raise ValueError("The end must be after the start.")
            lines.append("DTEND:" + end)
    elif fields["end"] or fields["end_date"]:
        raise ValueError("Enter a start time before adding an end.")
    else:
        lines.append("DTSTART;VALUE=DATE:" + day.strftime("%Y%m%d"))
    lines += ["END:VEVENT", "END:VCALENDAR"]
    return ("\r\n".join(map(folded, lines)) + "\r\n").encode("utf-8")


def task_file(fields, uid):
    title = fields["title"].strip()
    if not title:
        raise ValueError("Enter a task title.")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Cherry//Calendar//EN", "BEGIN:VTODO",
             "UID:" + uid, "DTSTAMP:" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
             "SUMMARY:" + escape_text(title), "STATUS:NEEDS-ACTION"]
    if fields["date"]:
        due = date.fromisoformat(fields["date"])
        if fields["start"]:
            clock = datetime.strptime(fields["start"], "%H:%M").time()
            lines.append("DUE:" + datetime.combine(due, clock).strftime("%Y%m%dT%H%M%S"))
        else:
            lines.append("DUE;VALUE=DATE:" + due.strftime("%Y%m%d"))
    elif fields["start"]:
        raise ValueError("Enter a due date for the due time.")
    lines += ["END:VTODO", "END:VCALENDAR"]
    return ("\r\n".join(map(folded, lines)) + "\r\n").encode("utf-8")


def open_event(fields, uid, *, task=False):
    import tempfile
    data = task_file(fields, uid) if task else event_file(fields, uid)
    binary = shutil.which("thunderbird")
    if not binary:
        for root in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            base = os.environ.get(root)
            if base and (path := Path(base) / "Mozilla Thunderbird" / "thunderbird.exe").is_file():
                binary = str(path)
                break
    if not binary:
        raise OSError("Thunderbird could not be found.")
    # Keep the file available while Thunderbird's non-blocking import wizard is open.
    with tempfile.NamedTemporaryFile(prefix="Cherry-event-", suffix=".ics", delete=False) as handle:
        handle.write(data)
    try:
        subprocess.Popen([binary, handle.name])
    except OSError:
        Path(handle.name).unlink(missing_ok=True)
        raise
def calendar_names(extension_uuid="", root=None):
    """Read calendar display names from the paired Thunderbird profile."""
    root = Path(root) if root else Path(os.environ.get("APPDATA", "")) / "Thunderbird"
    profiles = configparser.ConfigParser(interpolation=None)
    profiles.read(root / "profiles.ini", encoding="utf-8-sig")
    candidates = []
    for section in profiles.sections():
        path = profiles.get(section, "Path", fallback="")
        if not path or not section.startswith("Profile"):
            continue
        profile = root / path if profiles.get(section, "IsRelative", fallback="1") == "1" else Path(path)
        prefs = profile / "prefs.js"
        try:
            content = prefs.read_text(encoding="utf-8", errors="replace")
            modified = prefs.stat().st_mtime
        except OSError:
            continue
        paired = re.search(r'^user_pref\("extensions\.webextensions\.uuids", (.+)\);$', content, re.M)
        try:
            host = json.loads(json.loads(paired[1])).get("cherry-drafts@local.invalid") if paired else None
        except (ValueError, TypeError):
            host = None
        if extension_uuid and host != extension_uuid:
            continue
        calendars = {}
        for match in re.finditer(r'^user_pref\("calendar\.registry\.([^."]+)\.(name|disabled|readOnly)", (.+)\);$', content, re.M):
            try:
                calendars.setdefault(match[1], {})[match[2]] = json.loads(match[3])
            except ValueError:
                continue
        names = {c["name"] for c in calendars.values() if isinstance(c.get("name"), str)
                 and c["name"] and not c.get("disabled") and not c.get("readOnly")}
        candidates.append((bool(host), modified, sorted(names, key=str.casefold)))
    return max(candidates, default=(False, 0, []))[2]
