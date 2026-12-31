"""Local, user-confirmed Blender preview. Only the desktop picker can submit scenes."""
import hashlib
import os
from pathlib import Path
import subprocess
import time
from PIL import Image
import psutil
from workspace_link import Channel

BLENDER = Path(os.environ["ProgramFiles"]) / "Blender Foundation/Blender 5.3/blender.exe"


def render(job):
    if not BLENDER.is_file() or psutil.virtual_memory().available < 4 * 2**30:
        raise ValueError("Blender missing or insufficient memory")
    gpu = subprocess.check_output(["nvidia-smi", "--query-gpu=memory.free,utilization.gpu",
                      "--format=csv,noheader,nounits"], creationflags=subprocess.CREATE_NO_WINDOW,
                      text=True, timeout=3)
    free, busy = map(int, gpu.split(","))
    if free < 4096 or busy > 60:
        raise ValueError("GPU busy or insufficient VRAM")
    path = Path(job.units[0]["path"])
    if path.suffix.lower() != ".blend" or not path.is_file():
        raise ValueError("Choose a trusted Blender project")
    frames = [unit.get("frame", 1) for unit in job.units]
    if not 1 <= len(frames) <= 24 or any(type(i) is not int or not 1 <= i <= 9999 for i in frames):
        raise ValueError("Choose up to 24 frames between 1 and 9999")
    if len(set(frames)) != len(frames) or any(unit["path"] != str(path) for unit in job.units):
        raise ValueError("Use one scene and unique frame numbers")
    args = [str(BLENDER), "-b", "--factory-startup", "--disable-autoexec", str(path),
            "-t", "2", "-E", "CYCLES", "-o", str(job.folder / "preview-####"), "-F", "PNG",
            "--python-expr", "import bpy;s=bpy.context.scene;s.render.use_compositing=False;"
            "s.render.use_sequencer=False;s.render.resolution_percentage=25;s.cycles.samples=4;"
            "s.cycles.use_denoising=False", "-f", ",".join(map(str, frames)), "--", "--cycles-device", "CUDA"]
    worker = Channel()
    with job.lock:
        if job.stop.is_set():
            return
        worker.process = subprocess.Popen(args, creationflags=subprocess.CREATE_NO_WINDOW,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        job.workers.add(worker)
    try:
        started = time.monotonic()
        while worker.process.poll() is None:
            if job.stop.wait(.2):
                return
            if time.monotonic() - started > 180:
                raise ValueError("Blender preview timed out")
            job.completed = min(len(frames), len(list(job.folder.glob("preview-*.png"))))
        code = worker.process.returncode
        if job.stop.is_set():
            return
        if code:
            raise ValueError("Blender preview failed")
        for frame in frames:
            output = job.folder / f"preview-{frame:04d}.png"
            with Image.open(output, formats=["PNG"]) as preview:
                preview.verify()
            with output.open("rb") as stream:
                job.results[frame] = hashlib.file_digest(stream, "sha256").hexdigest()
        job.completed = job.stats["Acer"]["units"] = len(frames)
    finally:
        with job.lock:
            job.workers.discard(worker)
        worker.close()

