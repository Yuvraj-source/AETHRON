from contextlib import contextmanager
import threading

_MIC_LOCK = threading.Lock()

try:
    import sounddevice as sd
    _AUDIO_AVAILABLE = True
except Exception:  # pragma: no cover - environment-dependent
    sd = None
    _AUDIO_AVAILABLE = False


SAMPLE_RATE = 16000
CHANNELS = 1
DTYPE = "int16"

PREFERRED_MICROPHONES = (
    "oneplus buds 4",
)

EXCLUDED_NAMES = (
    "stereo mix",
    "sound mapper",
    "primary sound capture",
)


def _get_candidates():
    if not _AUDIO_AVAILABLE or sd is None:
        return []

    devices = sd.query_devices()
    hostapis = sd.query_hostapis()
    candidates = []

    for index, device in enumerate(devices):
        if device["max_input_channels"] < 1:
            continue

        name = device["name"].lower()
        api = hostapis[device["hostapi"]]["name"]

        if any(item in name for item in EXCLUDED_NAMES):
            continue

        # Avoid unstable WDM-KS endpoints.
        if api not in ("MME", "Windows DirectSound", "Windows WASAPI"):
            continue

        try:
            sd.check_input_settings(
                device=index,
                channels=CHANNELS,
                samplerate=SAMPLE_RATE,
                dtype=DTYPE,
            )
        except Exception:
            continue

        if any(item in name for item in PREFERRED_MICROPHONES):
            priority = 0
        elif "microphone array" in name and api == "MME":
            priority = 1
        elif "microphone array" in name:
            priority = 2
        elif "microphone" in name or "headset" in name:
            priority = 3
        else:
            priority = 4

        candidates.append((priority, index, device["name"], api))

    candidates.sort(key=lambda item: item[0])
    return candidates


@contextmanager
def open_input_stream(**kwargs):
    if not _AUDIO_AVAILABLE or sd is None:
        raise RuntimeError(
            "sounddevice is not installed. Audio input is unavailable. "
            "Install sounddevice to enable microphone input."
        )

    settings = {
        "samplerate": SAMPLE_RATE,
        "channels": CHANNELS,
        "dtype": DTYPE,
    }
    settings.update(kwargs)

    failures = []

    with _MIC_LOCK:
        for _, index, name, api in _get_candidates():
            try:
                stream = sd.RawInputStream(device=index, **settings)
                stream.start()
            except Exception as error:
                failures.append(f"{name} [{api}]: {error}")
                try:
                    stream.close()
                except Exception:
                    pass
                continue

            print(f"AETHRON microphone: {name} [{api}]")

            try:
                yield stream
            finally:
                try:
                    stream.stop()
                except Exception:
                    pass
                try:
                    stream.close()
                except Exception:
                    pass

            return

    details = "\n".join(failures)
    raise RuntimeError(
        "No usable microphone found. Connect a microphone and retry.\n"
        + details
    )
