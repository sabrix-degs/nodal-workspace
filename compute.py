"""NODAL Compute scheduler. A lane is one long-lived, bounded worker process."""
from collections import deque
import base64
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading
import time
import uuid

import adaptive
import psutil
from workspace_link import Channel
from compute_worker import MAX_INPUT, RAM_LIMIT

from installation import ROOT, APP
RESULTS = ROOT / "storage" / "compute"
ROUTES = ("Acer", "HP", "Combined", "Auto")
SUFFIXES = {"cuda": ".mp4", "python": ".bin", "image": ".png", "ffmpeg": ".mkv"}


def open_worker(device):
    channel = Channel()
    if device == "HP":
        channel.connect("nodal-compute")
    else:
        executable = Path(sys.executable).with_name("python.exe")
        channel.process = subprocess.Popen([str(executable), "-I", "-B", str(APP / "compute_worker.py")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW)
    return channel


PROFILES = {}


def capabilities(device):
    worker = open_worker(device)
    try:
        result = worker.request("compute-profile")
        if result["protocol"] != 1:
            raise ValueError("Worker protocol mismatch")
        PROFILES[device] = time.monotonic(), result
        return result
    finally:
        worker.close()


def capacity(device, profile):
    # Preserve interactive capacity and reserve at least 1 GiB for the OS.
    settings = adaptive.limits()
    cores = min(profile["physical"], settings[device])
    memory_slots = max(0, (profile["available"] - settings["reserve"] * 2**20) // RAM_LIMIT)
    if device == "Acer":
        import win32gui
        import win32process
        foreground = ""
        try:
            foreground = psutil.Process(win32process.GetWindowThreadProcessId(
                win32gui.GetForegroundWindow())[1]).name().lower()
        except (psutil.Error, OSError):
            pass
        if foreground in {"blender.exe", "photoshop.exe", "afterfx.exe", "adobe premiere pro.exe",
                          "resolve.exe", "illustrator.exe", "figma.exe"}:
            cores = min(cores, 2)
        load = psutil.cpu_percent(interval=.1)
        cores = min(cores, max(0, round(profile["logical"] * (0.85 - load/100))))
    return min(cores, memory_slots)


def make_units(kind, files=(), count=32):
    if kind == "python":
        if not 1 <= count <= 4096:
            raise ValueError("Choose 1 to 4096 tiles")
        return [{"kind": kind, "index": i} for i in range(count)]
    if kind not in ("ffmpeg", "image", "cuda") or not files:
        raise ValueError("Select at least one input file")
    units = []
    for path in files:
        path = Path(path).resolve(strict=True)
        size = path.stat().st_size
        if not path.is_file() or not 0 < size <= 256 * 2**20:
            raise ValueError("Choose a regular file up to 256 MiB")
        units.append({"kind": kind, "path": str(path), "size": size})
    return units


def send_unit(channel, unit, stop):
    if "path" not in unit:
        return channel.request("compute-run", unit=unit)
    start = time.perf_counter()
    digest = hashlib.sha256()
    with open(unit["path"], "rb") as source:
        try:
            channel.request("compute-begin", size=unit["size"])
        except ValueError as error:
            if str(error) != "Invalid worker action or state" or unit["size"] > MAX_INPUT:
                raise
            # v8 workers support the original bounded request only.
            data = source.read(MAX_INPUT + 1)
            if len(data) != unit["size"]:
                raise ValueError("Input changed")
            return channel.request("compute-run", unit={"kind": unit["kind"],
                                   "data": base64.b64encode(data).decode()})
        while chunk := source.read(512 * 1024):
            if stop.is_set():
                raise ConnectionError("Cancelled")
            channel.request("compute-add", data=base64.b64encode(chunk).decode())
            digest.update(chunk)
    result = channel.request("compute-run", unit={"kind": unit["kind"], "sha256": digest.hexdigest()})
    channel.last_ms = (time.perf_counter() - start) * 1000
    return result


class Job:
    def __init__(self, units, route, background=False):
        if route not in ROUTES or not units:
            raise ValueError("Choose a route and one or more work units")
        self.id = uuid.uuid4().hex[:12]
        self.units = units
        self.kind = units[0]["kind"]
        if any(unit["kind"] != self.kind for unit in units):
            raise ValueError("Use one workload type per job")
        self.background = background
        self.route = route
        if background and route != "HP":
            raise ValueError("Background jobs run on HP")
        self.plan = route
        self.lanes = {}
        self.estimate = {}
        self.input_bytes = sum(unit.get("size", len(unit.get("data", "")) * 3 // 4) for unit in units)
        if self.kind in ("cuda", "blender") and route not in ("Acer", "Auto"):
            raise ValueError("CUDA requires the Acer")
        self.status = "Queued"
        self.completed = 0
        self.total = len(units)
        self.stop = threading.Event()
        self.done = threading.Event()
        self.lock = threading.Lock()
        self.pending = deque(range(self.total))
        self.workers = set()
        self.results = {}
        self.error = ""
        self.stats = {name: {"units": 0, "tx": 0, "rx": 0, "worker_ms": 0, "request_ms": 0,
                              "connections": 0} for name in ("Acer", "HP")}
        self.seconds = 0
        self.started = None
        self.local_only = False
        self.folder = RESULTS / self.id
        self.queue_file = RESULTS / "queue" / (self.id + ".json")

    def persist(self):
        if self.kind == "blender" or any("data" in u for u in self.units):
            return
        self.queue_file.parent.mkdir(exist_ok=True, parents=True)
        temp = self.queue_file.with_suffix(".tmp")
        recipe = {"route": self.route, "kind": self.kind, "count": self.total, "background": self.background,
                  "input_stats": [[Path(u["path"]).stat().st_size, Path(u["path"]).stat().st_mtime_ns]
                                  for u in self.units if "path" in u],
                  "files": [u["path"] for u in self.units if "path" in u]}
        temp.write_text(json.dumps(recipe), encoding="utf-8")
        temp.replace(self.queue_file)

    def clear_pending(self):
        self.queue_file.unlink(missing_ok=True)

    def cancel(self):
        self.stop.set()
        self.clear_pending()
        with self.lock:
            for channel in self.workers:
                process = channel.process
                if process and process.poll() is None:
                    process.kill()

    def process(self, device, lane):
        attempts = 0
        while not self.stop.is_set():
            with self.lock:
                if not self.pending:
                    return
            channel = None
            index = None
            try:
                channel = open_worker(device)
                with self.lock:
                    self.workers.add(channel)
                channel.request("compute-start", lane=lane, cuda=self.kind == "cuda")
                with self.lock:
                    self.stats[device]["connections"] += 1
                while not self.stop.is_set():
                    with self.lock:
                        if not self.pending:
                            return
                        index = self.pending.popleft()
                    response = send_unit(channel, self.units[index], self.stop)
                    data = base64.b64decode(response["data"], validate=True)
                    digest = hashlib.sha256(data).hexdigest()
                    if digest != response["sha256"]:
                        raise ValueError("Result checksum mismatch")
                    if self.stop.is_set():
                        return
                    path = self.folder / f"{index:04d}{SUFFIXES[self.kind]}"
                    with path.open("xb") as out:
                        out.write(data)
                    with self.lock:
                        self.results[index] = digest
                        self.completed += 1
                        stats = self.stats[device]
                        stats["units"] += 1
                        stats["worker_ms"] += response["work_ms"]
                        stats["request_ms"] += channel.last_ms
                        index = None
                        attempts = 0
            except (OSError, subprocess.SubprocessError) as exc:
                if self.stop.is_set():
                    return
                with self.lock:
                    if index is not None:
                        self.pending.appendleft(index)
                attempts += 1
                if attempts >= 5:
                    self.error = str(exc)
                    return
                self.stop.wait(min(4, 0.25 * 2**attempts))
            except (ValueError, KeyError, TypeError) as exc:
                self.error = str(exc)
                self.stop.set()
                return
            finally:
                if channel:
                    with self.lock:
                        self.workers.discard(channel)
                        stats = self.stats[device]
                        stats["tx"] += channel.sent
                        stats["rx"] += channel.received
                    channel.close()

    def run(self):
        started = self.started = time.perf_counter()
        self.folder.mkdir(parents=True, exist_ok=False)
        self.status = "Running"
        try:
            if self.kind == "blender":
                from blender_job import render
                self.lanes = {"Acer": 1}
                render(self)
                self.status = "Complete" if self.completed else "Cancelled"
                return
            threads = []
            slots = {}
            for device in ("Acer", "HP"):
                if (self.kind == "cuda" or self.local_only) and device != "Acer":
                    continue
                if self.route not in (device, "Combined", "Auto"):
                    continue
                try:
                    stamp, cached = PROFILES.get(device, (0, None))
                    if self.route == "Auto" and device == "HP" and cached and time.monotonic() - stamp < 30:
                        details = cached
                    else:
                        details = capabilities(device)
                    count = min(capacity(device, details), self.total)
                except (OSError, ValueError, subprocess.SubprocessError) as error:
                    if self.route == device:
                        raise
                    self.error = str(error)
                    continue
                if count:
                    if self.kind == "cuda" and details["available"] < (adaptive.limits()["reserve"] + 1024) * 2**20:
                        continue
                    slots[device] = 1 if self.kind == "cuda" else count
            if self.route == "Auto" and slots:
                self.plan, self.estimate = adaptive.predict(RESULTS, self.kind, self.total,
                                                            self.input_bytes / self.total, slots)
                if self.plan != "Acer" and "Acer" in slots:
                    try:
                        slots["HP"] = min(capacity("HP", capabilities("HP")), self.total)
                    except (OSError, ValueError, subprocess.SubprocessError):
                        slots.pop("HP", None)
                        self.plan = "Acer"
                    if not slots.get("HP"):
                        self.plan = "Acer"
            for device, count in slots.items():
                if self.plan not in (device, "Combined"):
                    continue
                self.lanes[device] = count
                for lane in range(count):
                    threads.append(threading.Thread(target=self.process, args=(device, lane), daemon=True))
            if not threads:
                raise RuntimeError("No available CPU or RAM capacity")
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            if self.completed == self.total:
                self.status = "Complete"
                self.error = ""
            elif self.error:
                self.status = "Failed"
            else:
                self.status = "Cancelled" if self.stop.is_set() else "Failed"
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as ex:
            self.status, self.error = "Failed", str(ex)
        finally:
            self.seconds = time.perf_counter() - started
            manifest = {"job": self.id, "kind": self.kind, "route": self.route, "plan": self.plan, "status": self.status,
                        "lanes": self.lanes, "input_bytes": self.input_bytes, "estimate": self.estimate, "elapsed": self.seconds, "results": self.results, "workers": self.stats}
            (self.folder / "manifest.json").write_text(json.dumps(manifest, indent=2))
            if self.status in ("Complete", "Cancelled"):
                self.clear_pending()
            self.done.set()


class Scheduler:
    def __init__(self):
        self.jobs = {}
        self.queue = queue.Queue()
        self.background_queue = queue.Queue()
        self.hp_lock = threading.Lock()
        self.worker = threading.Thread(target=self.run, args=(self.queue,), daemon=True)
        self.background_worker = threading.Thread(target=self.run, args=(self.background_queue,), daemon=True)
        self.worker.start()
        self.background_worker.start()

    def submit(self, units, route="Combined", background=False):
        job = Job(units, route, background)
        job.persist()
        self.jobs[job.id] = job
        target = self.background_queue if background else self.queue
        target.put(job)
        return job

    def recovery(self):
        return [p.stem for p in (RESULTS / "queue").glob("*.json")
                if p.stem not in self.jobs or self.jobs[p.stem].status == "Failed"]

    def retry(self, ident):
        if not re.fullmatch(r"[a-f0-9]{12}", ident):
            raise ValueError("Invalid job identifier")
        path = RESULTS / "queue" / (ident + ".json")
        recipe = json.loads(path.read_text(encoding="utf-8"))
        units = make_units(recipe["kind"], recipe["files"], recipe["count"])
        current = [[Path(u["path"]).stat().st_size, Path(u["path"]).stat().st_mtime_ns]
                   for u in units if "path" in u]
        if recipe.get("input_stats", current) != current:
            raise ValueError("Source files changed since the original job")
        job = self.submit(units, recipe["route"], recipe.get("background", False))
        path.unlink()
        return job

    def run(self, pending):
        while True:
            job = pending.get()
            try:
                if job.stop.is_set():
                    job.status = "Cancelled"
                    job.done.set()
                elif job.route in ("HP", "Combined"):
                    with self.hp_lock:
                        if job.stop.is_set():
                            job.status = "Cancelled"
                            job.done.set()
                        else:
                            job.run()
                elif job.route == "Auto" and job.kind not in ("cuda", "blender"):
                    if self.hp_lock.acquire(blocking=False):
                        try:
                            job.run()
                        finally:
                            self.hp_lock.release()
                    else:
                        job.local_only = True
                        job.run()
                else:
                    job.run()
            except (OSError, ValueError, RuntimeError) as error:
                job.status, job.error = "Failed", str(error)
                job.done.set()
            finally:
                pending.task_done()
