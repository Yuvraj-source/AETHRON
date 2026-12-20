import ctypes
import json
import os
import re
import subprocess
from pathlib import Path
from datetime import datetime


CAPTURE_DIR = Path(r"C:\AETHRON\captures")
HOME = Path.home()


def _press_media_key(key):
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.keybd_event(key, 0, 0, 0)
    user32.keybd_event(key, 0, 2, 0)


def _volume(action):
    keys = {"up": 0xAF, "down": 0xAE, "mute": 0xAD}
    _press_media_key(keys[action])
    messages = {
        "up": "Volume increased.",
        "down": "Volume decreased.",
        "mute": "Mute toggled."
    }
    return messages[action]


def _battery():
    script = (
        "$b = Get-CimInstance Win32_Battery | Select-Object -First 1 "
        "EstimatedChargeRemaining,BatteryStatus; "
        "if ($null -eq $b) { 'NO_BATTERY' } "
        "else { $b | ConvertTo-Json -Compress }"
    )

    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive",
         "-Command", script],
        capture_output=True, text=True, timeout=12
    )

    output = result.stdout.strip()

    if result.returncode != 0:
        return "I couldn't retrieve battery information."

    if not output or output == "NO_BATTERY":
        return "No battery was detected."

    try:
        data = json.loads(output)
        percent = data.get("EstimatedChargeRemaining")
        status = data.get("BatteryStatus")

        if percent is None:
            return "Battery percentage is unavailable."

        states = {
            1: "discharging",
            2: "charging",
            3: "fully charged",
            4: "low",
            5: "critically low",
            6: "charging",
            7: "charging",
            8: "charging",
            9: "charging",
            10: "charging"
        }

        state = states.get(status, "status unknown")
        return f"Battery is at {percent} percent. Status: {state}."

    except (ValueError, AttributeError, TypeError):
        return "I couldn't interpret the battery information."


def _wifi():
    result = subprocess.run(
        ["netsh.exe", "wlan", "show", "interfaces"],
        capture_output=True, text=True, timeout=10
    )

    if result.returncode != 0:
        return "I couldn't retrieve Wi-Fi status."

    output = result.stdout

    state = re.search(
        r"^\s*State\s*:\s*(.+)$", output, re.I | re.M
    )
    ssid = re.search(
        r"^\s*SSID\s*:\s*(.+)$", output, re.I | re.M
    )

    if not state:
        return "Wi-Fi interface information is unavailable."

    if "connected" not in state.group(1).lower():
        return "Wi-Fi is not connected."

    network = ssid.group(1).strip() if ssid else "unknown network"
    return f"Wi-Fi is connected to {network}."


def _screenshot():
    CAPTURE_DIR.mkdir(parents=True, exist_ok=True)

    filename = "AETHRON_" + datetime.now().strftime(
        "%Y%m%d_%H%M%S"
    ) + ".png"

    destination = CAPTURE_DIR / filename

    script = r"""
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$screen = [System.Windows.Forms.Screen]::PrimaryScreen
$bounds = $screen.Bounds
$bitmap = New-Object System.Drawing.Bitmap($bounds.Width, $bounds.Height)
$graphics = [System.Drawing.Graphics]::FromImage($bitmap)

try {
    $graphics.CopyFromScreen(
        $bounds.Location,
        [System.Drawing.Point]::Empty,
        $bounds.Size
    )
    $bitmap.Save($env:AETHRON_SCREENSHOT_PATH,
        [System.Drawing.Imaging.ImageFormat]::Png)
}
finally {
    $graphics.Dispose()
    $bitmap.Dispose()
}
"""

    import base64

    encoded_script = base64.b64encode(
        script.encode("utf-16le")
    ).decode("ascii")

    env = os.environ.copy()
    env["AETHRON_SCREENSHOT_PATH"] = str(destination)

    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive",
         "-EncodedCommand", encoded_script],
        capture_output=True, text=True, timeout=25, env=env
    )

    if result.returncode != 0 or not destination.exists():
        return "Screenshot capture failed."

    return f"Screenshot saved in captures as {filename}."


def _open_folder(name):
    folders = {
        "downloads": HOME / "Downloads",
        "documents": HOME / "Documents",
        "desktop": HOME / "Desktop",
        "pictures": HOME / "Pictures"
    }

    folder = folders.get(name)

    if folder is None or not folder.is_dir():
        return f"The {name} folder could not be found."

    os.startfile(str(folder))
    return f"Opening {name}."


def handle_system_command_v2(text):
    command = re.sub(r"[^\w\s]", " ", text.lower())
    command = re.sub(r"\s+", " ", command).strip()

    # Volume
    if re.search(r"\b(mute|unmute)\b", command):
        return _volume("mute")

    if re.search(
        r"\b(volume up|increase volume|turn volume up|"
        r"turn it up|raise volume)\b", command
    ):
        return _volume("up")

    if re.search(
        r"\b(volume down|decrease volume|turn volume down|"
        r"turn it down|lower volume)\b", command
    ):
        return _volume("down")

    # Battery
    if re.search(
        r"\b(battery|battery status|battery percentage|"
        r"charging status)\b", command
    ):
        return _battery()

    # Wi-Fi
    if re.search(
        r"\b(wifi|wi fi|wireless status|"
        r"internet connection status)\b", command
    ):
        return _wifi()

    # Screenshot
    if re.search(
        r"\b(take a screenshot|take screenshot|"
        r"capture screenshot|screenshot)\b", command
    ):
        return _screenshot()

    # Known folders only
    match = re.search(
        r"\b(open|show)\s+(downloads|documents|desktop|pictures)\b",
        command
    )

    if match:
        return _open_folder(match.group(2))

    return None
