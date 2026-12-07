"""Launch Windows applications and web pages with explicit arguments."""
import os
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit


ALIASES = {"brave": "brave.exe", "chrome": "chrome.exe", "edge": "msedge.exe",
           "firefox": "firefox.exe", "notepad": "notepad.exe", "calculator": "calc.exe",
           "explorer": "explorer.exe", "paint": "mspaint.exe"}
BROWSERS = ("brave", "chrome", "edge", "firefox")


def executable(name):
    import winreg

    name = name.strip().lower()
    filename = ALIASES.get(name, name)
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]*\.exe", filename):
        raise ValueError("Use an app name such as Notepad or a registered executable name.")
    if filename in ("notepad.exe", "calc.exe", "explorer.exe", "mspaint.exe"):
        return Path(os.environ["SystemRoot"]) / "System32" / filename
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                registry_path = r"Software\Microsoft\Windows\CurrentVersion\App Paths" + "\\" + filename
                with winreg.OpenKey(hive, registry_path, access=winreg.KEY_READ | view) as key:
                    path = Path(os.path.expandvars(winreg.QueryValue(key, None).strip('"')))
            except OSError:
                continue
            if path.is_absolute() and path.suffix.lower() == ".exe" and path.is_file():
                return path
    raise ValueError(f"Windows has no registered executable for {name}.")


def launch(action, approve, token):
    if action["tool"] == "open_website":
        url = action["url"]
        parsed = urlsplit(url)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None
                or any(c.isspace() or ord(c) < 32 for c in url)):
            raise ValueError("Use an HTTP or HTTPS URL without embedded credentials or whitespace.")
        browser = action.get("browser", "default").strip().lower()
        if browser == "default":
            start = lambda: os.startfile(url)
        elif browser in BROWSERS:
            path = executable(browser)
            start = lambda: subprocess.Popen([str(path), url])
        else:
            raise ValueError("Choose default, Brave, Chrome, Edge, or Firefox.")
        description = f"Open {url} in {browser} browser"
    else:
        path = executable(action["app"])
        start = lambda: subprocess.Popen([str(path)])
        description = f"Launch {path}"
    if not approve(description) or token.is_set():
        return {"error": "Launch declined or cancelled. Do not retry this launch."}
    start()
    return {"launched": description, "status": "Windows accepted the launch request."}
