
import audioop
import customtkinter as ctk
import pyaudiowpatch as pyaudio
import sys
import threading
import time
import json
import winreg
from pathlib import Path

from pycaw.pycaw import AudioUtilities
from pycaw.constants import ERole
from device_selector import DeviceSelector
from screenshot_panel import ScreenshotPanel
from shortcut_manager import ShortcutManager
from audio_devices import get_audio_devices, get_default_device
from window_manager import (
    WindowManager, GlobalHotkeys, MIN_OPACITY, set_window_chrome, set_topmost,
    MOD_CONTROL, MOD_SHIFT, MOD_NOREPEAT,
    VK_SPACE, VK_C, VK_G, VK_H, VK_M, VK_X, VK_F12
)
import capture_shield
import screenshare_detector
from tray_icon import TrayIcon
from single_instance import SingleInstance, signal_existing_instance


ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

# Frames read per iteration. ~10 ms at 48 kHz: small enough to keep the
# forwarding latency low, large enough that the WASAPI buffers never starve.
CHUNK = 480

# If capture ever runs this far ahead of playback (the two endpoints have
# independent clocks that drift apart over a long call), the stale backlog
# is dropped so latency stays bounded. 200 ms, so normal audio is untouched.
MAX_BACKLOG_S = 0.2

ROLES = [
    ERole.eConsole,
    ERole.eMultimedia,
    ERole.eCommunications
]

CONFIG_DIR = Path.home() / ".chatgpt-controller"
CONFIG_DIR.mkdir(exist_ok=True)

CONFIG_FILE = CONFIG_DIR / "audio_settings.json"

# Opacity and "mic on after send", remembered between runs. Ghost mode is
# not: it always starts off, so ChatGPT is never unexpectedly unclickable.
UI_SETTINGS_FILE = CONFIG_DIR / "ui_settings.json"


# "Start with Windows": a value under the current user's Run key, so the
# controller launches at sign-in. Stored per-user (no admin rights needed).
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "ChatGPTController"


def _run_at_login_command():
    """The command Windows should run at login: the frozen EXE, or (in
    development) pythonw running this script."""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'

    script = Path(__file__).resolve()
    pyw = Path(sys.executable).with_name("pythonw.exe")
    runner = pyw if pyw.exists() else Path(sys.executable)
    return f'"{runner}" "{script}"'


def get_run_at_login():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.QueryValueEx(key, RUN_VALUE)
            return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def set_run_at_login(enabled):
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            if enabled:
                winreg.SetValueEx(
                    key, RUN_VALUE, 0, winreg.REG_SZ, _run_at_login_command())
            else:
                try:
                    winreg.DeleteValue(key, RUN_VALUE)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False


def _valid_geometry(value):
    """A Tk geometry string like '440x600+120+80' (size, optional position)."""
    if not isinstance(value, str):
        return False

    import re
    return bool(re.fullmatch(r"\d+x\d+([+-]-?\d+[+-]-?\d+)?", value))


def load_ui_settings():
    try:
        settings = json.loads(UI_SETTINGS_FILE.read_text(encoding="utf-8"))
        return settings if isinstance(settings, dict) else {}
    except (OSError, ValueError):
        return {}


def save_ui_settings(settings):
    try:
        UI_SETTINGS_FILE.write_text(json.dumps(settings), encoding="utf-8")
    except OSError:
        pass

# Windows "Communications activity" setting (Sound > Communications tab).
# When an app opens a communications microphone (e.g. pressing the mic button
# in ChatGPT), Windows lowers all other sounds by 80% by default, which also
# lowers the loopback audio sent to ChatGPT. 3 = "Do nothing".
DUCKING_KEY = r"Software\Microsoft\Multimedia\Audio"
DUCKING_VALUE = "UserDuckingPreference"
DUCKING_DO_NOTHING = 3

# Global hotkeys (work from any app).
HOTKEY_TOGGLE_CHATGPT = 1   # Ctrl+Shift+Space: show / hide ChatGPT
HOTKEY_EXIT = 2             # Ctrl+Shift+F12: restore everything and exit
HOTKEY_GHOST = 3            # Ctrl+Shift+G: ghost mode on / off
HOTKEY_SHIELD = 4          # Ctrl+Shift+H: hide from screen share on / off
HOTKEY_FRONT = 5           # Ctrl+Shift+C: bring the controller to the front
HOTKEY_PANIC = 6           # Ctrl+Shift+X: panic - shield + hide everything
HOTKEY_MINIMIZE = 7        # Ctrl+Shift+M: minimize / restore the controller
HOTKEY_MODIFIERS = MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT
WINDOW_REFRESH_MS = 2000
SCREENSHARE_CHECK_MS = 2500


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

    def __init__(self, single_instance=None):
        super().__init__()

        # Lets a second launch bring this (possibly tray-hidden) window back
        # to the front instead of being refused; update_ui polls its flag.
        self.single_instance = single_instance

        self.title("ChatGPT Controller")
        self.geometry("440x600")
        self.resizable(True, True)
        self.configure(fg_color="#111318")

        self.stop_event = threading.Event()
        self.worker = None
        self.level = 0
        self.status = "Standby"
        self.restoring = False
        self.closing = False
        self.profile_changed = False
        self.own_shield_error = None
        self.shield_auto = False   # shield was turned on by auto-hide, not by hand
        self.panicked = False      # panic key has hidden everything
        self.minimized = False     # minimize button / Ctrl+Shift+M has hidden it
        self.mix_mic = False       # share the physical mic together with system audio
        self.start_minimized = False  # launch hidden to the tray
        self.mic_name = None       # friendly name of the mic to mix in

        self.window_manager = WindowManager()
        self.hotkeys = GlobalHotkeys({
            HOTKEY_TOGGLE_CHATGPT: (HOTKEY_MODIFIERS, VK_SPACE),
            HOTKEY_EXIT: (HOTKEY_MODIFIERS, VK_F12),
            HOTKEY_GHOST: (HOTKEY_MODIFIERS, VK_G),
            HOTKEY_SHIELD: (HOTKEY_MODIFIERS, VK_H),
            HOTKEY_FRONT: (HOTKEY_MODIFIERS, VK_C),
            HOTKEY_PANIC: (HOTKEY_MODIFIERS, VK_X),
            HOTKEY_MINIMIZE: (HOTKEY_MODIFIERS, VK_M),
        })
        self.hotkey_error = None

        if not self.hotkeys.start():
            self.hotkey_error = "Hotkeys unavailable (in use by another app)"

        self.ui_settings = load_ui_settings()

        self.build_ui()
        self.protocol("WM_DELETE_WINDOW", self.close_app)
        self.load_window_settings()
        self.after(0, self.apply_own_window_chrome)

        # Tray icon: keeps the controller reachable even without the hotkeys.
        self.tray = TrayIcon(self)
        self.tray.start()

        # On by default, like the standalone window manager was.
        self.window_switch.select()
        self.toggle_window_manager()
        self.after(WINDOW_REFRESH_MS, self.refresh_window_manager)

        # Auto-hide on screen share: on by default.
        self.capture_apps = []
        self.auto_hide = True
        self.auto_hide_switch.select()
        self.after(SCREENSHARE_CHECK_MS, self.check_screenshare)

        if CONFIG_FILE.exists():
            self.profile_changed = True
            self.restore_devices()

        self.selector.refresh_devices()
        self.update_ui()

    # --------------------------------------------------
    # GUI
    # --------------------------------------------------

    def build_ui(self):
        # The controller is a tool window (off the taskbar / Alt+Tab), so
        # Windows gives it no minimize button. Provide our own; it is
        # restored with Ctrl+Shift+C.
        header = ctk.CTkFrame(self, fg_color="transparent", height=26)
        header.pack(fill="x", side="top")
        ctk.CTkButton(
            header, text="\u2013", width=30, height=22,
            fg_color="#2A2E37", hover_color="#374151",
            font=("Segoe UI", 15, "bold"),
            command=self.minimize_controller
        ).pack(side="right", padx=6, pady=(4, 0))

        self.content = ctk.CTkScrollableFrame(
            self,
            fg_color="transparent"
        )
        self.content.pack(fill="both", expand=True)


        ctk.CTkLabel(
            self.content,
            text="ChatGPT Controller",
            font=("Segoe UI", 20, "bold")
        ).pack(pady=(10, 4))

        self.status_label = ctk.CTkLabel(
            self.content,
            text="Standby",
            text_color="#9CA3AF",
            font=("Segoe UI", 16, "bold")
        )

        self.status_label.pack(pady=2)

        # Mode indicator: at-a-glance chips for the protective modes.
        self.indicator_frame = ctk.CTkFrame(self.content, fg_color="transparent")
        self.indicator_frame.pack(pady=(0, 4))
        self.chip_pinned = self._make_chip("Pinned")
        self.chip_ghost = self._make_chip("Click-through")
        self.chip_shield = self._make_chip("Shield")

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
            text="Level 0%",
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

        # Share the physical mic together with the system audio, so ChatGPT
        # hears both your voice and what is playing at the same time.
        self.mix_switch = ctk.CTkSwitch(
            frame,
            text="Share my mic too (voice + system audio)",
            command=self.toggle_mix
        )
        self.mix_switch.pack(pady=(0, 10))

        self.screenshot_panel = ScreenshotPanel(
            self.content, self.window_manager.find_chatgpt,
            apply_ghost=self.apply_ghost,
            is_ghost=lambda: self.window_manager.ghost,
        )
        self.screenshot_panel.pack(fill="x", padx=25, pady=6)

        self.shortcuts = ShortcutManager(
            self, self.screenshot_panel
        )

        # Lives inside the screenshot panel so it stays visible without
        # scrolling on scaled (125%+) displays.
        self.shortcut_switch = ctk.CTkSwitch(
            self.screenshot_panel,
            text="Numpad shortcuts",
            command=self.toggle_shortcuts
        )
        self.shortcut_switch.pack(
            pady=(4, 0),
            before=self.screenshot_panel.status
        )

        # No-numpad mode: use Ctrl+Alt+<number> instead of the numpad keys.
        self.no_numpad_switch = ctk.CTkSwitch(
            self.screenshot_panel,
            text="No-numpad mode (Ctrl+Alt)",
            command=self.toggle_no_numpad
        )
        self.no_numpad_switch.pack(
            pady=(4, 0),
            before=self.screenshot_panel.status
        )

        self.mic_switch = ctk.CTkSwitch(
            self.screenshot_panel,
            text="Mic on after send",
            command=self.toggle_mic_after_send
        )
        self.mic_switch.pack(
            pady=(4, 0),
            before=self.screenshot_panel.status
        )

        # Scroll ChatGPT: the switch lets the Up / Down arrow keys scroll the
        # pinned ChatGPT conversation from any app; the buttons scroll on click.
        scroll_row = ctk.CTkFrame(
            self.screenshot_panel, fg_color="transparent")
        scroll_row.pack(
            fill="x", pady=(4, 0), before=self.screenshot_panel.status)

        self.scroll_switch = ctk.CTkSwitch(
            scroll_row,
            text="Scroll ChatGPT (\u2191 \u2193)",
            command=self.toggle_scroll
        )
        self.scroll_switch.pack(side="left")

        ctk.CTkButton(
            scroll_row, text="\u25B2", width=34, fg_color="#374151",
            hover_color="#4B5563",
            command=lambda: self.screenshot_panel.scroll_chatgpt(1)
        ).pack(side="right", padx=(6, 0))
        ctk.CTkButton(
            scroll_row, text="\u25BC", width=34, fg_color="#374151",
            hover_color="#4B5563",
            command=lambda: self.screenshot_panel.scroll_chatgpt(-1)
        ).pack(side="right")

        # How far each scroll press / click moves (wheel notches).
        speed_row = ctk.CTkFrame(
            self.screenshot_panel, fg_color="transparent")
        speed_row.pack(
            fill="x", pady=(2, 0), before=self.screenshot_panel.status)
        ctk.CTkLabel(
            speed_row, text="Scroll speed", text_color="#9CA3AF"
        ).pack(side="left")
        self.scroll_speed_label = ctk.CTkLabel(
            speed_row, text="3", width=20, text_color="#9CA3AF")
        self.scroll_speed_label.pack(side="right")
        self.scroll_speed_slider = ctk.CTkSlider(
            speed_row, from_=1, to=8, number_of_steps=7,
            command=self.change_scroll_speed)
        self.scroll_speed_slider.pack(
            side="right", fill="x", expand=True, padx=8)
        self.scroll_speed_slider.set(3)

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

        # Window manager: one compact row below the main buttons.
        window_frame = ctk.CTkFrame(
            self.content,
            fg_color="#20232B",
            corner_radius=14
        )
        window_frame.pack(fill="x", padx=25, pady=(8, 0))
        window_frame.grid_columnconfigure(1, weight=1)

        self.window_switch = ctk.CTkSwitch(
            window_frame,
            text="Pin ChatGPT on top",
            command=self.toggle_window_manager
        )
        self.window_switch.grid(row=0, column=0, padx=(15, 8), pady=(10, 2), sticky="w")

        self.window_toggle_button = ctk.CTkButton(
            window_frame,
            text="Show / Hide",
            width=100,
            fg_color="#374151",
            command=self.window_manager.toggle_visibility
        )
        self.window_toggle_button.grid(row=0, column=2, padx=(8, 15), pady=(10, 2))

        self.window_status = ctk.CTkLabel(
            window_frame,
            text="",
            text_color="#9CA3AF",
            font=("Segoe UI", 11)
        )
        # Ghost mode + opacity on one row.
        self.ghost_switch = ctk.CTkSwitch(
            window_frame,
            text="Ghost mode",
            command=self.toggle_ghost
        )
        self.ghost_switch.grid(row=1, column=0, padx=(15, 8), pady=(6, 2), sticky="w")

        self.opacity_slider = ctk.CTkSlider(
            window_frame,
            from_=MIN_OPACITY,
            to=100,
            number_of_steps=(100 - MIN_OPACITY) // 5,
            command=self.change_opacity
        )
        self.opacity_slider.grid(row=1, column=1, padx=4, pady=(6, 2), sticky="ew")

        self.opacity_label = ctk.CTkLabel(
            window_frame,
            text="100%",
            width=100,
            text_color="#9CA3AF"
        )
        self.opacity_label.grid(row=1, column=2, padx=(8, 15), pady=(6, 2))

        # Hide from screen share / recording / screenshots.
        self.shield_switch = ctk.CTkSwitch(
            window_frame,
            text="Hide from screen share",
            command=self.toggle_shield
        )
        self.shield_switch.grid(
            row=2, column=0, padx=(15, 8), pady=(6, 2), sticky="w")

        # Auto-enable the shield when a screen-sharing app is detected.
        self.auto_hide_switch = ctk.CTkSwitch(
            window_frame,
            text="Auto-hide",
            command=self.toggle_auto_hide
        )
        self.auto_hide_switch.grid(
            row=2, column=1, columnspan=2, padx=(8, 15), pady=(6, 2), sticky="e")

        self.window_status.configure(wraplength=400, justify="left")
        self.window_status.grid(row=3, column=0, columnspan=3, padx=15, pady=(0, 8), sticky="w")

        # Startup options: launch at login, and start hidden to the tray.
        startup_frame = ctk.CTkFrame(
            self.content, fg_color="#20232B", corner_radius=14)
        startup_frame.pack(fill="x", padx=25, pady=(8, 0))

        self.run_at_login_switch = ctk.CTkSwitch(
            startup_frame,
            text="Start with Windows",
            command=self.toggle_run_at_login
        )
        self.run_at_login_switch.grid(
            row=0, column=0, padx=(15, 8), pady=10, sticky="w")

        self.start_min_switch = ctk.CTkSwitch(
            startup_frame,
            text="Start minimized (to tray)",
            command=self.toggle_start_minimized
        )
        self.start_min_switch.grid(
            row=0, column=1, padx=(8, 15), pady=10, sticky="e")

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
        # Friendly name of the chosen mic (minus the " [id]" suffix the menu
        # adds), so the worker can match it to a WASAPI input device when
        # mixing the mic into the shared audio. Done here, on the UI thread,
        # to keep pycaw/COM off the worker thread.
        mic_label = next((name for name, endpoint in microphones.items()
                          if endpoint == selected["mic_id"]), None)
        self.mic_name = mic_label.rsplit(" [", 1)[0] if mic_label else None
        self.selected = selected
        self.backup_devices()
        self.profile_changed = True

        AudioUtilities.SetDefaultDevice(
            self.selected["speaker_id"],
            roles=ROLES
        )

        # Make the virtual cable the default capture device for EVERY role -
        # Console, Multimedia AND Communications. ChatGPT's voice mode opens
        # the microphone as a communications device, so leaving the physical
        # mic as the communications default let ChatGPT hear the real mic
        # directly, bypassing the cable (voice went through even with "Share
        # my mic too" off). Routing the cable to all roles means ChatGPT
        # always reads the forwarded audio; the physical mic reaches it only
        # when "Share my mic too" mixes it into the cable. The original
        # defaults are restored from the backup when sharing stops.
        AudioUtilities.SetDefaultDevice(
            self.selected["cable_id"],
            roles=ROLES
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
                    and device["maxOutputChannels"] >= 1
                    and not device.get("isLoopbackDevice")):
                targets.append(device)
        if len(targets) != 1:
            raise RuntimeError("Expected exactly one standard VB-CABLE Input.")
        if source["maxInputChannels"] < 1:
            raise RuntimeError("Selected playback device cannot be captured.")

        # Return the full device info of both ends so the worker can open each
        # at its own native WASAPI mix format. Shared-mode WASAPI does not
        # resample, so opening at a fixed rate would fail on any device whose
        # mix format is not 48 kHz stereo (e.g. 44.1 kHz headsets); the worker
        # resamples between the two formats instead.
        return source, targets[0]

    def find_mic(self, p):
        """The WASAPI input device for the mic chosen in the UI, so it can be
        mixed into the shared audio. Matched on the friendly name captured in
        configure_sharing, with the WASAPI default input device as a fallback.
        Raises if nothing usable is found."""
        wasapi = p.get_host_api_info_by_type(pyaudio.paWASAPI)
        want = (self.mic_name or "").lower()

        def is_cable(name):
            # The cable is now the default capture device, so it must never be
            # chosen as the mic to mix - that would feed the cable into itself.
            low = name.lower()
            return "vb-audio" in low or "cable" in low

        match = None
        for i in range(p.get_device_count()):
            device = p.get_device_info_by_index(i)
            if device["hostApi"] != wasapi["index"]:
                continue
            if device["maxInputChannels"] < 1 or device.get("isLoopbackDevice"):
                continue
            if is_cable(device["name"]):
                continue
            if want and want in device["name"].lower():
                match = device
                break

        if match is None:
            index = wasapi.get("defaultInputDevice", -1)
            if index is None or index < 0:
                raise RuntimeError("No microphone available to mix")

            device = p.get_device_info_by_index(index)
            if is_cable(device["name"]):
                # Default input is the cable (we set it): no physical mic to
                # fall back to, so mixing is unavailable rather than a loop.
                raise RuntimeError("No physical microphone found to mix")
            match = device

        return match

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
        mic = None

        try:

            p = pyaudio.PyAudio()

            source_info, target_info = self.find_devices(p)

            # Open each endpoint at its own native WASAPI mix format.
            in_rate = int(round(source_info["defaultSampleRate"]))
            in_channels = int(source_info["maxInputChannels"])
            out_rate = int(round(target_info["defaultSampleRate"]))
            out_channels = int(target_info["maxOutputChannels"])

            # audioop can only convert between mono and stereo. For any other
            # channel count, keep it unchanged end to end and let the cable
            # take it as-is rather than mangling the mix.
            if in_channels not in (1, 2) or out_channels not in (1, 2):
                out_channels = in_channels

            resample = in_rate != out_rate or in_channels != out_channels
            sys_state = None

            source = p.open(
                format=pyaudio.paInt16,
                channels=in_channels,
                rate=in_rate,
                input=True,
                input_device_index=source_info["index"],
                frames_per_buffer=CHUNK
            )

            target = p.open(
                format=pyaudio.paInt16,
                channels=out_channels,
                rate=out_rate,
                output=True,
                output_device_index=target_info["index"],
                frames_per_buffer=CHUNK
            )

            # Backlog (in source frames) past which stale audio is dropped so
            # latency cannot grow without bound over a long call.
            max_backlog = max(CHUNK * 2, int(in_rate * MAX_BACKLOG_S))

            # Mic to mix in on demand. Resolved once; the stream is opened and
            # closed as the "Share my mic too" switch is toggled. Only mono /
            # stereo mics into a mono / stereo cable can be mixed (audioop
            # limit); anything else falls back to system-audio only.
            mic_info = None
            if out_channels in (1, 2):
                try:
                    candidate = self.find_mic(p)
                    if int(candidate["maxInputChannels"]) in (1, 2):
                        mic_info = candidate
                except Exception:
                    mic_info = None

            mic_rate = int(round(mic_info["defaultSampleRate"])) if mic_info else 0
            mic_channels = int(mic_info["maxInputChannels"]) if mic_info else 0
            mic_state = None
            mic_failed = False

            def to_out(data, channels, rate, state):
                """Resample / re-channel a fragment to the cable's format."""
                if rate != out_rate:
                    data, state = audioop.ratecv(
                        data, 2, channels, rate, out_rate, state)
                if channels == 2 and out_channels == 1:
                    data = audioop.tomono(data, 2, 0.5, 0.5)
                elif channels == 1 and out_channels == 2:
                    data = audioop.tostereo(data, 2, 1, 1)
                return data, state

            def fit(data, length):
                """Pad / trim a fragment so two streams can be added together."""
                if len(data) > length:
                    return data[:length]
                if len(data) < length:
                    return data + b"\x00" * (length - len(data))
                return data

            self.status = "Audio Sharing Active"

            while not self.stop_event.is_set():

                want_mic = self.mix_mic and mic_info is not None and not mic_failed

                # Open / close the mic stream to match the switch.
                if want_mic and mic is None:
                    try:
                        mic = p.open(
                            format=pyaudio.paInt16,
                            channels=mic_channels,
                            rate=mic_rate,
                            input=True,
                            input_device_index=mic_info["index"],
                            frames_per_buffer=CHUNK
                        )
                        mic_state = None
                    except Exception:
                        mic_failed = True
                        mic = None
                        self.status = (
                            "Mic mixing unavailable; sharing system audio")
                elif not want_mic and mic is not None:
                    try:
                        mic.stop_stream()
                        mic.close()
                    except Exception:
                        pass
                    mic = None

                if mic is not None:
                    # The mic always produces data, so it drives the cadence.
                    # System audio is read opportunistically and mixed in; when
                    # nothing is playing, the voice goes through on its own.
                    mic_backlog = max(CHUNK * 2, int(mic_rate * MAX_BACKLOG_S))

                    try:
                        mic_avail = mic.get_read_available()

                        if mic_avail < CHUNK:
                            time.sleep(0.003)
                            continue

                        if mic_avail > mic_backlog:
                            mic.read(
                                mic_avail - CHUNK, exception_on_overflow=False)

                        mic_data = mic.read(CHUNK, exception_on_overflow=False)
                    except Exception:
                        # A mic glitch (unplugged, format change) must not take
                        # down system-audio sharing: drop the mic and keep
                        # forwarding system audio only. Mixing stays off until
                        # sharing is restarted.
                        mic_failed = True
                        try:
                            mic.stop_stream()
                            mic.close()
                        except Exception:
                            pass
                        mic = None
                        self.status = "Mic lost; sharing system audio only"
                        continue

                    mic_out, mic_state = to_out(
                        mic_data, mic_channels, mic_rate, mic_state)

                    sys_avail = source.get_read_available()
                    if sys_avail >= CHUNK:
                        if sys_avail > max_backlog:
                            source.read(
                                sys_avail - CHUNK, exception_on_overflow=False)
                        sys_data = source.read(
                            CHUNK, exception_on_overflow=False)
                        sys_out, sys_state = to_out(
                            sys_data, in_channels, in_rate, sys_state)
                        mixed = audioop.add(
                            fit(sys_out, len(mic_out)), mic_out, 2)
                    else:
                        mixed = mic_out

                    self.level = min(audioop.max(mixed, 2) / 32768, 1.0)
                    target.write(mixed)
                    continue

                # System audio only (the original path).

                # WASAPI loopback delivers no data while nothing is playing,
                # so a blocking read() would hang and Restore/Close would
                # never finish. Only read once a full chunk is available.
                available = source.get_read_available()

                if available < CHUNK:
                    self.level = 0
                    time.sleep(0.005)
                    continue

                # Clock drift between the two endpoints can leave capture
                # running ahead of playback; discard the stale excess so the
                # forwarded audio stays close to real time.
                if available > max_backlog:
                    source.read(
                        available - CHUNK, exception_on_overflow=False)

                data = source.read(
                    CHUNK,
                    exception_on_overflow=False
                )

                # Level meter from the raw capture (audioop.max is C-fast).
                self.level = min(audioop.max(data, 2) / 32768, 1.0)

                if resample:
                    data, sys_state = to_out(
                        data, in_channels, in_rate, sys_state)

                target.write(data)

        except Exception as e:

            self.status = f"Error: {e}"

        finally:

            for stream in (source, target, mic):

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
            # Close was cancelled; close_app() already stopped the shortcut
            # hook (numpad + scroll), so clear both switches to match.
            self.closing = False
            self.shortcut_switch.deselect()
            self.scroll_switch.deselect()

    # --------------------------------------------------
    # Update GUI
    # --------------------------------------------------

    def update_ui(self):

        # Safety net: if the controller is meant to be minimized but something
        # mapped it back on screen, hide it again. Keeps "minimized" sticky
        # while shortcuts switch focus around.
        if self.minimized and not self.panicked and self.winfo_viewable():
            self.withdraw()

        # A second launch asked us to come back on screen (the controller
        # hides to the tray, so re-launching is how users "reopen" it).
        if self.single_instance and self.single_instance.show_requested.is_set():
            self.single_instance.show_requested.clear()
            self.bring_to_front()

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
            text=f"Level {int(self.level * 100)}%"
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

        self.handle_hotkeys()
        self.update_window_status()
        self.update_mode_indicator()

        self.after(80, self.update_ui)

    # --------------------------------------------------
    # Application shutdown
    # --------------------------------------------------

    def toggle_shortcuts(self):
        if self.shortcut_switch.get():
            self.shortcuts.enable()
        else:
            self.shortcuts.disable()

    def toggle_scroll(self, save=True):
        # Arrow-key scrolling of ChatGPT. Independent of the numpad shortcuts:
        # set_scroll keeps the keyboard hook up on its own while this is on.
        self.shortcuts.set_scroll(bool(self.scroll_switch.get()))

        if save:
            self.save_window_settings()

    def change_scroll_speed(self, value, save=True):
        clicks = max(1, int(round(float(value))))
        self.screenshot_panel.scroll_clicks = clicks
        self.scroll_speed_label.configure(text=str(clicks))

        if save:
            self.save_window_settings()

    def toggle_mix(self, save=True):
        # Live: the audio worker opens / closes the mic stream as this changes,
        # so it takes effect mid-session without restarting sharing.
        self.mix_mic = bool(self.mix_switch.get())

        if save:
            self.save_window_settings()

    def toggle_run_at_login(self):
        wanted = bool(self.run_at_login_switch.get())

        if not set_run_at_login(wanted):
            # Couldn't write the registry value: put the switch back.
            if wanted:
                self.run_at_login_switch.deselect()
            else:
                self.run_at_login_switch.select()

    def toggle_start_minimized(self, save=True):
        self.start_minimized = bool(self.start_min_switch.get())

        if save:
            self.save_window_settings()

    def toggle_no_numpad(self, save=True):
        self.shortcuts.set_no_numpad(bool(self.no_numpad_switch.get()))

        if save:
            self.save_window_settings()

    # --------------------------------------------------
    # ChatGPT window manager
    # --------------------------------------------------

    def toggle_window_manager(self):
        if self.window_switch.get():
            self.window_manager.start()
        else:
            # Unpinning puts ChatGPT fully back to normal, ghost mode included.
            self.window_manager.set_ghost(False)
            self.ghost_switch.deselect()
            self.update_opacity_label()
            self.window_manager.stop()

    def load_window_settings(self):
        geometry = self.ui_settings.get("geometry")
        if _valid_geometry(geometry):
            self.geometry(geometry)

        opacity = self.ui_settings.get("opacity", 100)

        if not isinstance(opacity, (int, float)):
            opacity = 100

        self.opacity_slider.set(opacity)
        self.change_opacity(opacity, save=False)

        if self.ui_settings.get("mic_after_send", True):
            self.mic_switch.select()
        else:
            self.mic_switch.deselect()

        self.toggle_mic_after_send(save=False)

        if self.ui_settings.get("no_numpad", False):
            self.no_numpad_switch.select()
        else:
            self.no_numpad_switch.deselect()

        self.toggle_no_numpad(save=False)

        if self.ui_settings.get("scroll", False):
            self.scroll_switch.select()
        else:
            self.scroll_switch.deselect()

        self.toggle_scroll(save=False)

        clicks = self.ui_settings.get("scroll_clicks", 3)
        if not isinstance(clicks, (int, float)):
            clicks = 3
        self.scroll_speed_slider.set(clicks)
        self.change_scroll_speed(clicks, save=False)

        if self.ui_settings.get("mix_mic", False):
            self.mix_switch.select()
        else:
            self.mix_switch.deselect()

        self.toggle_mix(save=False)

        if self.ui_settings.get("start_minimized", False):
            self.start_min_switch.select()
        else:
            self.start_min_switch.deselect()

        self.toggle_start_minimized(save=False)

        # "Start with Windows" reflects the actual Run-key state, not a
        # saved flag (the user may have changed it outside the app).
        if get_run_at_login():
            self.run_at_login_switch.select()
        else:
            self.run_at_login_switch.deselect()

    def save_window_settings(self):
        self.ui_settings["opacity"] = self.window_manager.opacity
        self.ui_settings["mic_after_send"] = bool(self.mic_switch.get())
        self.ui_settings["no_numpad"] = bool(self.no_numpad_switch.get())
        self.ui_settings["scroll"] = bool(self.scroll_switch.get())
        self.ui_settings["scroll_clicks"] = self.screenshot_panel.scroll_clicks
        self.ui_settings["mix_mic"] = bool(self.mix_switch.get())
        self.ui_settings["start_minimized"] = bool(self.start_min_switch.get())
        save_ui_settings(self.ui_settings)

    def change_opacity(self, value, save=True):
        self.window_manager.set_opacity(value)
        self.update_opacity_label()

        if save:
            self.save_window_settings()

    def update_opacity_label(self):
        shown = self.window_manager.effective_opacity()
        self.opacity_label.configure(
            text=f"Opacity {shown}%",
            text_color="#22C55E" if self.window_manager.ghost else "#9CA3AF"
        )

    def toggle_ghost(self):
        self.window_manager.set_ghost(bool(self.ghost_switch.get()))
        self.update_opacity_label()

    def apply_ghost(self, enabled):
        """Set ghost / click-through from anywhere (switch, Ctrl+Shift+G or
        the Numpad 3 toggle) and keep the switch in sync."""
        enabled = bool(enabled)

        if enabled:
            self.ghost_switch.select()
        else:
            self.ghost_switch.deselect()

        self.window_manager.set_ghost(enabled)
        self.update_opacity_label()

    def apply_own_window_chrome(self):
        """Keep this controller window off the taskbar and Alt+Tab, and drop
        the Windows 11 snap bar. It is pinned on top so it stays reachable
        without a taskbar button."""
        try:
            hwnd = capture_shield.top_level(self.winfo_id())
            self.withdraw()
            set_window_chrome(hwnd)
            set_topmost(hwnd, True)
            if self.start_minimized:
                # Stay hidden to the tray; restore via the tray or Ctrl+Shift+C.
                self.minimized = True
            else:
                self.deiconify()
        except OSError:
            pass

    def _apply_shield(self, hidden):
        """Hide / unhide this controller window AND the ChatGPT window from
        screen sharing, recording and screenshots. Both stay visible on the
        physical monitor."""
        hidden = bool(hidden)
        self.own_shield_error = None

        # This controller's own window (same process: a direct call).
        try:
            capture_shield.set_hidden(
                capture_shield.top_level(self.winfo_id()), hidden)
        except OSError as e:
            self.own_shield_error = str(e)

        # The ChatGPT window (another process: handled in the window manager).
        self.window_manager.set_shield(hidden)

    def set_shield_state(self, hidden):
        """Turn shielding on / off from code (auto-hide, panic) and keep the
        switch in sync."""
        hidden = bool(hidden)

        if hidden:
            self.shield_switch.select()
        else:
            self.shield_switch.deselect()

        self._apply_shield(hidden)

    def toggle_shield(self):
        # Manual switch / Ctrl+Shift+H: the user is in control now, so this is
        # no longer an auto-enabled shield.
        self.shield_auto = False
        self._apply_shield(bool(self.shield_switch.get()))

    def toggle_auto_hide(self):
        self.auto_hide = bool(self.auto_hide_switch.get())

        # If auto-hide is switched off while it was holding the shield up,
        # drop that auto-raised shield now instead of leaving it stuck on
        # until the capture app happens to close.
        if not self.auto_hide and self.shield_auto:
            self.shield_auto = False
            self.set_shield_state(False)

    def check_screenshare(self):
        """Poll for screen-sharing apps and, if auto-hide is on, raise the
        shield while any is running. The scan is ~2 ms, so it runs on the UI
        thread (Tk is not thread-safe)."""
        if self.closing:
            return

        try:
            apps = screenshare_detector.detected_apps() if self.auto_hide else []
        except Exception:
            apps = []

        self._apply_screenshare(apps)
        self.after(SCREENSHARE_CHECK_MS, self.check_screenshare)

    def _apply_screenshare(self, apps):
        self.capture_apps = apps

        if not self.auto_hide:
            return

        if apps and not self.shield_switch.get():
            # A capture app appeared: shield up automatically.
            self.shield_auto = True
            self.set_shield_state(True)
        elif not apps and self.shield_switch.get() and self.shield_auto:
            # The app(s) closed and we were the ones who enabled it: drop it.
            self.shield_auto = False
            self.set_shield_state(False)

    def _show_window(self):
        """Bring the controller back on screen and force an immediate redraw.
        deiconify() alone can leave a withdrawn CustomTkinter window painted
        white until the next resize, so we pump the geometry/redraw queue."""
        self.minimized = False
        try:
            self.deiconify()
            self.update_idletasks()   # realise the map before we lift / draw
            self.lift()
            set_topmost(capture_shield.top_level(self.winfo_id()), True)
            self.focus_force()
            self.update_idletasks()   # paint now, so it is never a blank frame
        except Exception:
            pass

    def minimize_controller(self):
        """The window's minimize button: toggle, so the same control (and the
        same Ctrl+Shift+M shortcut) both hides and restores."""
        self.toggle_minimize()

    def toggle_minimize(self):
        """Ctrl+Shift+M (and the minimize button): hide the controller if it
        is showing, restore it if it is hidden.

        It lives off the taskbar, so it hides by withdrawing fully rather
        than iconifying - a minimized topmost tool window pops back as soon
        as focus changes (e.g. when a shortcut switches to ChatGPT), whereas
        a withdrawn window stays hidden while every shortcut keeps working."""
        if self.minimized:
            self._show_window()
        else:
            self.minimized = True
            self.withdraw()

    def bring_to_front(self):
        """Ctrl+Shift+C: make sure the controller is visible and on top."""
        self.panicked = False
        self._show_window()

    def toggle_panic(self):
        """Ctrl+Shift+X: instantly shield everything and hide it from view;
        press again to bring it all back."""
        if not self.panicked:
            self.set_shield_state(True)          # exclude from capture first
            self.window_manager.set_visible(False)  # hide ChatGPT
            self.withdraw()                      # hide the controller
            self.panicked = True
        else:
            self.window_manager.set_visible(True)
            self.panicked = False
            self._show_window()                  # also clears self.minimized

    def toggle_mic_after_send(self, save=True):
        self.screenshot_panel.mic_after_send = bool(self.mic_switch.get())

        if save:
            self.save_window_settings()

    def refresh_window_manager(self):
        self.window_manager.refresh()
        self.after(WINDOW_REFRESH_MS, self.refresh_window_manager)

    def handle_hotkeys(self):
        for hotkey_id in self.hotkeys.poll():
            if hotkey_id == HOTKEY_TOGGLE_CHATGPT:
                self.window_manager.toggle_visibility()
            elif hotkey_id == HOTKEY_EXIT:
                self.close_app()
            elif hotkey_id == HOTKEY_GHOST and self.window_manager.active:
                self.ghost_switch.toggle()  # runs toggle_ghost
            elif hotkey_id == HOTKEY_SHIELD:
                self.shield_switch.toggle()  # runs toggle_shield
            elif hotkey_id == HOTKEY_FRONT:
                self.bring_to_front()
            elif hotkey_id == HOTKEY_PANIC:
                self.toggle_panic()
            elif hotkey_id == HOTKEY_MINIMIZE:
                self.toggle_minimize()

    def _make_chip(self, text):
        chip = ctk.CTkLabel(
            self.indicator_frame, text=text, font=("Segoe UI", 11, "bold"),
            fg_color="#2A2E37", corner_radius=10, text_color="#6B7280",
            width=92, height=22)
        chip.pack(side="left", padx=4)
        return chip

    def _set_chip(self, chip, on, color="#22C55E"):
        if on:
            chip.configure(fg_color=color, text_color="#0B0D10")
        else:
            chip.configure(fg_color="#2A2E37", text_color="#6B7280")

    def update_mode_indicator(self):
        self._set_chip(self.chip_pinned, self.window_manager.active)
        self._set_chip(self.chip_ghost, self.window_manager.ghost)
        self._set_chip(self.chip_shield, bool(self.shield_switch.get()))

    def update_window_status(self):
        status = self.hotkey_error or self.window_manager.status
        hint = "" if self.hotkey_error else (
            "  |  Ctrl+Shift + Space ChatGPT · M minimize · C restore · "
            "H hide · X panic")

        if self.window_manager.ghost and status == "ChatGPT pinned on top":
            status = "Ghost: clicks pass through (Numpad 3 to type)"

        # A shield error (e.g. 32-bit ChatGPT, old Windows) takes priority.
        shield_error = self.own_shield_error or self.window_manager.shield_error
        if shield_error and self.shield_switch.get():
            status = f"Hide from share failed: {shield_error}"
            hint = ""
        elif self.shield_switch.get() and status == "ChatGPT pinned on top":
            status = "Hidden from screen share (visible on this monitor)"

        # Note which screen-sharing app triggered (or could trigger) auto-hide.
        if not shield_error and self.capture_apps:
            apps = ", ".join(self.capture_apps)
            if self.shield_auto:
                status = f"{apps} detected - shield auto-on"
            else:
                hint = f"  |  {apps} running"

        if (status.startswith(("Error", "Restore error", "Hotkeys"))
                or status.endswith("failed")
                or "failed:" in status):
            color = "#EF4444"
        elif (status in ("ChatGPT pinned on top", "ChatGPT hidden")
                or status.startswith(("Ghost", "Hidden from"))
                or "shield auto-on" in status):
            color = "#22C55E"
        else:
            color = "#9CA3AF"

        self.window_status.configure(text=status + hint, text_color=color)
        # Show / Hide needs a live window; opacity and ghost can be set
        # anytime and are applied the moment ChatGPT gets pinned.
        self.window_toggle_button.configure(
            state="normal" if self.window_manager.active else "disabled")
        self.ghost_switch.configure(state="normal")
        self.opacity_slider.configure(state="normal")

    def destroy(self):
        # Remember where the window is for next time (only when it is really
        # placed on screen, so a withdrawn window does not save a stale spot).
        try:
            if self.state() == "normal":
                self.ui_settings["geometry"] = self.geometry()
                save_ui_settings(self.ui_settings)
        except Exception:
            pass

        # Put ChatGPT's window back and release the global hotkeys
        # whenever the app really closes.
        self.tray.stop()
        if self.single_instance:
            self.single_instance.close()
        self.window_manager.stop()
        self.hotkeys.stop()
        super().destroy()

    def close_app(self):
        if self.closing:
            return

        self.shortcuts.stop_all()

        if not self.profile_changed and not (
            self.worker and self.worker.is_alive()
        ):
            self.destroy()
            return

        self.closing = True
        self.restore_audio()


if __name__ == "__main__":

    instance = SingleInstance()

    if instance.already_running:
        # A copy is already running (two would fight over the hotkeys, audio
        # and ChatGPT window). Ask it to come back on screen instead of just
        # refusing; only fall back to a message if it isn't listening.
        if not signal_existing_instance():
            import tkinter.messagebox
            tkinter.messagebox.showinfo(
                "ChatGPT Controller",
                "ChatGPT Controller is already running."
            )
        raise SystemExit(0)

    app = AudioController(single_instance=instance)
    instance.start()

    try:
        app.mainloop()
    finally:
        # Safety net if the app dies without destroy(); the window state
        # file also lets the next run restore ChatGPT.
        app.tray.stop()
        instance.close()
        app.window_manager.stop()
        app.hotkeys.stop()
