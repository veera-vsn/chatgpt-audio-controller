import sys
import customtkinter as ctk
from pynput.keyboard import Controller, Key
from screenshot_engine import capture_screenshot, copy_to_clipboard


class ScreenshotPanel(ctk.CTkFrame):

    def __init__(self, master):
        super().__init__(master)
        self.kb = Controller()  # Keyboard controller for simulating keys

        ctk.CTkLabel(
            self,
            text="Screenshot Controls",
            font=("Segoe UI", 16, "bold")
        ).pack(pady=(6, 2))

        self.capture_button = ctk.CTkButton(
            self,
            text="Capture + Copy",
            command=self.capture_and_copy
        )
        self.capture_button.pack(
            fill="x", padx=15, pady=5
        )

        self.status = ctk.CTkLabel(
            self,
            text="Ready",
            text_color="#9CA3AF"
        )
        self.status.pack(pady=(4, 6))

    def capture_and_copy(self):
        try:
            image = capture_screenshot()
            copy_to_clipboard(image)

            self.status.configure(
                text="Screenshot copied",
                text_color="#22C55E"
            )

        except Exception as e:
            self.status.configure(
                text=str(e),
                text_color="#EF4444"
            )

    def capture(self):
        self.capture_and_copy()

    def paste_clipboard(self):
        try:
            modifier = Key.cmd if sys.platform == "darwin" else Key.ctrl
            with self.kb.pressed(modifier):
                self.kb.press('v')
                self.kb.release('v')

            self.status.configure(
                text="Screenshot pasted",
                text_color="#3B82F6"
            )
        except Exception as e:
            self.status.configure(
                text=str(e),
                text_color="#EF4444"
            )

    def press_enter(self):
        try:
            self.kb.press(Key.enter)
            self.kb.release(Key.enter)

            self.status.configure(
                text="Enter sent",
                text_color="#3B82F6"
            )
        except Exception as e:
            self.status.configure(
                text=str(e),
                text_color="#EF4444"
            )