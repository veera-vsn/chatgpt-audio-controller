from mss import MSS
from PIL import Image
from io import BytesIO
import win32clipboard


def capture_screenshot():
    with MSS() as sct:
        monitor = sct.primary_monitor
        screenshot = sct.grab(monitor)

        return Image.frombytes(
            "RGB",
            screenshot.size,
            screenshot.rgb
        )


def copy_to_clipboard(image):
    buffer = BytesIO()
    image.convert("RGB").save(buffer, "BMP")
    data = buffer.getvalue()[14:]
    buffer.close()

    win32clipboard.OpenClipboard()

    try:
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardData(
            win32clipboard.CF_DIB,
            data
        )
    finally:
        win32clipboard.CloseClipboard()


if __name__ == "__main__":
    image = capture_screenshot()

    # Review the screenshot before copying.
    image.show()

    if input("Copy screenshot? (y/n): ").lower() == "y":
        copy_to_clipboard(image)
        print("Screenshot copied to clipboard.")