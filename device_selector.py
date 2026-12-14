import customtkinter as ctk
import json
from pathlib import Path

from audio_devices import (
    get_audio_devices,
    get_default_device,
    find_selected_device
)


CONFIG_DIR = Path.home() / ".chatgpt-controller"
CONFIG_DIR.mkdir(exist_ok=True)

DEVICE_CONFIG = CONFIG_DIR / "device_preferences.json"


class DeviceSelector(ctk.CTkFrame):

    def __init__(self, master):
        super().__init__(master)

        self.speakers = {}
        self.microphones = {}
        self.virtual_microphones = {}

        self.speaker_var = ctk.StringVar()
        self.mic_var = ctk.StringVar()
        self.cable_var = ctk.StringVar()

        self.configure(fg_color="#20232B")

        self.speaker_menu = self.create_dropdown(
            "Playback Device",
            self.speaker_var
        )

        self.mic_menu = self.create_dropdown(
            "Physical Microphone",
            self.mic_var
        )

        self.cable_menu = self.create_dropdown(
            "Virtual Microphone",
            self.cable_var
        )

        self.refresh_button = ctk.CTkButton(
            self,
            text="Refresh Audio Devices",
            fg_color="#374151",
            command=self.refresh_devices
        )

        self.refresh_button.pack(
            fill="x", padx=15, pady=5
        )

        self.save_button = ctk.CTkButton(
            self,
            text="Save Configuration",
            command=self.save_configuration
        )

        self.save_button.pack(
            fill="x", padx=15, pady=(5, 15)
        )

        self.status_label = ctk.CTkLabel(
            self,
            text="",
            text_color="#9CA3AF"
        )

        self.status_label.pack(pady=(0, 10))

        self.refresh_devices()

    def create_dropdown(self, label, variable):

        ctk.CTkLabel(
            self,
            text=label,
            text_color="#9CA3AF"
        ).pack(
            anchor="w",
            padx=15,
            pady=(12, 3)
        )

        menu = ctk.CTkOptionMenu(
            self,
            variable=variable,
            values=["Not detected"],
            dynamic_resizing=False
        )

        menu.pack(fill="x", padx=15)

        return menu

    def refresh_devices(self):

        try:
            (
                self.speakers,
                self.microphones,
                self.virtual_microphones
            ) = get_audio_devices()

            preferences = {}

            if DEVICE_CONFIG.exists():
                preferences = json.loads(
                    DEVICE_CONFIG.read_text(
                        encoding="utf-8"
                    )
                )

            self.speaker_menu.configure(
                values=list(self.speakers) or ["Not detected"]
            )

            self.mic_menu.configure(
                values=list(self.microphones) or ["Not detected"]
            )

            self.cable_menu.configure(
                values=list(self.virtual_microphones)
                or ["Not detected"]
            )

            self.speaker_var.set(
                find_selected_device(
                    self.speakers,
                    preferences.get(
                        "speaker_id",
                        get_default_device(0)
                    )
                ) or "Not detected"
            )

            self.mic_var.set(
                find_selected_device(
                    self.microphones,
                    preferences.get(
                        "mic_id",
                        get_default_device(1, 2)
                    )
                ) or "Not detected"
            )

            self.cable_var.set(
                find_selected_device(
                    self.virtual_microphones,
                    preferences.get("cable_id", "")
                ) or "Not detected"
            )

            self.status_label.configure(
                text="Audio devices refreshed",
                text_color="#22C55E"
            )

        except Exception as e:
            self.status_label.configure(
                text=str(e),
                text_color="#EF4444"
            )

    def get_selected_devices(self):

        speaker = self.speakers.get(
            self.speaker_var.get()
        )

        microphone = self.microphones.get(
            self.mic_var.get()
        )

        cable = self.virtual_microphones.get(
            self.cable_var.get()
        )

        if not all([speaker, microphone, cable]):
            raise RuntimeError(
                "Select all three valid audio devices."
            )

        return {
            "speaker_id": speaker,
            "mic_id": microphone,
            "cable_id": cable
        }

    def save_configuration(self):

        try:

            settings = self.get_selected_devices()

            DEVICE_CONFIG.write_text(
                json.dumps(settings, indent=4),
                encoding="utf-8"
            )

            self.status_label.configure(
                text="Configuration saved",
                text_color="#22C55E"
            )

        except Exception as e:

            self.status_label.configure(
                text=str(e),
                text_color="#EF4444"
            )


if __name__ == "__main__":

    ctk.set_appearance_mode("dark")

    app = ctk.CTk()
    app.title("V1.1 Audio Configuration")
    app.geometry("480x440")

    selector = DeviceSelector(app)
    selector.pack(
        fill="both",
        expand=True,
        padx=20,
        pady=20
    )

    app.mainloop()