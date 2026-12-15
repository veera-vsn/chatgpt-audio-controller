# ChatGPT Audio Controller

A Windows desktop utility for authorised system audio
sharing and transcription using the ChatGPT desktop app.

## Features

- System audio capture using WASAPI
- VB-CABLE integration
- Automatic Windows audio switching
- Original audio settings restoration
- Real-time audio level monitoring
- Dynamic audio device discovery (V1.1)
- Audio device selection through GUI (V1.1)
- Persistent device preferences (V1.1)
- Numpad shortcuts that act on ChatGPT from any app
- ChatGPT window manager: keep ChatGPT always on top and out of the
  taskbar / Alt+Tab, with a global show / hide hotkey
- Opacity slider and ghost mode (see-through, click-through ChatGPT)
- Mic turns back on automatically after sending
- Standalone Windows executable
- No OpenAI API key required

## Architecture

System Audio -> WASAPI Loopback -> VB-CABLE -> ChatGPT

## Installation

### 1. Clone the repository

```powershell
git clone https://github.com/veera-vsn/chatgpt-audio-controller.git
cd chatgpt-audio-controller
```

### 2. Install Python

Required when running from source or building the EXE.

```powershell
winget install --id Python.Python.3.12 --exact
```

### 3. Install VB-CABLE

Download the virtual audio driver from:

https://vb-audio.com/Cable/

Install the driver and restart Windows if required.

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

V1.1 is currently undergoing final compatibility testing.

### V1.0 - Manual Endpoint Configuration

V1.0 uses machine-specific audio endpoint IDs.

To identify your audio endpoints:

```powershell
python -c "from pycaw.pycaw import AudioUtilities; print('\n'.join(str(d.FriendlyName) + ' | ' + str(d.id) for d in AudioUtilities.GetAllDevices()))"
```

Open the source file:

```powershell
notepad controller.py
```

Update these variables:

- SPEAKER_ID: Physical playback device
- MIC_ID: Physical microphone
- CABLE_ID: VB-CABLE Output

V1.0 also uses Realtek-specific device detection.
Other hardware may require additional changes.

Rebuild the executable after modifying these settings.

## Running from Source

```powershell
python controller.py
```

## Building the Windows Executable

```powershell
python -m PyInstaller --noconfirm --clean --onefile --windowed --name "ChatGPT-Controller" --collect-all customtkinter --collect-all pyaudiowpatch --collect-all pycaw --collect-all comtypes controller.py
```

Generated executable:

dist/ChatGPT-Controller.exe

Python is not required when running the packaged EXE.
VB-CABLE must still be installed separately.

## Usage

1. Open ChatGPT Audio Controller.
2. Configure audio devices if using V1.1.
3. Click Start Audio Sharing.
4. Open the ChatGPT desktop application.
5. Manually activate dictation when appropriate.
6. Click Restore Normal Audio when finished.

## Numpad Shortcuts

Turn on "Enable Numpad Shortcuts" in the controller. The keys work from
any application, and those that type into ChatGPT reach it even when
another app has focus:

| Key | Action |
|---|---|
| Numpad 1 | Start / stop ChatGPT dictation (sends Ctrl+Shift+D to ChatGPT) |
| Numpad 2 | Capture the screen and copy it to the clipboard |
| Numpad 3 | Paste the clipboard into ChatGPT |
| Numpad 0 | Press Enter in ChatGPT |
| Numpad 4 | Capture the screen and send it to ChatGPT (pastes it, waits for the upload, presses Enter) |
| Numpad 5 | Send the text selected in the current app to ChatGPT (pasted, not sent, so you can add a question) |
| Numpad 6 | Put the cursor in ChatGPT's message box to type (works in ghost mode); click another app to leave |

ChatGPT is focused just long enough to receive the keys, then focus
returns to the app you were using. Nothing is sent if ChatGPT cannot be
focused (for example while it is hidden). The keys work with Num Lock on
or off, and are not typed into other apps while shortcuts are enabled.

With "Mic on after send" on (the default), dictation starts again after
Numpad 0 or Numpad 4 sends a message, as soon as ChatGPT allows it. If you
were already dictating, the mic is left alone.

Numpad 5 copies the selection with Ctrl+C (Ctrl+Insert in terminals, where
Ctrl+C would stop the running command), so it replaces the clipboard.

## ChatGPT Window Manager

Built into the controller (formerly the separate ChatGPTWindowManager app).
Turn it on or off with the "Pin ChatGPT on top" switch (on by default).

While on, the ChatGPT desktop window:

- stays above other windows
- is removed from the taskbar and Alt+Tab
- is found again automatically if ChatGPT is restarted

Global hotkeys (work from any application):

- Ctrl + Shift + Space: show / hide ChatGPT
- Ctrl + Shift + G: ghost mode on / off
- Ctrl + Shift + F12: restore audio and window settings, then exit

Opacity slider: makes the pinned ChatGPT see-through (20-100%,
remembered between runs).

Ghost mode: ChatGPT is see-through and mouse clicks pass through it to
the window underneath (at the slider's opacity, or 60% if the slider is at
100%). Use Numpad 6 to type into ChatGPT while in ghost mode. Ghost mode
always starts off.

Turning the switch off or closing the controller restores ChatGPT's
original window settings and shows it again if it was hidden. If the
controller is killed, the next start finds the (possibly hidden) window
through `%USERPROFILE%\.chatgpt-controller\window_state.json` and
restores it correctly.

## Privacy and Security

- Use only with appropriate consent and authorisation.
- Audio is forwarded through the local virtual audio device.
- ChatGPT processes submitted audio under its own privacy policies.
- No audio recordings are intentionally saved by the controller.
- Original Windows audio settings are backed up locally.
- Closing the controller normally stops audio sharing and restores settings.

## Version Roadmap

### V1.0 - Released

- Audio routing
- Audio controller GUI
- Automatic device switching
- Audio settings restoration
- Manual microphone shortcut
- Windows EXE

### V1.1 - Final Testing

- Dynamic audio device discovery
- Audio device selection
- Persistent device preferences
- Removal of hardcoded endpoint IDs
- Improved hardware portability

### V2.0 - Planned

- Standard full-screen screenshot capture
- MSS integration
- Native-resolution PNG support
- Screenshot controls
- User-initiated sharing with ChatGPT
- Floating controller interface
- Combined audio and screenshot functionality

Screenshot features will respect application capture restrictions.

## Technology Stack

- Python
- CustomTkinter
- PyAudioWPatch
- WASAPI
- Pycaw
- COMTypes
- VB-CABLE
- PyInstaller

## Disclaimer

This is an independent project and is not affiliated
with or endorsed by OpenAI.

Use responsibly and only in authorised environments.
