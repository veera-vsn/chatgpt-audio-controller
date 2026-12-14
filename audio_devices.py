from pycaw.pycaw import AudioUtilities


def get_audio_devices():
    speakers = {}
    microphones = {}
    virtual_microphones = {}

    for device in AudioUtilities.GetAllDevices():

        if getattr(device.state, "value", device.state) != 1:
            continue

        name = device.FriendlyName
        device_id = device.id

        label = f"{name} [{device_id[-9:-1]}]"

        if device_id.startswith("{0.0.0."):

            if "vb-audio" not in name.lower():
                speakers[label] = device_id

        elif device_id.startswith("{0.0.1."):

            if "cable output" in name.lower():
                virtual_microphones[label] = device_id

            elif "vb-audio" not in name.lower():
                microphones[label] = device_id

    return speakers, microphones, virtual_microphones


def get_default_device(flow, role=0):
    enum = AudioUtilities.GetDeviceEnumerator()
    return enum.GetDefaultAudioEndpoint(flow, role).GetId()


def find_selected_device(devices, device_id):

    for name, endpoint_id in devices.items():
        if endpoint_id == device_id:
            return name

    return next(iter(devices), "")


if __name__ == "__main__":

    speakers, microphones, virtual = get_audio_devices()

    for title, devices in [
        ("PLAYBACK DEVICES", speakers),
        ("PHYSICAL MICROPHONES", microphones),
        ("VIRTUAL MICROPHONES", virtual)
    ]:
        print(f"\n{title}")

        for name, endpoint_id in devices.items():
            print(f"{name} | {endpoint_id}")