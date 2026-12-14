import pyaudiowpatch as pyaudio

RATE = 48000
CHANNELS = 2
CHUNK = 1024

SOURCE = 20  # Realtek Speakers Loopback
TARGET = 14  # CABLE Input

p = pyaudio.PyAudio()
source = None
target = None

try:
    source = p.open(
        format=pyaudio.paInt16,
        channels=CHANNELS,
        rate=RATE,
        input=True,
        input_device_index=SOURCE,
        frames_per_buffer=CHUNK
    )

    target = p.open(
        format=pyaudio.paInt16,
        channels=CHANNELS,
        rate=RATE,
        output=True,
        output_device_index=TARGET,
        frames_per_buffer=CHUNK
    )

    print("Audio bridge started.")
    print("Realtek Speakers -> VB-CABLE")
    print("Press Ctrl+C to stop.")

    while True:
        data = source.read(
            CHUNK,
            exception_on_overflow=False
        )
        target.write(data)

except KeyboardInterrupt:
    print("\nStopping audio bridge...")

except Exception as e:
    print(f"Error: {e}")

finally:
    for stream in (source, target):
        if stream is not None:
            stream.stop_stream()
            stream.close()

    p.terminate()
    print("Audio bridge stopped.")