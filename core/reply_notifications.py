"""Windows tray integration and reply previews."""
import logging
import os
import re
from pathlib import Path
import subprocess


class CherryTray:
    """A notification-area icon serviced by Tk's Windows message loop."""

    def __init__(self, icon_file, dispatch):
        import win32api
        import win32con as c
        import win32gui as g

        self.gui = g
        self.instance = win32api.GetModuleHandle(None)
        self.class_name = f"CherryTray_{id(self)}"
        callback = c.WM_APP + 1
        restarted = g.RegisterWindowMessage("TaskbarCreated")

        def window_proc(hwnd, msg, wp, lp):
            if msg == restarted:
                try:
                    g.Shell_NotifyIcon(g.NIM_ADD, self.data)
                except OSError:
                    dispatch("open")
                return 0
            if msg == callback:
                if lp == c.WM_LBUTTONUP:
                    dispatch("open")
                elif lp == c.WM_RBUTTONUP:
                    menu = g.CreatePopupMenu()
                    try:
                        g.AppendMenu(menu, c.MF_STRING, 1, "Open Cherry")
                        g.AppendMenu(menu, c.MF_STRING, 2, "Quit Cherry")
                        g.SetForegroundWindow(hwnd)
                        x, y = g.GetCursorPos()
                        choice = g.TrackPopupMenu(menu, c.TPM_RETURNCMD | c.TPM_RIGHTBUTTON, x, y, 0, hwnd, None)
                        g.PostMessage(hwnd, c.WM_NULL, 0, 0)
                        if choice:
                            dispatch("quit" if choice == 2 else "open")
                    finally:
                        g.DestroyMenu(menu)
                return 0
            return g.DefWindowProc(hwnd, msg, wp, lp)

        cls = g.WNDCLASS()
        cls.hInstance, cls.lpszClassName, cls.lpfnWndProc = self.instance, self.class_name, window_proc
        g.RegisterClass(cls)
        self.hwnd = self.icon = None
        try:
            self.hwnd = g.CreateWindow(self.class_name, "Cherry", 0, 0, 0, 0, 0, 0, 0, self.instance, None)
            self.icon = g.LoadImage(0, str(icon_file), c.IMAGE_ICON, 0, 0, c.LR_LOADFROMFILE | c.LR_DEFAULTSIZE)
            self.data = (self.hwnd, 1, g.NIF_ICON | g.NIF_MESSAGE | g.NIF_TIP, callback, self.icon, "Cherry")
            g.Shell_NotifyIcon(g.NIM_ADD, self.data)
        except Exception:
            self.close()
            raise

    def close(self):
        g = self.gui
        if self.hwnd:
            try:
                g.Shell_NotifyIcon(g.NIM_DELETE, (self.hwnd, 1))
            except OSError:
                pass
            g.DestroyWindow(self.hwnd)
        if self.icon:
            g.DestroyIcon(self.icon)
        g.UnregisterClass(self.class_name, self.instance)


def reply_preview(answer):
    text = re.sub(r"(?m)^\s*`{3,}[^\n]*$", "", answer)
    text = re.sub(r"(?m)^ {0,3}#{1,6}\s+", "", text)
    text = " ".join(text.replace("**", "").replace("\x00", " ").split())
    if not text:
        return "Your reply is ready."
    # Windows counts balloon text in UTF-16 units, including emoji pairs.
    encoded = text.encode("utf-16-le", errors="replace")
    if len(encoded) <= 400:
        return text
    prefix = encoded[:398].decode("utf-16-le", errors="ignore")
    cut = prefix.rfind(" ")
    return (prefix[:cut] if cut > len(prefix) - 25 else prefix).rstrip() + "…"


def show_reply_notification(answer):
    # NotifyIcon needs to stay alive long enough for Windows to display its balloon.
    script = """
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
$icon = New-Object System.Windows.Forms.NotifyIcon
try {
    $icon.Icon = [System.Drawing.SystemIcons]::Information
    $icon.Text = 'Cherry'
    $icon.Visible = $true
    $icon.ShowBalloonTip(8000, 'Cherry', $env:CHERRY_NOTIFICATION_TEXT, [System.Windows.Forms.ToolTipIcon]::Info)
    Start-Sleep -Seconds 10
} finally {
    $icon.Dispose()
}
"""
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    try:
        subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-Command", script],
                       env={**os.environ, "CHERRY_NOTIFICATION_TEXT": reply_preview(answer)},
                       creationflags=subprocess.CREATE_NO_WINDOW, check=True, timeout=20,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        logging.getLogger(__name__).exception("Could not show the Windows reply notification")
