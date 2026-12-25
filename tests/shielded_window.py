"""Demo: a window whose content cannot be screenshotted.

A web page cannot block Snipping Tool / PrintScreen (the capture is frozen
before any JavaScript can react, and external tools ignore JS entirely).
A *native* window can, on Windows 10 2004+, via
SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE) - the exact mechanism the
ChatGPT Controller's "Hide from screen share" shield uses. Snipping Tool,
PrintScreen, Zoom/Teams shares and mss all capture a black box where this
window is, while it stays fully visible on your physical monitor.

    python tests/shielded_window.py           # open it; try Snipping Tool
    python tests/shielded_window.py --prove    # auto-capture with mss and
                                               # save a proof PNG, then exit
"""
import argparse
import sys
import time
from pathlib import Path

import customtkinter as ctk

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import capture_shield


def build_window():
    ctk.set_appearance_mode("dark")
    win = ctk.CTk()
    win.title("Shielded Content")
    win.geometry("760x460")
    win.configure(fg_color="#0b1020")
    win.attributes("-topmost", True)

    ctk.CTkLabel(win, text="\U0001F512  SHIELDED CONTENT",
                 font=("Segoe UI", 34, "bold")).pack(pady=(60, 10))
    ctk.CTkLabel(win, text="TOKEN-7F3A-9CD2",
                 font=("Consolas", 30, "bold"),
                 text_color="#22d3ee").pack(pady=10)
    ctk.CTkLabel(win,
                 text="Visible to you on this monitor.\n"
                      "Any screenshot (Snipping Tool, PrintScreen, mss,\n"
                      "Zoom / Teams share) captures only a black box here.",
                 font=("Segoe UI", 15), text_color="#cbd5e1",
                 justify="center").pack(pady=20)
    return win


def apply_shield(win):
    win.update_idletasks()  # ensure the native window really exists
    hwnd = capture_shield.top_level(win.winfo_id())
    capture_shield.set_hidden(hwnd, True)
    return hwnd


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prove", action="store_true",
                    help="auto-capture with mss, save a proof PNG, then exit")
    ap.add_argument("--out", default="proof_capture.png")
    args = ap.parse_args()

    win = build_window()

    def after_shown():
        hwnd = apply_shield(win)
        print("shield applied; excluded from capture:",
              capture_shield.is_hidden(hwnd))

        if not args.prove:
            print("Window is open. Try Snipping Tool (Win+Shift+S) on it.")
            return

        from mss import MSS
        from PIL import Image
        time.sleep(0.5)
        with MSS() as sct:
            shot = sct.grab(sct.primary_monitor)
            img = Image.frombytes("RGB", shot.size, shot.rgb)
        out = Path(args.out)
        img.save(out)
        w, h = img.size
        img.resize((1280, int(h * 1280 / w))).save(out.with_name("proof_view.png"))
        print("captured:", img.size, "->", out.resolve())
        win.after(300, win.destroy)

    win.after(800, after_shown)
    win.mainloop()


if __name__ == "__main__":
    main()
