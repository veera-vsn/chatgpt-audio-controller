"""System-tray icon for the controller.

The controller window lives off the taskbar and Alt+Tab, so without the global
hotkeys it could be hard to reach. This puts an icon in the notification area
with a small menu (show / hide ChatGPT, restore or minimize the controller,
panic, quit) that works even if the hotkeys are taken by another app.

pystray runs its own loop on a background thread; every menu action is marshalled
back onto the Tk main thread with ``app.after`` so it is safe to touch the UI.
"""
import threading

import pystray
from PIL import Image, ImageDraw


def _make_image():
    """A simple round green-on-dark icon, drawn at runtime (no icon file)."""
    image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.ellipse((6, 6, 58, 58), fill="#111318")
    draw.ellipse((18, 18, 46, 46), fill="#22C55E")
    return image


class TrayIcon:

    def __init__(self, app):
        self.app = app
        self.icon = None
        self._thread = None

    def start(self):
        if self.icon is not None:
            return

        menu = pystray.Menu(
            pystray.MenuItem(
                "Show / Hide ChatGPT",
                self._run(self._toggle_chatgpt), default=True),
            pystray.MenuItem(
                "Show controller", self._run(self.app.bring_to_front)),
            pystray.MenuItem(
                "Minimize controller", self._run(self.app.toggle_minimize)),
            pystray.MenuItem(
                "Panic (hide everything)", self._run(self.app.toggle_panic)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", self._run(self.app.close_app)),
        )

        self.icon = pystray.Icon(
            "chatgpt_controller", _make_image(), "ChatGPT Controller", menu)
        self._thread = threading.Thread(target=self.icon.run, daemon=True)
        self._thread.start()

    def _run(self, func):
        """Wrap a controller method so the tray thread hands it to the Tk
        main thread."""
        def handler(icon=None, item=None):
            try:
                self.app.after(0, func)
            except Exception:
                pass
        return handler

    def _toggle_chatgpt(self):
        self.app.window_manager.toggle_visibility()

    def stop(self):
        if self.icon is not None:
            try:
                self.icon.stop()
            except Exception:
                pass
            self.icon = None
