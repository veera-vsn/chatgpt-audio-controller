# ChatGPT Audio Controller

A Windows utility for authorised audio sharing and transcription.

## Version 1.0.0

### Features
- WASAPI system audio capture
- VB-CABLE integration
- Automatic audio device switching
- Original audio settings restoration
- Real-time audio monitoring
- CustomTkinter GUI
- Optional manual microphone shortcut

## Installation

### 1. Install Python

```powershell
winget install --id Python.Python.3.12 --exact
```

### 2. Install VB-CABLE

Download and install the driver from:
https://vb-audio.com/Cable/

Restart Windows if required.

### 3. Install project dependencies

```powershell
python -m venv .venv
Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m pip install pyinstaller
```

### 4. Identify audio endpoint IDs

```powershell
python -c "from pycaw.pycaw import AudioUtilities; print('\n'.join(str(d.FriendlyName) + ' | ' + str(d.id) for d in AudioUtilities.GetAllDevices()))"
```

Open the configuration in controller.py:

```powershell
notepad controller.py
```

Update these variables with your computer's endpoint IDs:

- SPEAKER_ID: Physical speakers
- MIC_ID: Physical microphone
- CABLE_ID: VB-CABLE Output

The current release uses Realtek-specific device detection.
Other audio hardware may require additional code changes.

### 5. Optional AutoHotkey installation

```powershell
winget install --id AutoHotkey.AutoHotkey --exact
```

Launch the provided manual shortcut script:

```powershell
Start-Process .\mic_hotkey.ahk
```

The shortcut is separate from the controller executable.

### 6. Run the application

```powershell
python controller.py
```

### 7. Build the Windows executable

```powershell
python -m PyInstaller --noconfirm --clean --onefile --windowed --name "ChatGPT-Controller" --collect-all customtkinter --collect-all pyaudiowpatch --collect-all pycaw --collect-all comtypes controller.py
```

The executable is generated at:

dist/ChatGPT-Controller.exe

## V1.1 Roadmap

- Dynamic audio endpoint discovery
- Playback device selection
- Physical microphone selection
- Virtual audio device selection
- Refresh audio devices
- Persistent device configuration
- Remove hardcoded endpoint IDs
- Support additional audio hardware
- Portable Windows executable

## Usage and limitations

Use only with appropriate consent and authorisation.
VB-CABLE must be installed separately.
Automatic microphone reactivation is not implemented.
The V1.0 executable contains machine-specific audio settings.

This is an independent project, not affiliated with OpenAI.
