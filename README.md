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
- Optional manual microphone shortcut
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

### 5. Install AutoHotkey (Optional)

```powershell
winget install --id AutoHotkey.AutoHotkey --exact
```

Start the manual microphone shortcut:

```powershell
Start-Process .\mic_hotkey.ahk
```

Supported shortcuts inside the ChatGPT desktop application:

- Shift + 1
- Shift + Numpad 1
- Ctrl + Shift + D (native ChatGPT shortcut)

AutoHotkey runs separately from the controller EXE.

### 6. Enable automatic hotkey startup (Optional)

```powershell
$startup = [Environment]::GetFolderPath("Startup")
Copy-Item .\mic_hotkey.ahk "$startup\mic_hotkey.ahk" -Force
```

The shortcut starts automatically after Windows login.

To disable automatic startup:

```powershell
Remove-Item "$startup\mic_hotkey.ahk"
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
- AutoHotkey
- PyInstaller

## Disclaimer

This is an independent project and is not affiliated
with or endorsed by OpenAI.

Use responsibly and only in authorised environments.
