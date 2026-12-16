"""Heuristic detection of apps that can capture the screen.

Windows gives no public "am I being captured right now?" signal, so this
watches for processes of well-known screen-sharing, conferencing, recording
and remote-control apps. When one is running we treat the screen as "at risk"
and the controller can auto-enable the capture shield.

This detects that such an app is RUNNING, which for conferencing apps can be
a little before an actual share starts - deliberately cautious, so you are
never caught out. Browser-based sharing (Meet/Zoom web) cannot be told apart
from ordinary browsing and is not detected here.
"""

import psutil

# process-name substring (lowercase, no .exe) -> friendly label
CAPTURE_APPS = {
    "zoom": "Zoom",
    "teams": "Teams",
    "ms-teams": "Teams",
    "webex": "Webex",
    "atmgr": "Webex",
    "gotomeeting": "GoToMeeting",
    "g2mcomm": "GoToMeeting",
    "skype": "Skype",
    "discord": "Discord",
    "slack": "Slack",
    "obs": "OBS",
    "obs64": "OBS",
    "obs32": "OBS",
    "bandicam": "Bandicam",
    "camtasia": "Camtasia",
    "snagit": "Snagit",
    "snagiteditor": "Snagit",
    "screentogif": "ScreenToGif",
    "anydesk": "AnyDesk",
    "teamviewer": "TeamViewer",
    "rustdesk": "RustDesk",
}


def _label_for(process_name):
    name = process_name.lower()

    if name.endswith(".exe"):
        name = name[:-4]

    # Exact stem match first (avoids e.g. "teamviewer" matching "team").
    if name in CAPTURE_APPS:
        return CAPTURE_APPS[name]

    return None


def detected_apps():
    """Friendly names of capture-capable apps currently running (no repeats,
    order stable). Never raises: a process that vanishes mid-scan is skipped."""
    found = []

    for proc in psutil.process_iter(["name"]):
        try:
            label = _label_for(proc.info["name"] or "")
        except (psutil.NoSuchProcess, psutil.AccessDenied, KeyError, TypeError):
            continue

        if label and label not in found:
            found.append(label)

    return found
