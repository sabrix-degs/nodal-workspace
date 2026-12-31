"""Local microphone capture. No device opens until an explicit activation."""
import time
import queue
import threading
import numpy as np
import sounddevice as sd
import av


def microphones():
    result = {}
    for index, device in enumerate(sd.query_devices()):
        if not device["max_input_channels"]:
            continue
        host = sd.query_hostapis(device["hostapi"])["name"]
        if "WDM-KS" in host or "Stereo Mix" in device["name"]:
            continue
        label = f"{device['name']} ({host})"
        result[label] = (index, int(device["default_samplerate"]))
    return result


def default_mic(devices):
    for host in sd.query_hostapis():
        if "WASAPI" in host["name"]:
            for label, (index, _) in devices.items():
                if index == host["default_input_device"]:
                    return label
    return next(iter(devices), "")


def resample(samples, rate):
    if rate == 16000:
        return samples
    frame = av.AudioFrame.from_ndarray(samples.reshape(1, -1), format="fltp", layout="mono")
    frame.sample_rate = rate
    converter = av.AudioResampler(format="fltp", layout="mono", rate=16000)
    frames = converter.resample(frame) + converter.resample(None)
    return np.concatenate([f.to_ndarray().ravel() for f in frames])


def capture(device, held, check, meter):
    index, rate = device
    frames = []
    pending = queue.Queue(maxsize=80)
    dropped = threading.Event()

    def callback(data, count, timing, status):
        if status.input_overflow:
            dropped.set()
        try:
            pending.put_nowait(data[:, 0].copy())
        except queue.Full:
            dropped.set()

    check()
    if not held():
        raise ValueError("Hold the shortcut while speaking")
    started = time.monotonic()
    with sd.InputStream(device=index, samplerate=rate, channels=1, dtype="float32",
                        blocksize=rate // 20, callback=callback):
        last = time.monotonic()
        while held() and time.monotonic() - started < 30:
            check()
            try:
                chunk = pending.get(timeout=0.08)
            except queue.Empty:
                if time.monotonic() - last > 2:
                    raise RuntimeError("No audio from this microphone. Choose another input.")
                continue
            last = time.monotonic()
            frames.append(chunk)
            meter(min(100, 500 * float(np.sqrt(np.mean(chunk ** 2)))))
    check()
    if dropped.is_set():
        raise RuntimeError("Audio dropped. Please retry.")
    if len(frames) < 5:
        raise ValueError("Speak for at least half a second")
    samples = np.concatenate(frames)
    peak = float(np.max(np.abs(samples)))
    if not np.isfinite(peak) or peak < 0.001:
        raise ValueError("No audible signal. Check microphone mute and input selection.")
    return resample(samples, rate), peak

