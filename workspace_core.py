"""Local Workspace state and events. All UI callbacks run on the Tk thread."""
from collections import deque
from dataclasses import dataclass, asdict
import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import queue
import threading
import time

from installation import ROOT, APP
SECTIONS = ("Overview", "Devices", "Compute", "Intelligence", "Files and Clipboard",
            "Displays and Input", "Activity", "Settings")


@dataclass(frozen=True)
class Device:
    name: str
    connected: bool
    cpu_percent: float | None = None
    ram_percent: float | None = None
    rtt_ms: float | None = None
    boot_id: str | None = None
    free_bytes: int | None = None
    width: int | None = None
    height: int | None = None


@dataclass(frozen=True)
class Task:
    id: str
    kind: str
    route: str
    state: str
    completed: int
    total: int


@dataclass(frozen=True)
class Event:
    sequence: int
    time: float
    topic: str
    payload: dict


class WorkspaceCore:
    def __init__(self, dashboard):
        self.dashboard = dashboard
        self.devices = {"Acer": Device("Acer", True), "HP": Device("HP", False)}
        self.tasks = {}
        self.files = ()
        self.activity = deque(maxlen=200)
        self.subscribers = {}
        self.pending = queue.SimpleQueue()
        self.sequence = 0
        self.owner = threading.get_ident()
        self.log = logging.getLogger("nodal.workspace")
        if not self.log.handlers:
            handler = RotatingFileHandler(ROOT / "logs" / "workspace.log",
                                          maxBytes=512000, backupCount=3, encoding="utf-8")
            self.log.addHandler(handler)
        self.log.setLevel(logging.INFO)

    def subscribe(self, topic, callback):
        self.subscribers.setdefault(topic, []).append(callback)
        def unsubscribe():
            if callback in self.subscribers.get(topic, []):
                self.subscribers[topic].remove(callback)
        return unsubscribe

    def post(self, topic, payload):
        if threading.get_ident() != self.owner:
            self.pending.put((topic, payload))
        else:
            self.publish(topic, payload)

    def publish(self, topic, payload):
        self.sequence += 1
        event = Event(self.sequence, time.time(), topic, payload)
        if topic in ("connection", "task.state", "assistant.state", "transfer.state", "service", "error"):
            self.activity.append(event)
            self.log.info(json.dumps(asdict(event), ensure_ascii=False))
        for callback in tuple(self.subscribers.get(topic, ())) + tuple(self.subscribers.get("*", ())):
            try:
                callback(event)
            except Exception:
                self.log.exception("Subscriber failed on %s", topic)

    def device(self, key, device):
        old = self.devices[key]
        self.devices[key] = device
        if old.connected != device.connected or old.boot_id != device.boot_id:
            self.publish("connection", {"device": key, "online": device.connected, "boot_id": device.boot_id})
        self.publish("device.metrics", {"device": key, **asdict(device)})

    def tick(self):
        while not self.pending.empty():
            self.publish(*self.pending.get_nowait())
        panel = self.dashboard.compute_panel
        if panel:
            for job in list(panel.scheduler.jobs.values()):
                current = Task(job.id, job.kind, job.plan, job.status, job.completed, job.total)
                prior = self.tasks.get(job.id)
                if prior != current:
                    self.tasks[job.id] = current
                    topic = "task.state" if prior is None or prior.state != current.state else "task.progress"
                    self.publish(topic, asdict(current))

    def snapshot(self):
        d = self.dashboard
        return {"version": 1, "sequence": self.sequence, "sections": list(SECTIONS),
                "devices": {key: asdict(item) for key, item in self.devices.items()},
                "jobs": [asdict(item) for item in self.tasks.values()],
                "files": list(self.files), "next_boot": d.boot_version.get(),
                "boot_service": d.boot_status.get(), "device_manager": d.manager_status.get(),
                "clipboard": d.clip.get(),
                "stream": d.stream.get(), "input": d.control.get(), "reverse": bool(d.reverse),
                "position": d.position.get(), "alignment": d.alignment.get(),
                "assistant": {"language": d.assistant.language.get(), "shortcut": d.assistant.shortcut.get(),
                              "state": d.assistant.status.get(), "allowed": sorted(d.assistant.allowed)}}

    def action(self, name, **params):
        if threading.get_ident() != self.owner:
            raise RuntimeError("Dispatch actions on the UI thread")
        d = self.dashboard
        if name == "refresh_files":
            d.link.send("files")
        elif name == "cancel_transfer":
            d.link.cancel_transfer()
        elif name == "release_input":
            d.control.set(False)
            d.release()
            if d.reverse:
                d.reverse.cancel()
        elif name == "open_section":
            section = params.get("section")
            if section not in SECTIONS:
                raise ValueError("Unknown section")
            d.tabs.select(d.sections[section])
        elif name == "show_assistant":
            d.assistant.show()
        elif name == "show_compute":
            d.open_compute()
        elif name == "cancel_job":
            if not d.compute_panel:
                raise ValueError("No active compute panel")
            job = d.compute_panel.scheduler.jobs.get(params["id"])
            if not job or job.done.is_set():
                raise ValueError("Job is unavailable")
            job.cancel()
        elif name == "submit_tiles":
            from compute import make_units
            count = params["count"]
            if type(count) is not int:
                raise ValueError("Invalid tile count")
            return d.compute_panel.scheduler.submit(make_units("python",count=count),
                                                    params.get("route","Auto"), background=params.get("background", False)).id
        else:
            raise ValueError("Unsupported Workspace action")

