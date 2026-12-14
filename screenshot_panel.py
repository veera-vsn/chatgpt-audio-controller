import customtkinter as ctk
from screenshot_engine import capture_screenshot, copy_to_clipboard


class ScreenshotPanel(ctk.CTkFrame):

    def __init__(self, master):
        super().__init__(master)

        self.image = None
        self.preview = None

        ctk.CTkLabel(
            self,
            text="Screenshot Controls",
            font=("Segoe UI", 16, "bold")
        ).pack(pady=8)

        self.capture_button = ctk.CTkButton(
            self,
            text="Capture Screen",
            command=self.capture
        )
        self.capture_button.pack(
            fill="x", padx=15, pady=5
        )

        self.copy_button = ctk.CTkButton(
            self,
            text="Copy Screenshot",
            command=self.copy_image,
            state="disabled"
        )
        self.copy_button.pack(
            fill="x", padx=15, pady=5
        )

        self.status = ctk.CTkLabel(
            self,
            text="Ready",
            text_color="#9CA3AF"
        )
        self.status.pack(pady=8)

    def capture(self):
        try:
            self.image = capture_screenshot()

            self.show_preview()

            self.status.configure(
                text="Screenshot captured",
                text_color="#22C55E"
            )

            self.copy_button.configure(
                state="normal"
            )

        except Exception as e:
            self.status.configure(
                text=str(e),
                text_color="#EF4444"
            )

    def show_preview(self):
        if self.preview is not None:
            if self.preview.winfo_exists():
                self.preview.destroy()

        self.preview = ctk.CTkToplevel(self)
        self.preview.title("Screenshot Preview")
        self.preview.geometry("960x600")

        width, height = self.image.size
        scale = min(900 / width, 500 / height, 1)

        preview_image = ctk.CTkImage(
            light_image=self.image,
            dark_image=self.image,
            size=(
                int(width * scale),
                int(height * scale)
            )
        )

        label = ctk.CTkLabel(
            self.preview,
            text="",
            image=preview_image
        )
        label.image = preview_image
        label.pack(pady=10)

        ctk.CTkButton(
            self.preview,
            text="Copy Screenshot",
            command=self.copy_image
        ).pack(pady=10)

    def copy_image(self):
        if self.image is None:
            return

        try:
            copy_to_clipboard(self.image)

            self.status.configure(
                text="Screenshot copied",
                text_color="#22C55E"
            )

        except Exception as e:
            self.status.configure(
                text=str(e),
                text_color="#EF4444"
            )