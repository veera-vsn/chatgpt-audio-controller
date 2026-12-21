# ChatGPT Audio Controller

A Windows desktop utility for authorised system audio sharing,
transcription, and hands-free control of the ChatGPT desktop app,
with a window manager that can pin ChatGPT on top and keep it out of
screen shares.

## Features

- System audio capture using WASAPI
- VB-CABLE integration and automatic Windows audio switching
- Original audio settings restoration
- Real-time audio level monitoring
- Dynamic audio device discovery and GUI selection (V1.1)
- Persistent device preferences (V1.1)
- Numpad shortcuts that act on ChatGPT from any app
- **No-numpad mode**: Ctrl+Alt+number fallbacks for laptops with no numpad
- **Scroll ChatGPT**: Up / Down arrow keys scroll the conversation from any
  app (no mouse, no focus change)
- ChatGPT window manager: keep ChatGPT always on top and out of the
  taskbar / Alt+Tab, with a global show / hide hotkey
- Opacity slider and ghost (click-through) mode
- **Hide from screen share**: make the controller and ChatGPT invisible
  in meetings, recordings and screenshots while staying visible on your
  own monitor (Windows 10 2004+)
- Auto-hide when a known screen-share / recording app is detected running
- On-screen mode indicators (Pinned / Click-through / Shield)
- Panic hotkey that instantly shields and hides everything
- Mic turns back on automatically after sending
- Standalone Windows executable - no OpenAI API key required

## System Requirements

Please read this before copying the EXE to another laptop.

| Requirement | Details |
|---|---|
| **OS** | Windows only. Windows 11, or Windows 10 **version 2004 (build 19041) or newer**. The "hide from screen share" feature uses an API added in Win10 2004; on older Windows it will not work correctly. |
| **CPU** | Built for **x64 (Intel / AMD)**. On **ARM laptops** (Snapdragon / Copilot+ PCs) the app runs under emulation and the shield's process injection is unlikely to work - treat ARM as unsupported. |
| **VB-CABLE** | Must be installed separately for the audio features (see below). It cannot be bundled into the EXE because it is a kernel audio driver. |
| **Permissions** | A personal laptop with normal Windows Defender is fine. **Corporate / managed laptops** with antivirus or EDR may block the EXE or the VB-CABLE driver install, because the shield uses a code-injection technique that security tools watch for. |
| **SmartScreen** | The EXE is unsigned, so the first run shows "Windows protected your PC" -> click **More info -> Run anyway**. This happens once per machine. |

The core app (window manager, hotkeys, shield, typing) does not need
VB-CABLE; only the audio-sharing / dictation features do.

## Quick Start (prebuilt EXE, any supported laptop)

1. **Install VB-CABLE** (required for audio features):
   - Download from https://vb-audio.com/Cable/ and unzip.
   - **Right-click `VBCABLE_Setup_x64.exe` -> Run as administrator**
     (use the `_x64` installer on any modern 64-bit Windows; the plain
     `VBCABLE_Setup.exe` is only for old 32-bit Windows).
   - Click **Install Driver**, then **reboot** Windows.
2. **Run `ChatGPT-Controller.exe`.** On the first run, dismiss the
   SmartScreen prompt (More info -> Run anyway).
3. Open the **ChatGPT desktop app**.
4. Pin it with the **Pin ChatGPT on top** switch (or press
   Ctrl+Shift+Space), and use the shortcuts below.

Python is **not** required to run the prebuilt EXE.

## Installation from Source

### 1. Clone the repository

```powershell
git clone https://github.com/veera-vsn/chatgpt-audio-controller.git
cd chatgpt-audio-controller
```

### 2. Install Python (only for running from source or building the EXE)

```powershell
winget install --id Python.Python.3.11 --exact
```

**Use Python 3.11 (or 3.12).** Python 3.13 removed the `audioop` module
that the audio bridge uses, so it will not run there. On some bleeding-edge
Windows Insider builds, a PyInstaller EXE built with 3.12 can fail at
startup with `ImportError: DLL load failed while importing _tkinter`; if
you hit that, build with **3.11**, which is not affected.

### 3. Install VB-CABLE

See the Quick Start step above (download, run `VBCABLE_Setup_x64.exe`
as administrator, Install Driver, reboot).

### 4. Install Python dependencies

```powershell
python -m venv .venv
Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m pip install pyinstaller
```

## Audio Configuration

### V1.1 - Dynamic Device Selection

The V1.1 implementation introduces device selection
directly through the graphical interface.

1. Select the playback device.
2. Select the physical microphone.
3. Select VB-CABLE Output as the virtual microphone.
4. Save the configuration.
5. Start Audio Sharing.

Use Refresh Audio Devices to detect connected hardware.

Device preferences are stored locally at:

%USERPROFILE%\.chatgpt-controller\device_preferences.json

### V1.0 - Manual Endpoint Configuration

V1.0 uses machine-specific audio endpoint IDs.

To identify your audio endpoints:

```powershell
python -c "from pycaw.pycaw import AudioUtilities; print('\n'.join(str(d.FriendlyName) + ' | ' + str(d.id) for d in AudioUtilities.GetAllDevices()))"
```

Update SPEAKER_ID, MIC_ID and CABLE_ID in `controller.py`, then rebuild.

## Running from Source

```powershell
python controller.py
```

## Building the Windows Executable

```powershell
.\.venv\Scripts\python.exe -m PyInstaller --noconfirm ChatGPT-Controller.spec
```

Generated executable: `dist/ChatGPT-Controller.exe`

Python is not required when running the packaged EXE.
VB-CABLE must still be installed separately.

## Usage

1. Open ChatGPT Audio Controller.
2. Configure audio devices if using V1.1.
3. Click Start Audio Sharing.
4. Open the ChatGPT desktop application.
5. Pin it and use the shortcuts below.
6. Click Restore Normal Audio when finished.

## Global Hotkeys

These work from any application:

| Hotkey | Action |
|---|---|
| Ctrl + Shift + Space | Show / hide ChatGPT |
| Ctrl + Shift + G | Ghost (click-through) mode on / off |
| Ctrl + Shift + H | Hide from screen share on / off (the shield) |
| Ctrl + Shift + M | Minimize / restore the controller (same as the window's minimize button) |
| Ctrl + Shift + C | Bring the controller window to the front (also restores it after the minimize button) |
| Ctrl + Shift + X | Panic: shield and hide everything instantly |
| Ctrl + Shift + F12 | Restore audio and window settings, then exit |

## Numpad Shortcuts

Turn on "Numpad shortcuts" in the controller. The keys work from
any application, and those that type into ChatGPT reach it even when
another app has focus. They work with Num Lock on or off, and are not
typed into other apps while shortcuts are enabled.

| Key | Action |
|---|---|
| Numpad 1 | Mic on / off + send. First press starts ChatGPT dictation (mic on); press again to stop the mic and automatically send the dictated text (no separate Numpad 0 needed) |
| Numpad 2 | Capture the screen and send it to ChatGPT. The mic is turned off first, then the shot is pasted, the upload is waited for, Enter is pressed, and the mic is turned back on |
| Numpad 3 | Toggle click-through: turns ghost mode on and drops the cursor into ChatGPT's box so you can type through it; press again to turn it off. The other shortcuts keep working in either state |
| Numpad 0 | Press Enter in ChatGPT |

With "Mic on after send" on (the default), dictation starts again after
a message is sent (Numpad 1, Numpad 0 or Numpad 2), as soon as ChatGPT
allows it - so you can keep talking hands-free.

Numpad 2 turns the mic off before it does anything else (ChatGPT will not
accept an image while it is recording), then captures, uploads and sends
the screenshot, and finally turns the mic back on (when "Mic on after
send" is on).

To capture the screen to the clipboard without sending it, use the
**Capture + Copy** button in the controller; Numpad 2 captures and sends
in one step.

## Scroll ChatGPT (arrow keys)

Turn on **"Scroll ChatGPT (↑ ↓)"** in the controller. While it is on, the
**Up** and **Down** arrow keys scroll the pinned ChatGPT conversation from
any app, so you can read earlier messages without clicking into the window
or touching the mouse. The **▲ / ▼** buttons next to the switch do the same
on a click, whether or not the switch is on.

Scrolling never steals focus: it injects a mouse-wheel tick over the ChatGPT
window and returns the cursor to where it was, so whatever you are typing in
keeps focus. While the switch is on the arrow keys are reserved for ChatGPT
(they do not reach the focused app), so turn it off when you need the arrows
elsewhere.

The app's own floating windows are left out of its screenshots: because
the pinned ChatGPT window and the controller sit on top, every capture
(the Capture + Copy button and Numpad 2) briefly excludes them so the
shot shows the content *behind* them, not the assistant itself. This
changes only what the capture sees, not your monitor, so there is no
flicker, and your "Hide from screen share" setting is left untouched.

## No-numpad Mode (laptops without a numpad)

Turn on **"No-numpad mode (Ctrl+Alt)"** in the controller
(remembered between runs). Every numpad action then also works from the
number row with Ctrl+Alt held:

| Numpad key | No-numpad equivalent |
|---|---|
| Numpad 1 | Ctrl+Alt+1 |
| Numpad 2 | Ctrl+Alt+2 |
| Numpad 3 | Ctrl+Alt+3 |
| Numpad 0 | Ctrl+Alt+0 |

The fallbacks fire **only while both Ctrl and Alt are physically held**,
so a plain number key is never swallowed. The numpad keys keep working
too, so desktop users can leave this off.

## ChatGPT Window Manager

Turn it on or off with the "Pin ChatGPT on top" switch (on by default).
While on, the ChatGPT desktop window:

- stays above other windows
- is removed from the taskbar and Alt+Tab
- is found again automatically if ChatGPT is restarted

**Opacity slider**: makes the pinned ChatGPT see-through (20-100%,
remembered between runs).

**Ghost mode**: ChatGPT is see-through and mouse clicks pass through it
to the window underneath. Use Numpad 6 (or Ctrl+Shift+G) to toggle it;
Numpad 6 also drops the cursor into ChatGPT's box so you can type.

Turning the switch off or closing the controller restores ChatGPT's
original window settings. If the controller is killed, the next start
finds the (possibly hidden) window through
`%USERPROFILE%\.chatgpt-controller\window_state.json` and restores it.

## Hide from Screen Share (the "shield")

Uses `SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)`, available on
**Windows 10 version 2004 and newer**. When the shield is on, the
controller and the pinned ChatGPT window stay fully visible on your
physical monitor but are excluded from screen capture: they do not
appear in screen shares, recordings or screenshots.

- Toggle with the switch in the controller or **Ctrl + Shift + H**.
- **Auto-hide**: if a known screen-share / recording app (Zoom, Teams,
  OBS, etc.) is detected running, the shield is raised automatically. It
  drops again when those apps close, if auto-hide raised it.
- **Panic (Ctrl + Shift + X)**: instantly shields and hides everything.
- Mode indicators at the top of the controller show Pinned,
  Click-through and Shield state at a glance.

**Scope and honest limits.** This excludes the windows from the capture
stream only. The exclusion is exactly as strong as the Windows API:

- It works only on Windows 10 2004+ and on x64 (not ARM).
- It hides the windows from what is captured; it does **not** hide the
  fact that the app is running from other software on the same machine.
  Any local program can still see the process and can read the
  capture-exclusion flag via `GetWindowDisplayAffinity`.
- It is intended for keeping your own assistant private during ordinary
  screen shares, with the consent and authorisation of everyone
  involved. Do not use it to defeat exam proctoring, interview
  monitoring, anti-cheat or employer monitoring software.

## Privacy and Security

- Use only with appropriate consent and authorisation.
- Audio is forwarded through the local virtual audio device.
- ChatGPT processes submitted audio under its own privacy policies.
- No audio recordings are intentionally saved by the controller.
- Original Windows audio settings are backed up locally.
- Closing the controller normally stops audio sharing and restores
  settings.

## Technology Stack

- Python, CustomTkinter
- PyAudioWPatch, WASAPI, Pycaw, COMTypes
- psutil (screen-share app detection)
- VB-CABLE
- PyInstaller

## Disclaimer

This is an independent project and is not affiliated with or endorsed
by OpenAI.

Use responsibly and only in authorised environments.
