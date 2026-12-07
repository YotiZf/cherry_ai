"""Run an existing project test suite and inspect its output."""
import os
import re
from pathlib import Path
from queue import Empty, SimpleQueue
import shlex
import signal
import subprocess
from tempfile import TemporaryFile
from threading import Event, Thread
from time import monotonic, sleep
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

from run_engine import clean_env, kill_tree, python_exe


class FailedChecks(str):
    """Preserve the exit status independently of model or test output."""


class PassedChecks(str):
    """Every detected suite exited cleanly and reported at least one passing test."""


class UnverifiedChecks(str):
    """No suite was detected. Syntax may have been checked separately."""


JS_SUFFIXES = {".js", ".cjs", ".mjs"}


def project_commands(folder):
    tests = folder / "tests"
    candidates = list(folder.glob("test_*.py"))
    candidates.extend(folder.glob("*_test.py"))
    if tests.is_dir():
        candidates.extend(tests.rglob("test_*.py"))
        candidates.extend(tests.rglob("*_test.py"))
    commands = []
    if candidates or (folder / "pytest.ini").is_file():
        interpreter = (folder / ".venv" /
                       ("Scripts/python.exe" if os.name == "nt" else "bin/python"))
        commands.append([str(interpreter) if interpreter.is_file() else python_exe(), "-m", "pytest"])
    if tests.is_dir():
        node_tests = sorted(path.relative_to(folder).as_posix()
                            for path in tests.rglob("*")
                            if path.is_file() and (path.name.startswith("test_")
                            or ".test." in path.name or path.name.endswith("_test.cjs"))
                            and path.suffix in JS_SUFFIXES)
        if node_tests:
            commands.append(["node", "--test", *node_tests])
    return commands


def needs_checks(path):
    code = {".py", ".pyi", ".js", ".cjs", ".mjs", ".jsx", ".ts", ".tsx"}
    config = {"pytest.ini", "pyproject.toml", "setup.cfg", "package.json",
              "requirements.txt", "requirements-dev.txt"}
    return path.suffix.lower() in code or path.name in config


def verify_changes(folder, changes, report, stop, approve_install=None):
    """Run detected suites after Cherry applies code changes."""
    if not any(needs_checks(change["target"]) for change in changes):
        return ""
    paths = [change["target"] for change in changes if change["target"].is_file()]
    return run_detected_tests(folder, report, stop, approve_install,
                              python_files=[p for p in paths if p.suffix.lower() == ".py"],
                              javascript_files=[p for p in paths if p.suffix.lower() in JS_SUFFIXES])


def _check_syntax(folder, python_files, javascript_files, report, stop):
    results = ["No supported test suite was detected. Behavior is unverified."]
    for language, paths in (("Python", python_files), ("JavaScript", javascript_files)):
        if not paths:
            continue
        report(f"Checking {language} syntax without executing the application…")
        errors = []
        for path in dict.fromkeys(paths):
            if stop.is_set():
                return FailedChecks("Syntax check stopped.")
            try:
                if path.resolve() != path or not path.is_relative_to(folder) or path.stat().st_size > 2_000_000:
                    raise ValueError("Linked, out of scope or too large for syntax checks.")
                if language == "Python":
                    compile(path.read_bytes(), str(path), "exec", dont_inherit=True)
                else:
                    status, output = run_tests(["node", "--check", str(path)], folder, 10, stop)
                    if not status.startswith("Passed (exit 0)"):
                        errors.append(f"{path.name}: {status}\n{output[:700]}")
            except (OSError, SyntaxError, ValueError, RecursionError) as exc:
                errors.append(f"{path.name}: {exc}")
        if errors:
            results.append(f"{language} syntax failed:\n" + "\n".join(errors[:10]))
            return FailedChecks("\n".join(results))
        results.append(f"{language} syntax passed for {len(set(paths))} file(s).")
    return UnverifiedChecks("\n".join(results))


def _has_passing_tests(args, output):
    """Read the runner's final summary. A skipped suite can still exit with zero."""
    output = re.sub(r"\x1b\[[0-9;]*m", "", output)
    if args[1] == "--test":
        counts = re.findall(r"^\s*(?:#|ℹ)\s+pass\s+(\d+)\s*$", output, re.M)
        return bool(counts) and int(counts[-1]) > 0
    for line in reversed(output.splitlines()):
        if re.search(r"\bin [\d.]+s\b", line):
            return bool(re.search(r"\b[1-9]\d* passed\b", line))
    return False


def run_detected_tests(folder, report, stop, approve_install=None, *, python_files=None, javascript_files=None):
    if stop.is_set():
        return FailedChecks("Checks stopped.")
    try:
        commands = project_commands(folder)
    except OSError as exc:
        return FailedChecks(f"Automatic tests could not be detected. {exc}")
    if not commands:
        if python_files is None:
            python_files = sorted(folder.glob("*.py"))
        if javascript_files is None:
            javascript_files = sorted(p for p in folder.iterdir() if p.suffix.lower() in JS_SUFFIXES and p.is_file())
        return _check_syntax(folder, python_files, javascript_files, report, stop)
    results = []
    failed = False
    for args in commands:
        if stop.is_set():
            results.append("Remaining tests stopped.")
            failed = True
            break
        command = command_text(args)
        report(f"Running project tests: {command}")
        try:
            status, output = run_with_dependencies(args, folder, 120, stop, report, approve_install)
        except OSError as exc:
            status, output = "Could not start tests.", str(exc)
        if status.startswith("Passed (exit 0)") and not _has_passing_tests(args, output):
            status = "No passing tests confirmed. Check for skipped tests or a missing runner summary."
        report(f"Project tests: {status}")
        failed |= not status.startswith("Passed (exit 0)")
        excerpt = output.strip()
        if len(excerpt) > 2500:
            excerpt = "[Earlier output omitted]\n" + excerpt[-2500:]
        results.append(f"{command}\n{status}" + (f"\n{excerpt}" if excerpt else ""))
    summary = "Automatic test results\n\n" + "\n\n".join(results)
    return FailedChecks(summary) if failed else PassedChecks(summary)


def run_with_dependencies(args, folder, timeout, stop, report, approve_install):
    status, output = run_tests(args, folder, timeout, stop)
    if not approve_install or len(args) < 3 or args[1] != "-m":
        return status, output
    attempted = set()
    packages = {"pytest": "pytest", "PIL": "Pillow", "cv2": "opencv-python",
                "yaml": "PyYAML", "docx": "python-docx", "fitz": "PyMuPDF",
                "pymupdf": "PyMuPDF", "sklearn": "scikit-learn",
                "numpy": "numpy", "pandas": "pandas", "requests": "requests",
                "httpx": "httpx", "openai": "openai", "scipy": "scipy"}
    for _ in range(3):
        if stop.is_set() or not status.startswith("Failed"):
            break
        missing = re.search(r"No module named\s+['\"]?([A-Za-z_][\w.]*)", output)
        if not missing:
            break
        module = missing[1].split(".")[0]
        package = packages.get(module)
        if not package:
            for requirement_file in Path(folder).glob("requirements*.txt"):
                for line in requirement_file.read_text(encoding="utf-8-sig").splitlines():
                    match = re.match(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)", line)
                    if match and match[1].replace("-", "_").casefold() == module.casefold():
                        package = match[1]
        if not package or package in attempted:
            break
        attempted.add(package)
        command = [args[0], "-m", "pip", "install", package]
        question = (f"Tests need the missing Python library {module}.\n\n"
                    f"Install {package} into the environment used by {args[0]}?\n\n"
                    f"{command_text(command)}\n\nThis downloads and installs third-party code, then retries the tests.")
        if not approve_install(question):
            output += f"\nInstallation of {package} was declined. Tests remain unsuccessful."
            break
        if stop.is_set():
            break
        report(f"Installing {package} into {args[0]}")
        installed, log = run_tests(command, folder, 180, stop)
        if not installed.startswith("Passed"):
            return installed, f"Could not install {package}.\n{log}"
        report(f"Installed {package}. Retrying tests.")
        status, output = run_tests(args, folder, timeout, stop)
    return status, output


def command_text(args):
    return subprocess.list2cmdline(args) if os.name == "nt" else shlex.join(args)


def parse_command(text):
    if os.name != "nt":
        return shlex.split(text)
    import ctypes
    from ctypes import wintypes

    split = ctypes.windll.shell32.CommandLineToArgvW
    split.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
    split.restype = ctypes.POINTER(wintypes.LPWSTR)
    free = ctypes.windll.kernel32.LocalFree
    free.argtypes = [wintypes.HLOCAL]
    free.restype = wintypes.HLOCAL
    count = ctypes.c_int()
    args = split("command " + text, ctypes.byref(count))
    if not args:
        raise ValueError("Could not read the test command.")
    try:
        return args[1:count.value]
    finally:
        free(args)


def run_tests(args, folder, timeout, stop):
    """Run the exact executable and arguments, returning its status and report."""
    if stop.is_set():
        return "Stopped.", ""
    start = monotonic()
    with TemporaryFile() as output:
        windows = os.name == "nt"
        flags = subprocess.CREATE_NO_WINDOW if windows else 0
        with subprocess.Popen(args, cwd=folder, env=clean_env(), stdin=subprocess.DEVNULL,
                              stdout=output, stderr=subprocess.STDOUT, creationflags=flags,
                              start_new_session=not windows) as proc:
            reason = None
            while proc.poll() is None:
                if stop.is_set():
                    reason = "Stopped."
                elif monotonic() - start >= timeout:
                    reason = "Timed out."
                if reason:
                    if windows:
                        kill_tree(proc)
                        if proc.poll() is None:
                            proc.kill()
                    else:
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                    break
                sleep(0.1)
            code = proc.wait()
        size = output.seek(0, os.SEEK_END)
        limit = 80_000
        output.seek(max(0, size - limit))
        report = output.read(limit).decode("utf-8", errors="replace")
        if size > limit:
            report = "[Earlier output omitted]\n" + report
    result = reason or ("Passed (exit 0)." if code == 0 else f"Failed (exit {code}).")
    return f"{result} {monotonic() - start:.1f} s", report


class ProjectTests(tk.Toplevel):
    def __init__(self, app, folder):
        super().__init__(app)
        self.title("Cherry - Project tests")
        self.geometry("760x530")
        self.stop_event = None
        self.results = SimpleQueue()
        self.folder = tk.StringVar(value=str(folder) if folder else "")
        self.command = tk.StringVar()
        self.timeout = tk.StringVar(value="120")
        self.status = tk.StringVar(value="Choose a project folder and review the test command.")
        panel = ttk.Frame(self, padding=12)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text="Project folder").pack(anchor="w")
        folder_row = ttk.Frame(panel)
        folder_row.pack(fill="x", pady=(2, 8))
        ttk.Entry(folder_row, textvariable=self.folder).pack(side="left", fill="x", expand=True)
        ttk.Button(folder_row, text="Browse...", command=self.browse).pack(side="left", padx=5)
        ttk.Button(folder_row, text="Detect tests", command=self.detect).pack(side="left")
        ttk.Label(panel, text="Test command").pack(anchor="w")
        self.commands = ttk.Combobox(panel, textvariable=self.command)
        self.commands.pack(fill="x", pady=(2, 8))
        actions = ttk.Frame(panel)
        actions.pack(fill="x")
        self.run_button = ttk.Button(actions, text="Run tests", command=self.start)
        self.run_button.pack(side="left")
        self.stop_button = ttk.Button(actions, text="Stop", command=self.stop, state="disabled")
        self.stop_button.pack(side="left", padx=6)
        ttk.Label(actions, text="Timeout (seconds)").pack(side="left", padx=(8, 4))
        ttk.Entry(actions, width=6, textvariable=self.timeout).pack(side="left")
        self.log = scrolledtext.ScrolledText(panel, wrap="word", state="disabled")
        self.log.pack(fill="both", expand=True, pady=8)
        ttk.Label(panel, textvariable=self.status, wraplength=680).pack(anchor="w")
        self.protocol("WM_DELETE_WINDOW", self.close)
        if folder:
            self.detect()

    def browse(self):
        folder = filedialog.askdirectory(parent=self, initialdir=self.folder.get() or None)
        if folder:
            self.folder.set(folder)
            self.detect()

    def detect(self):
        folder = Path(self.folder.get()).expanduser()
        if not self.folder.get().strip() or not folder.is_dir():
            self.status.set("Choose an existing project folder.")
            return
        commands = [command_text(args) for args in project_commands(folder)]
        self.commands.configure(values=commands)
        self.command.set(commands[0] if commands else "")
        self.status.set("Review the command, then run it." if commands
                        else "No supported test suite detected. Enter your test command.")

    def show(self, text):
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.insert("1.0", text)
        self.log.configure(state="disabled")

    def start(self):
        if self.stop_event:
            return
        folder = Path(self.folder.get()).expanduser().resolve()
        command = self.command.get().strip()
        try:
            if not self.folder.get().strip() or not folder.is_dir():
                raise ValueError("Choose an existing project folder.")
            args = parse_command(command)
            if not args or not args[0]:
                raise ValueError("Enter a test command.")
            timeout = int(self.timeout.get())
            if timeout < 1:
                raise ValueError("Timeout must be a positive number of seconds.")
        except (ValueError, OSError) as exc:
            self.status.set(str(exc))
            return
        self.stop_event = stop = Event()
        self.run_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        header = f"{folder}\n{command}\n\n"
        self.show(header)
        self.status.set("Running tests...")

        def worker():
            try:
                def approve(question):
                    response = SimpleQueue()
                    self.results.put(("permission", (question, response)))
                    while not stop.is_set():
                        try:
                            return response.get(timeout=.1)
                        except Empty:
                            continue
                    return False
                result = run_with_dependencies(args, folder, timeout, stop, lambda _: None, approve)
            except OSError as exc:
                result = ("Could not run tests.", str(exc))
            self.results.put(result)

        def poll():
            try:
                status, output = self.results.get_nowait()
            except Empty:
                self.after(100, poll)
                return
            if status == "permission":
                question, response = output
                response.put(not stop.is_set() and messagebox.askyesno(
                    "Install missing library?", question, parent=self))
                self.after(100, poll)
                return
            self.stop_event = None
            self.run_button.configure(state="normal")
            self.stop_button.configure(state="disabled")
            self.show(header + status + "\n\n" + output)
            self.status.set(status)

        Thread(target=worker, daemon=True).start()
        self.after(100, poll)

    def stop(self):
        if self.stop_event:
            self.stop_event.set()

    def close(self):
        self.stop()
        self.destroy()
