import os
import subprocess
import webbrowser
import platform
import shutil
import ctypes
import re
import time
from datetime import datetime

APPS = {
    "notepad": ("notepad.exe", "notepad.exe"),
    "calculator": ("calc.exe", "CalculatorApp.exe"),
    "paint": ("mspaint.exe", "mspaint.exe"),
    "file explorer": ("explorer.exe", "explorer.exe"),
    "explorer": ("explorer.exe", "explorer.exe"),
    "task manager": ("taskmgr.exe", "Taskmgr.exe"),
    "settings": ("ms-settings:", None),
}

WEBSITES = {
    "google": "https://www.google.com",
    "youtube": "https://www.youtube.com",
    "github": "https://github.com",
    "chatgpt": "https://chatgpt.com",
}

pending_close = None


def normalize(text):
    text = text.lower().strip()
    text = text.replace("'", "")
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    text = re.sub(r"\s+", " ", text)

    # Remove common conversational prefixes.
    prefixes = (
        "hey aethron ",
        "hey wake up ",
        "aethron ",
        "please ",
        "can you ",
        "could you ",
        "would you ",
    )

    changed = True
    while changed:
        changed = False
        for prefix in prefixes:
            if text.startswith(prefix):
                text = text[len(prefix):].strip()
                changed = True

    return text


def _memory_status():
    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    status = MEMORYSTATUSEX()
    status.dwLength = ctypes.sizeof(status)

    if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        total = status.ullTotalPhys / (1024 ** 3)
        available = status.ullAvailPhys / (1024 ** 3)
        return f"{available:.1f} GB available of {total:.1f} GB RAM"

    return "RAM information unavailable"


def _system_status():
    disk = shutil.disk_usage(os.environ.get("SystemDrive", "C:") + "\\")
    free_disk = disk.free / (1024 ** 3)

    return (
        f"Operating system: {platform.system()} {platform.release()}. "
        f"Processor: {platform.processor() or 'Information unavailable'}. "
        f"{_memory_status()}. "
        f"Free system drive space: {free_disk:.1f} GB."
    )


def _date_time_response(command):
    words = set(command.split())

    time_words = {"time", "clock"}
    date_words = {"date", "today", "day", "month", "year"}

    if words & time_words:
        now = datetime.now().astimezone()
        return (
            "The current local time is "
            + now.strftime("%I:%M %p")
            + "."
        )

    if words & date_words:
        now = datetime.now().astimezone()
        return (
            "Today is "
            + now.strftime("%A, %d %B %Y")
            + "."
        )

    return None


def _close_application(app_name):
    """Close an approved application and verify its process stopped."""
    executable = APPS[app_name][1]

    if not executable:
        return False

    try:
        subprocess.run(
            ["taskkill", "/IM", executable, "/T", "/F"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

        for _ in range(10):
            result = subprocess.run(
                [
                    "tasklist", "/FI",
                    f"IMAGENAME eq {executable}",
                    "/FO", "CSV", "/NH"
                ],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )

            if executable.lower() not in result.stdout.lower():
                return True

            time.sleep(0.3)

        return False

    except Exception as error:
        print(f"[Close verification error: {error}]")
        return False


def handle_system_command(text):
    global pending_close

    command = normalize(text)

    if not command:
        return None

    # Date and time: handle locally, never send to Llama.
    response = _date_time_response(command)
    if response:
        return response

    # Confirm pending close request.
    if command in ("confirm", "yes", "yes confirm"):
        if pending_close:
            command = "confirm close " + pending_close
        else:
            return "There is no application waiting for confirmation."

    if command.startswith("confirm close "):
        app_name = command[len("confirm close "):].strip()

        if not pending_close:
            return "There is no application waiting for closure confirmation."

        if app_name != pending_close:
            return f"Please confirm the pending application: {pending_close}."

        executable = APPS[pending_close][1]

        if not executable:
            pending_close = None
            return "This application cannot be closed through this control."

        closed = _close_application(app_name)
        pending_close = None

        if closed:
            return f"{app_name.capitalize()} is closed."

        return f"I could not verify that {app_name} closed. It may still be running."

    # Opening approved apps and websites.
    match = re.match(
        r"^(?:open|launch|start)\s+(.+)$",
        command
    )

    if match:
        target = match.group(1).strip()
        target = re.sub(r"\s+(please|now)$", "", target).strip()

        if target in APPS:
            executable, _ = APPS[target]

            try:
                if executable == "ms-settings:":
                    os.startfile(executable)
                else:
                    subprocess.Popen([executable])

                return f"Opening {target}."
            except Exception as error:
                return f"I could not open {target}: {error}"

        if target in WEBSITES:
            webbrowser.open(WEBSITES[target])
            return f"Opening {target} in your browser."

        return None

    # Close only approved applications.
    match = re.match(r"^(?:close|exit)\s+(.+)$", command)

    if match:
        target = match.group(1).strip()

        if target not in APPS:
            return None

        if target == "settings":
            return "Closing Settings is not supported."

        # Calculator closes directly; other applications retain confirmation.
        if target == "calculator":
            if _close_application(target):
                return "Calculator is closed."
            return "I could not verify that Calculator closed. It may still be running."

        pending_close = target

        return (
            f"Please confirm before I force close {target}. "
            f"Say confirm close {target}."
        )

    if command in (
        "system status",
        "check system status",
        "computer status",
        "how is my computer",
        "check my computer",
    ):
        try:
            return _system_status()
        except Exception as error:
            return f"I could not retrieve system status: {error}"

    return None
