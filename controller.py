
import customtkinter as ctk
import pyaudiowpatch as pyaudio
import threading
import time
import json
import winreg
from pathlib import Path
from array import array

from pycaw.pycaw import AudioUtilities
from pycaw.constants import ERole
from device_selector import DeviceSelector
from screenshot_panel import ScreenshotPanel
from shortcut_manager import ShortcutManager
from audio_devices import get_audio_devices, get_default_device


ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

RATE = 48000
CHANNELS = 2
CHUNK = 1024

ROLES = [
    ERole.eConsole,
    ERole.eMultimedia,
    ERole.eCommunications
]

CONFIG_DIR = Path.home() / ".chatgpt-controller"
CONFIG_DIR.mkdir(exist_ok=True)

CONFIG_FILE = CONFIG_DIR / "audio_settings.json"

# Windows "Communications activity" setting (Sound > Communications tab).
# When an app opens a communications microphone (e.g. pressing the mic button
# in ChatGPT), Windows lowers all other sounds by 80% by default, which also
# lowers the loopback audio sent to ChatGPT. 3 = "Do nothing".
DUCKING_KEY = r"Software\Microsoft\Multimedia\Audio"
DUCKING_VALUE = "UserDuckingPreference"
DUCKING_DO_NOTHING = 3


def get_ducking_preference():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, DUCKING_KEY) as key:
            return winreg.QueryValueEx(key, DUCKING_VALUE)[0]
    except FileNotFoundError:
        return None


def set_ducking_preference(value):
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, DUCKING_KEY) as key:
        if value is None:
            try:
                winreg.DeleteValue(key, DUCKING_VALUE)
            except FileNotFoundError:
                pass
        else:
            winreg.SetValueEx(key, DUCKING_VALUE, 0, winreg.REG_DWORD, value)


def get_active_device_ids():
    return {
        device.id
        for device in AudioUtilities.GetAllDevices()
        if getattr(device.state, "value", device.state) == 1
    }


class AudioController(ctk.CTk):

    def __init__(self):
        super().__init__()

        self.title("ChatGPT Audio Controller")
        self.geometry("520x760")
        self.resizable(True, True)
        self.configure(fg_color="#111318")

        self.stop_event = threading.Event()
        self.worker = None
        self.level = 0
        self.status = "Standby"
        self.restoring = False
        self.closing = False
        self.profile_changed = False

        self.build_ui()
        self.protocol("WM_DELETE_WINDOW", self.close_app)

        if CONFIG_FILE.exists():
            self.profile_changed = True
            self.restore_devices()

        self.selector.refresh_devices()
        self.update_ui()

    # --------------------------------------------------
    # GUI
    # --------------------------------------------------

    def build_ui(self):
        self.content = ctk.CTkScrollableFrame(
            self,
            fg_color="transparent"
        )
        self.content.pack(fill="both", expand=True)


        ctk.CTkLabel(
            self.content,
            text="ChatGPT Controller",
            font=("Segoe UI", 26, "bold")
        ).pack(pady=(12, 0))

        ctk.CTkLabel(
            self.content,
            text="Audio & Screenshot Controller | V2.0",
            text_color="#9CA3AF",
            font=("Segoe UI", 12)
        ).pack(pady=(0, 6))

        self.status_label = ctk.CTkLabel(
            self.content,
            text="Standby",
            text_color="#9CA3AF",
            font=("Segoe UI", 16, "bold")
        )

        self.status_label.pack(pady=2)

        frame = ctk.CTkFrame(
            self.content,
            fg_color="#20232B",
            corner_radius=14
        )

        frame.pack(fill="x", padx=25, pady=6)

        self.selector = DeviceSelector(frame)
        self.selector.pack(fill="x", padx=8, pady=8)

        self.level_label = ctk.CTkLabel(
            frame,
            text="Live Audio Level: 0%",
            text_color="#9CA3AF"
        )

        self.level_label.pack()

        self.meter = ctk.CTkProgressBar(
            frame,
            progress_color="#22C55E",
            fg_color="#393D46",
            height=9
        )

        self.meter.pack(
            fill="x",
            padx=20,
            pady=(6, 12)
        )

        self.meter.set(0)

        self.screenshot_panel = ScreenshotPanel(self.content)
        self.screenshot_panel.pack(fill="x", padx=25, pady=6)

        self.shortcuts = ShortcutManager(
            self, self.screenshot_panel
        )

        # Lives inside the screenshot panel so it stays visible without
        # scrolling on scaled (125%+) displays.
        self.shortcut_switch = ctk.CTkSwitch(
            self.screenshot_panel,
            text="Enable Numpad Shortcuts",
            command=self.toggle_shortcuts
        )
        self.shortcut_switch.pack(
            pady=(4, 0),
            before=self.screenshot_panel.status
        )

        # Start and Restore side by side to save vertical space.
        buttons = ctk.CTkFrame(self.content, fg_color="transparent")
        buttons.pack(fill="x", padx=25, pady=(6, 0))
        buttons.grid_columnconfigure((0, 1), weight=1, uniform="buttons")

        self.start_button = ctk.CTkButton(
            buttons,
            text="START SHARING",
            font=("Segoe UI", 13, "bold"),
            height=46,
            corner_radius=9,
            fg_color="#15803D",
            hover_color="#166534",
            command=self.start_sharing
        )

        self.start_button.grid(row=0, column=0, sticky="ew", padx=(0, 5))

        self.restore_button = ctk.CTkButton(
            buttons,
            text="RESTORE AUDIO",
            font=("Segoe UI", 13, "bold"),
            height=46,
            corner_radius=9,
            fg_color="#B91C1C",
            hover_color="#991B1B",
            command=self.restore_audio
        )

        self.restore_button.grid(row=0, column=1, sticky="ew", padx=(5, 0))

        ctk.CTkLabel(
            self.content,
            text="Authorised audio sharing only",
            text_color="#6B7280",
            font=("Segoe UI", 11)
        ).pack(pady=5)

    # --------------------------------------------------
    # Windows audio configuration
    # --------------------------------------------------

    def backup_devices(self):

        if CONFIG_FILE.exists():
            raise RuntimeError(
                "Restore the previous audio profile first."
            )

        enum = AudioUtilities.GetDeviceEnumerator()

        settings = {}

        for flow in (0, 1):
            for role in range(3):

                device = enum.GetDefaultAudioEndpoint(
                    flow,
                    role
                )

                settings[f"{flow}_{role}"] = device.GetId()

        settings["ducking"] = get_ducking_preference()

        temp_file = CONFIG_FILE.with_suffix(".tmp")

        temp_file.write_text(
            json.dumps(settings, indent=4),
            encoding="utf-8"
        )

        temp_file.replace(CONFIG_FILE)

    def configure_sharing(self):

        selected = self.selector.get_selected_devices()
        speakers, microphones, cables = get_audio_devices()
        for key, devices in (("speaker_id", speakers),
                             ("mic_id", microphones),
                             ("cable_id", cables)):
            if selected[key] not in devices.values():
                raise RuntimeError("Selected device unavailable; refresh devices.")
        cable_name = next(name for name, endpoint in cables.items()
                          if endpoint == selected["cable_id"])
        if "16ch" in cable_name.lower() or "vb-audio virtual cable" not in cable_name.lower():
            raise RuntimeError("Select standard VB-CABLE Output.")
        self.selected = selected
        self.backup_devices()
        self.profile_changed = True

        AudioUtilities.SetDefaultDevice(
            self.selected["speaker_id"],
            roles=ROLES
        )

        # Virtual microphone for regular audio input.
        AudioUtilities.SetDefaultDevice(
            self.selected["cable_id"],
            roles=[
                ERole.eConsole,
                ERole.eMultimedia
            ]
        )

        # Physical microphone remains available
        # as the communications microphone.
        AudioUtilities.SetDefaultDevice(
            self.selected["mic_id"],
            roles=[
                ERole.eCommunications
            ]
        )

        # Stop Windows lowering the shared audio when ChatGPT opens the mic.
        set_ducking_preference(DUCKING_DO_NOTHING)

    def restore_devices(self):

        try:

            if CONFIG_FILE.exists():

                settings = json.loads(
                    CONFIG_FILE.read_text(
                        encoding="utf-8"
                    )
                )

                active_ids = get_active_device_ids()

                for flow in (0, 1):
                    for role in range(3):

                        device_id = settings[
                            f"{flow}_{role}"
                        ]

                        # A device unplugged since the backup can't be
                        # restored; skip it instead of locking the app.
                        if device_id not in active_ids:
                            continue

                        AudioUtilities.SetDefaultDevice(
                            device_id,
                            roles=[ROLES[role]]
                        )

                if "ducking" in settings:
                    set_ducking_preference(settings["ducking"])

                CONFIG_FILE.unlink()

            self.profile_changed = False
            self.status = "Normal Audio Restored"

            return True

        except Exception as e:

            self.status = f"Restore error: {e}"
            return False

    # --------------------------------------------------
    # Audio device detection
    # --------------------------------------------------

    def find_devices(self, p):

        # Default playback has already been set to the selected endpoint.
        source = p.get_default_wasapi_loopback()
        wasapi = p.get_host_api_info_by_type(pyaudio.paWASAPI)
        targets = []
        for i in range(p.get_device_count()):
            device = p.get_device_info_by_index(i)
            if device["hostApi"] != wasapi["index"]:
                continue
            name = device["name"].lower()
            if ("cable input" in name and "vb-audio virtual cable" in name
                    and "16ch" not in name
                    and device["maxOutputChannels"] >= CHANNELS
                    and not device.get("isLoopbackDevice")):
                targets.append(i)
        if len(targets) != 1:
            raise RuntimeError("Expected exactly one standard VB-CABLE Input.")
        if source["maxInputChannels"] < CHANNELS:
            raise RuntimeError("Selected playback device does not support stereo capture.")
        return source["index"], targets[0]

    # --------------------------------------------------
    # Start audio sharing
    # --------------------------------------------------

    def start_sharing(self):

        if self.worker and self.worker.is_alive():
            return

        if self.restoring or self.profile_changed:
            return

        self.status = "Configuring Audio"

        try:

            self.configure_sharing()
            if get_default_device(0) != self.selected["speaker_id"]:
                raise RuntimeError("Windows did not switch playback to the selected device.")

            self.stop_event.clear()

            self.status = "Connecting"

            self.worker = threading.Thread(
                target=self.audio_worker,
                daemon=True
            )

            self.worker.start()

        except Exception as e:

            error = str(e)

            if self.profile_changed:
                restored = self.restore_devices()
            else:
                restored = True

            if restored:
                self.status = f"Error: {error}"

    # --------------------------------------------------
    # Audio bridge
    # --------------------------------------------------

    def audio_worker(self):

        p = None
        source = None
        target = None

        try:

            p = pyaudio.PyAudio()

            source_id, target_id = self.find_devices(p)

            source = p.open(
                format=pyaudio.paInt16,
                channels=CHANNELS,
                rate=RATE,
                input=True,
                input_device_index=source_id,
                frames_per_buffer=CHUNK
            )

            target = p.open(
                format=pyaudio.paInt16,
                channels=CHANNELS,
                rate=RATE,
                output=True,
                output_device_index=target_id,
                frames_per_buffer=CHUNK
            )

            self.status = "Audio Sharing Active"

            while not self.stop_event.is_set():

                # WASAPI loopback delivers no data while nothing is playing,
                # so a blocking read() would hang and Restore/Close would
                # never finish. Only read once a full chunk is available.
                if source.get_read_available() < CHUNK:
                    self.level = 0
                    time.sleep(0.005)
                    continue

                data = source.read(
                    CHUNK,
                    exception_on_overflow=False
                )

                target.write(data)

                samples = array("h", data)

                peak = max(
                    map(abs, samples),
                    default=0
                )

                self.level = min(
                    peak / 32768,
                    1.0
                )

        except Exception as e:

            self.status = f"Error: {e}"

        finally:

            for stream in (source, target):

                if stream is not None:

                    try:
                        stream.stop_stream()
                        stream.close()
                    except Exception:
                        pass

            if p is not None:
                p.terminate()

            self.level = 0

            if not self.status.startswith("Error"):
                self.status = "Audio Stopped"

    # --------------------------------------------------
    # Restore normal audio
    # --------------------------------------------------

    def restore_audio(self):

        if self.restoring:
            return

        self.restoring = True
        self.status = "Restoring Normal Audio"
        self.stop_event.set()

        self.wait_for_restore()

    def wait_for_restore(self):

        if self.worker and self.worker.is_alive():

            self.after(
                100,
                self.wait_for_restore
            )

            return

        self.worker = None
        self.level = 0

        restored = self.restore_devices()

        self.restoring = False

        if self.closing and restored:
            self.destroy()

        elif self.closing:
            # Close was cancelled; close_app() already disabled shortcuts.
            self.closing = False
            self.shortcut_switch.deselect()

    # --------------------------------------------------
    # Update GUI
    # --------------------------------------------------

    def update_ui(self):

        active = (
            self.worker is not None
            and self.worker.is_alive()
        )

        if (
            not active
            and self.profile_changed
            and self.status.startswith("Error")
            and not self.restoring
        ):

            error = self.status

            if self.restore_devices():
                self.status = error

        locked = active or self.restoring or self.profile_changed
        for widget in (self.selector.speaker_menu, self.selector.mic_menu,
                       self.selector.cable_menu, self.selector.refresh_button,
                       self.selector.save_button):
            widget.configure(state="disabled" if locked else "normal")

        self.meter.set(self.level)

        self.level_label.configure(
            text=f"Live Audio Level: {int(self.level * 100)}%"
        )

        if self.status == "Audio Sharing Active":
            color = "#22C55E"

        elif self.status.startswith(("Error", "Restore error")):
            color = "#EF4444"

        elif self.status == "Normal Audio Restored":
            color = "#22C55E"

        else:
            color = "#9CA3AF"

        self.status_label.configure(
            text=self.status,
            text_color=color,
            wraplength=360
        )

        self.start_button.configure(
            state=(
                "disabled"
                if active or self.restoring or self.profile_changed
                else "normal"
            )
        )

        self.restore_button.configure(
            state=(
                "disabled"
                if self.restoring
                else "normal"
            )
        )

        self.after(80, self.update_ui)

    # --------------------------------------------------
    # Application shutdown
    # --------------------------------------------------

    def toggle_shortcuts(self):
        if self.shortcut_switch.get():
            self.shortcuts.enable()
        else:
            self.shortcuts.disable()

    def close_app(self):
        self.shortcuts.disable()

        if not self.profile_changed and not (
            self.worker and self.worker.is_alive()
        ):
            self.destroy()
            return

        self.closing = True
        self.restore_audio()


if __name__ == "__main__":

    app = AudioController()
    app.mainloop()





