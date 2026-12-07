"""Completion checks based on observed actions, independent of model claims."""
import hashlib
import re
from pathlib import Path
from urllib.parse import urlsplit


def digest(path):
    fingerprint = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            fingerprint.update(chunk)
    return fingerprint.hexdigest()


def validate_export(path):
    """Reopen generated artifacts with a reader before reporting success."""
    suffix = path.suffix.lower()
    try:
        if suffix == ".pdf":
            from pypdf import PdfReader
            with path.open("rb") as stream:
                pages = PdfReader(stream).pages
                valid = any((p.extract_text() or "").strip() for p in pages)
        elif suffix == ".docx":
            from docx import Document
            doc = Document(path)
            valid = any(p.text.strip() for p in doc.paragraphs) or any(
                cell.text.strip() for t in doc.tables for row in t.rows for cell in row.cells)
        elif suffix == ".xlsx":
            from openpyxl import load_workbook
            book = load_workbook(path, read_only=True)
            try:
                valid = any(cell is not None and str(cell).strip()
                            for sheet in book for row in sheet.values for cell in row)
            finally:
                book.close()
        elif suffix in {".png", ".jpeg", ".jpg", ".webp"}:
            from PIL import Image
            with Image.open(path) as image:
                image.load()
                valid = image.format == {".jpg": "JPEG"}.get(suffix, suffix[1:].upper())
        else:
            raise ValueError("Unsupported export format.")
    except Exception as exc:
        raise ValueError(f"Could not reopen {path.name}: {exc}") from exc
    if not valid:
        raise ValueError(f"Generated file has no readable content or the wrong format: {path.name}")


_NAME = r"[\w-]+(?:\.[\w-]+)*\.[a-zA-Z][a-zA-Z0-9]{0,9}"
_WRITE = r"(?:creat(?:e|ed)|sav(?:e|ed)|writ(?:e|ten)|wrote|export(?:ed)?|generat(?:e|ed)|updat(?:e|ed)|edit(?:ed)?|erstell(?:e|t)?|speicher(?:e|n|te|t)?)"
_TARGET = rf"""(?:["'“\x60](?P<quoted>[^"'”\x60\n]{{1,220}}\.[a-zA-Z]\w{{0,9}})["'”\x60]|[*]*(?:[\w-]+[/\\])*(?P<name>{_NAME})(?![\w/\\]))"""
_FILE = re.compile(rf"\b{_WRITE}\s+(?:(?:the|a|an|new|files?|as|named|called|to|die|eine|datei)\s+)*" + _TARGET, re.I)
_EXTRA = re.compile(r"(?:\s*,\s*(?:and\s+)?|\s+(?:and|und)\s+)" + _TARGET, re.I)
_SAVE = re.compile(rf"\b{_WRITE}\b[^.\n]{{0,64}}?\b(?:files?|desktop|spreadsheet|pdf|docx|xlsx|datei)\b", re.I)
_NEGATIVE = re.compile(r"\b(?:do not|don't|never|cannot|can't|didn't|did not|without|don't need to|how to)\s+$", re.I)
_FILE_ACTION = re.compile(r"\b(?P<verb>move|rename|copy|delete)\s+(?:(?:the|file|my)\s+)*" + _TARGET, re.I)
_NO_WRITE = re.compile(r"\b(?:don't|do not|never|stop)\s+(?:save|create|write|edit|modify|change|export)\b", re.I)
_READ_ONLY = re.compile(
    r"\b(?:read[- ]only (?:mode|review|task)|(?:keep|make) (?:it|this) read[- ]only|"
    r"no (?:file )?(?:edits|writes|changes)|(?:do not|don't|never|without|stop) "
    r"(?:(?:make|making) (?:any )?(?:file )?changes|"
    r"(?:sav(?:e|ing)|writ(?:e|ing)|creat(?:e|ing)|edit(?:ing)?|modify(?:ing)?|chang(?:e|ing)) "
    r"(?:anything|any files?|files|to disk)))\b", re.I)
_ALLOW_WRITES = re.compile(r"\b(?:allow (?:file )?(?:writes|changes|edits)|exit read[- ]only mode)\b", re.I)
_WEB = re.compile(r"\b(?:search (?:the )?(?:web|internet|online)|look up online|browse the web|"
                  r"current (?:news|weather|forecast|prices?)|latest (?:news|forecast)|weather forecast)\b", re.I)
_URL = re.compile(r"https?://[^\s<>\]\"']+", re.I)


def read_only(task, directions):
    """Only direct user instructions may change the file-write mode."""
    for instruction in reversed([task, *directions]):
        if _READ_ONLY.search(instruction):
            return True
        if _ALLOW_WRITES.search(instruction):
            return False
    return False


def requested_outputs(text):
    """Restrict inference to explicit output names, excluding typical input references."""
    names = set()
    for match in _FILE.finditer(text):
        if _NEGATIVE.search(text[:match.start()]):
            continue
        while match:
            name = Path(match["name"] or match["quoted"]).name.casefold()
            if name not in ("key.env", ".env"):
                names.add(name)
            match = _EXTRA.match(text, match.end())
    for match in re.finditer(rf"\b(?:as|named|called|under the name)\s+[`'\"“]*({_NAME})\b", text, re.I):
        if re.search(rf"\b{_WRITE}\b", text[:match.start()], re.I):
            if match[1].casefold() != "key.env":
                names.add(match[1].casefold())
    return names


class Evidence:
    def __init__(self, saved=None):
        saved = saved or {}
        self.files = saved.get("files", {})
        self.exports = {tuple(key) for key in saved.get("exports", [])}
        self.sources = saved.get("sources", {})
        self.actions = set(saved.get("actions", []))
        self.transfers = saved.get("transfers", {})

    def snapshot(self):
        return dict(files=self.files, sources=self.sources, actions=sorted(self.actions),
                    exports=sorted(self.exports), transfers=self.transfers)

    def transfer(self, tool, source, destination):
        self.transfers.setdefault(tool, {})[Path(source).name.casefold()] = Path(destination).name.casefold()

    def record(self, root_key, relative, sha, *, export=False):
        # None records a confirmed deletion. An empty file has a real SHA-256.
        self.files.setdefault(root_key, {})[relative] = sha
        if export:
            self.exports.add((root_key, relative))
        elif sha is None:
            self.exports.discard((root_key, relative))

    def web(self, tool, result):
        for item in result if isinstance(result, list) else [result]:
            if not isinstance(item, dict):
                continue
            url = str(item.get("url") or "").strip()
            try:
                address = urlsplit(url)
                if address.scheme not in ("https", "http") or not address.hostname or address.username is not None:
                    continue
            except ValueError:
                continue
            if not str(item.get("content") or item.get("title") or item.get("links") or item.get("forms") or "").strip():
                continue
            if tool == "fetch" or url not in self.sources:
                self.sources[url] = {"url": url, "title": str(item.get("title") or urlsplit(url).hostname)[:200],
                                     "kind": "page" if tool == "fetch" else "search result"}

    def verify_files(self, roots, task_path, *, reopen=True):
        for folder, entries in self.files.items():
            for name, expected in entries.items():
                path = task_path(roots[folder], name)
                if expected is None:
                    if path.exists():
                        raise ValueError(f"Deleted file has reappeared: {path}")
                elif not path.is_file() or digest(path) != expected:
                    raise ValueError(f"Output missing or changed since it was saved: {path}. Inspect it again.")
                elif reopen and (folder, name) in self.exports:
                    validate_export(path)

    def missing(self, task, answer, local_only, roots=None, directions=()):
        """Return actionable feedback for a premature finish, without trusting a plan flag."""
        outputs = {Path(name).name.casefold() for entries in self.files.values()
                   for name, sha in entries.items() if sha is not None}
        readonly = read_only(task, directions)
        requested = requested_outputs(task)
        for note in directions:
            new = requested_outputs(note)
            if _NO_WRITE.search(note) and not new:
                requested.clear()
                task = note
            if re.search(r"\b(?:instead|rather than|change the (?:file)?name|rename it)\b", note, re.I):
                if not new:
                    new = requested_outputs("Save " + note)
                if new:
                    requested = set()
                    task = note
            requested.update(new)
        task = "\n".join([task, *directions])
        missing = ((set() if readonly else requested) | requested_outputs(answer)) - outputs
        if missing:
            return "Missing requested file actions for " + ", ".join(sorted(missing))
        if not readonly and not outputs and any(not _NEGATIVE.search(task[:m.start()]) for m in _SAVE.finditer(task)):
            return "No file was saved. Use the appropriate write, transfer or export tool."
        if not outputs and re.search(r"\b(?:saved|exported|created|wrote) (?:it|the (?:file|report|document))\b", answer, re.I):
            return "There is no recorded output for the claimed file action."
        deleted = {Path(name).name.casefold() for entries in self.files.values()
                   for name, sha in entries.items() if sha is None}
        for item in _FILE_ACTION.finditer("" if readonly else task):
            if _NEGATIVE.search(task[:item.start()]):
                continue
            name = Path(item["name"] or item["quoted"]).name.casefold()
            verb = item["verb"].lower()
            if verb == "delete":
                if name not in deleted:
                    return f"No confirmed deletion for {name}."
            else:
                tool = "copy_file" if verb == "copy" else "move_file"
                if name not in self.transfers.get(tool, {}):
                    return f"No {tool} action confirmed for {name}. Respect a denial and use handoff if blocked."
        for folder in ("desktop", "downloads", "documents"):
            location = re.search(
                rf"\b(?:save|write|create|export|move|copy)\b[^\n]{{0,120}}?\b(?:to|into|on|in)\s+(?:my |the )?{folder}\b", task, re.I)
            if not readonly and roots and folder in roots and location and not _NEGATIVE.search(task[:location.start()]):
                at_location = {Path(name).name.casefold() for key, entries in self.files.items()
                               for name, sha in entries.items() if sha is not None
                               and (roots[key] / name).is_relative_to(roots[folder])}
                if not at_location or (requested and not requested.intersection(at_location)):
                    return f"Missing the requested output in {folder}. Check the destination folder."
        for verb, tool in (("moved|renamed", "move_file"), ("copied", "copy_file"),
                           ("opened|launched", "launch"), ("deleted", "delete")):
            if re.search(rf"\b(?:{verb})\b", answer, re.I) and not re.search(
                    rf"\b(?:not|never|no|wasn't|weren't)\s+(?:\w+\s+)?(?:{verb})\b", answer, re.I):
                confirmed = tool in self.actions
                if tool == "launch":
                    confirmed = any(t.startswith("open_") or t in ("reveal_file", "read") for t in self.actions)
                if tool == "delete":
                    confirmed = bool(deleted)
                if not confirmed and re.search(rf"\b(?:I |I've |I have |successfully )?(?:{verb})\s+(?:the |a |your |my )?(?:file|app|folder|website|browser|{_NAME})\b", answer, re.I):
                    return f"No {tool} action was confirmed. Report only completed actions."
        if (_WEB.search(task) or re.search(r"\b(?:searched the web|checked online|browsed the web)\b", answer, re.I)) and not self.sources:
            if local_only:
                return "Web research requires web access. Local only is enabled. Explain the limitation with handoff."
            return "No web sources were retrieved. Search or read a relevant public page."
        if self.sources:
            cited = {url.rstrip(".,;:!)") for url in _URL.findall(answer)}
            unknown = cited - {url.rstrip(".,;:!)") for url in self.sources}
            if unknown:
                return "Read these links or remove unsupported citations: " + ", ".join(sorted(unknown))[:600]
        if re.search(r"\b(?:all )?tests? (?:have )?pass(?:ed)?\b|\b[1-9]\d* passed\b", answer, re.I) and "tests_passed" not in self.actions:
            return "No passing test run was recorded. Run the tests or describe the checks actually performed."
        if not readonly and re.search(r"\b(?:run|execute) (?:the |all |project )*tests?\b", task, re.I) and "tests_run" not in self.actions:
            return "Run the requested project tests before finishing."
        return ""
