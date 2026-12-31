"""NODAL Compute v1: bounded, data-only workloads, one worker per CPU lane."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import time
import tempfile

MAX_INPUT = 6 * 1024 * 1024
MAX_OUTPUT = 8 * 1024 * 1024
RAM_LIMIT = 384 * 1024 * 1024
MAX_LINE = 12 * 1024 * 1024


def ffmpeg():
    if os.name == "nt":
        from installation import ROOT
        from shutil import which
        return which("ffmpeg.exe") or str(ROOT / "tools" / "ffmpeg.exe")
    return str(Path(__file__).resolve().with_name("ffmpeg"))


def profile():
    if os.name == "nt":
        import psutil
        memory = psutil.virtual_memory()
        cores = psutil.cpu_count(logical=False)
        available = memory.available
        total = memory.total
        model = platform.processor()
        gpu = "No NVIDIA GPU"
        try:
            gpu = subprocess.check_output(["nvidia-smi", "--query-gpu=name,compute_cap,utilization.gpu,memory.free,memory.total",
                                          "--format=csv,noheader"], text=True, timeout=3,
                                         creationflags=subprocess.CREATE_NO_WINDOW).strip()
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        with open("/proc/meminfo") as f:
            memory = {s.split(":")[0]: int(s.split()[1]) * 1024 for s in f}
        total, available = memory["MemTotal"], memory["MemAvailable"]
        with open("/proc/cpuinfo") as f:
            lines = f.readlines()
        cores = len(set(line.split(":")[1] for line in lines if line.startswith("core id")))
        model = next(line.split(":")[1].strip() for line in lines if line.startswith("model name"))
        gpu = "Intel i915" if Path("/sys/class/drm/card0/device/driver").resolve().name == "i915" else "Unverified"
    return {"host": platform.node(), "cpu": model, "logical": os.cpu_count(),
            "physical": cores, "memory": total, "available": available, "gpu": gpu,
            "gpu_slots": 0, "worker_ram": RAM_LIMIT, "ffmpeg": Path(ffmpeg()).is_file(),
            "python": platform.python_version(), "protocol": 1}


def apply_limits(lane, cuda=False):
    if type(lane) is not int or not 0 <= lane < (os.cpu_count() or 1):
        raise ValueError("Invalid CPU lane")
    if os.name == "nt":
        import win32api
        import win32job
        job = win32job.CreateJobObject(None, "")
        limits = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        basic = limits["BasicLimitInformation"]
        basic["LimitFlags"] = (win32job.JOB_OBJECT_LIMIT_AFFINITY |
                               win32job.JOB_OBJECT_LIMIT_JOB_MEMORY |
                               win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)
        basic["Affinity"] = 1 << lane
        limits["JobMemoryLimit"] = 1024**3 if cuda else RAM_LIMIT
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, limits)
        win32job.AssignProcessToJobObject(job, win32api.GetCurrentProcess())
        return job
    import resource
    os.sched_setaffinity(0, {lane})
    resource.setrlimit(resource.RLIMIT_AS, (RAM_LIMIT, RAM_LIMIT))
    return None


def python_tile(unit):
    """Compute an integer-valued Mandelbrot tile with deterministic coordinates."""
    index = unit["index"]
    if type(index) is not int or not 0 <= index < 4096:
        raise ValueError("Invalid tile index")
    result = bytearray()
    for y in range(64):
        cy = (y + (index % 8) * 64) / 256 - 1
        for x in range(256):
            cx = x / 128 - 1.5
            a = b = 0.0
            count = 0
            while count < 128 and a * a + b * b < 4:
                a, b = a * a - b * b + cx, 2 * a * b + cy
                count += 1
            result.append(count)
    return bytes(result)


def image_batch(data):
    from PIL import Image, ImageOps
    with Image.open(io.BytesIO(data) if isinstance(data, bytes) else data, formats=["PNG", "JPEG", "WEBP"]) as source:
        if source.width * source.height > 12_000_000:
            raise ValueError("Image exceeds 12 megapixels")
        image = ImageOps.exif_transpose(source).convert("RGB")
        image.thumbnail((640, 480), Image.Resampling.LANCZOS)
        output = io.BytesIO()
        image.save(output, "PNG", compress_level=4)
        return output.getvalue()


def video_batch(data, source, cuda=False):
    if source not in ("rgb24", "video"):
        raise ValueError("Unsupported source")
    args = [ffmpeg(), "-hide_banner", "-loglevel", "error", "-nostdin",
            "-filter_threads", "1", "-threads", "1", "-protocol_whitelist", "pipe"]
    if source == "rgb24":
        if len(data) % (320 * 180 * 3):
            raise ValueError("Incomplete RGB frames")
        args += ["-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "320x180", "-r", "24"]
    args += ["-i", "pipe:0", "-map", "0:v:0", "-an", "-sn", "-dn", "-frames:v", "96",
             "-vf", "scale=256:144:flags=bilinear+bitexact", "-threads", "1",
             "-fflags", "+bitexact", "-flags:v", "+bitexact", "-c:v", "ffv1",
             "-pix_fmt", "bgr0", "-f", "matroska", "pipe:1"]
    if cuda:
        if os.name != "nt":
            raise ValueError("CUDA unavailable")
        free, busy = subprocess.check_output(["nvidia-smi", "--query-gpu=memory.free,utilization.gpu",
                                              "--format=csv,noheader,nounits"], text=True, timeout=3,
                                             creationflags=subprocess.CREATE_NO_WINDOW).strip().split(",")
        if int(free) < 2048 or int(busy) > 75:
            raise ValueError("GPU busy or insufficient free VRAM")
        args = args[:args.index("-vf")] + ["-vf", "format=nv12,hwupload_cuda,scale_cuda=256:144",
                "-c:v", "h264_nvenc", "-preset", "p4", "-movflags", "frag_keyframe+empty_moov",
                "-f", "mp4", "pipe:1"]
    streamed = hasattr(data, "read")
    if streamed:
        args[args.index("pipe:0")] = "fd:"
        args[args.index("pipe")] = "fd"
    result = subprocess.run(args, stdin=data if streamed else None, input=None if streamed else data,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            timeout=30, creationflags=0x08000000 if os.name == "nt" else 0)
    if result.returncode or not result.stdout:
        raise ValueError("FFmpeg could not process this clip")
    return result.stdout


def execute(unit, stream=None):
    if unit.get("gpu", 0) != 0:
        raise ValueError("GPU execution is disabled for this worker")
    kind = unit["kind"]
    if kind == "python":
        return python_tile(unit)
    if stream is not None:
        stream.seek(0)
        if kind == "image":
            return image_batch(stream)
        if kind in ("cuda", "ffmpeg"):
            return video_batch(stream, "video", kind == "cuda")
        raise ValueError("Invalid streamed workload")
    raw = unit["data"]
    if len(raw) > 4 * ((MAX_INPUT + 2) // 3):
        raise ValueError("Input too large")
    data = base64.b64decode(raw, validate=True)
    if len(data) > MAX_INPUT or not data:
        raise ValueError("Invalid input size")
    if kind == "image":
        return image_batch(data)
    if kind == "ffmpeg":
        return video_batch(data, unit.get("source", "video"))
    raise ValueError("Unsupported workload")


def serve():
    limits = stream = None
    while True:
        raw = sys.stdin.buffer.readline(MAX_LINE + 1)
        if not raw or len(raw) > MAX_LINE:
            break
        try:
            message = json.loads(raw)
            action = message["action"]
            if action == "compute-profile":
                result = profile()
            elif action == "compute-start" and limits is None:
                limits = (apply_limits(message["lane"], message.get("cuda") is True),)
                result = {"lane": message["lane"], "ram": RAM_LIMIT, "gpu_slots": 0}
            elif action == "compute-begin" and limits is not None and stream is None:
                size = message["size"]
                if type(size) is not int or not 0 < size <= 256 * 2**20:
                    raise ValueError("Invalid size")
                stream = tempfile.TemporaryFile()
                digest = hashlib.sha256()
                result = {"size": size}
            elif action == "compute-add" and stream is not None:
                chunk = base64.b64decode(message["data"], validate=True)
                if not 0 < len(chunk) <= 512 * 1024 or stream.tell() + len(chunk) > size:
                    raise ValueError("Invalid chunk")
                stream.write(chunk)
                digest.update(chunk)
                result = {"offset": stream.tell()}
            elif action == "compute-run" and limits is not None:
                start = time.perf_counter()
                try:
                    if stream is not None and (stream.tell() != size or digest.hexdigest() != message["unit"]["sha256"]):
                        raise ValueError("Input checksum mismatch")
                    data = execute(message["unit"], stream)
                finally:
                    if stream is not None:
                        stream.close()
                        stream = None
                if len(data) > MAX_OUTPUT:
                    raise ValueError("Output too large")
                result = {"data": base64.b64encode(data).decode("ascii"),
                          "sha256": hashlib.sha256(data).hexdigest(),
                          "work_ms": round((time.perf_counter()-start)*1000, 3)}
            else:
                raise ValueError("Invalid worker action or state")
            response = {"result": result}
        except (ValueError, KeyError, TypeError, OSError, MemoryError, subprocess.SubprocessError) as error:
            response = {"error": str(error)}
        print(json.dumps(response, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    serve()
