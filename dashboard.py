"""NODAL Workspace dashboard. Remote input is captured only while its window is active."""
import base64
import ctypes
from ctypes import wintypes
import io
import json
from pathlib import Path
import queue
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, ttk

import psutil
from PIL import Image, ImageTk
import win32api
import pywintypes
from tkinterdnd2 import DND_FILES, TkinterDnD

from workspace_link import Channel, Workspace
from workspace_core import WorkspaceCore, Device, SECTIONS
from boot_engine import STATUS, VERSIONS, read_profile, set_profile

from installation import ROOT, APP, PEER, BOOT_NETWORK, initialize, create_key
SETTINGS = ROOT / "config" / "workspace.json"
USER = ctypes.windll.user32
HOTKEY = 481
WM_HOTKEY = 0x0312


class Emergency:
    def __init__(self):
        self.release = threading.Event()
        self.stop = threading.Event()
        self.ready = threading.Event()
        self.registered = False
        self.thread = threading.Thread(target=self.listen, daemon=True)
        self.thread.start()
        self.ready.wait(1)

    def listen(self):
        self.thread_id = ctypes.windll.kernel32.GetCurrentThreadId()
        # An outgoing Workspace can still own the shortcut during handoff.
        while not self.stop.is_set():
            self.registered = bool(USER.RegisterHotKey(None, HOTKEY, 0x4003, 0x7B))
            self.ready.set()
            if self.registered:
                break
            self.stop.wait(0.5)
        if not self.registered:
            return
        message = wintypes.MSG()
        try:
            while not self.stop.wait(0.015):
                if USER.PeekMessageW(ctypes.byref(message), None, WM_HOTKEY, WM_HOTKEY, 1):
                    self.release.set()
        finally:
            USER.UnregisterHotKey(None, HOTKEY)


class AdaptiveVideo:
    profiles = ((480, 6, 50), (720, 9, 62), (960, 12, 72), (1366, 15, 77))

    def __init__(self):
        self.index = 2
        self.good = 0

    @property
    def width(self):
        return self.profiles[self.index][0]

    @property
    def fps(self):
        return self.profiles[self.index][1]

    @property
    def jpeg(self):
        return self.profiles[self.index][2]

    def adjust(self, fps, mbps, latency_ms):
        if fps < self.fps * .75 or latency_ms > 1000 / self.fps or mbps > 12:
            self.index = max(0, self.index - 1)
            self.good = 0
        elif fps >= self.fps * .9 and latency_ms < 65 and mbps < 8:
            self.good += 1
            if self.good >= 3:
                self.index = min(len(self.profiles) - 1, self.index + 1)
                self.good = 0
        else:
            self.good = 0


class Video:
    def __init__(self):
        self.enabled = threading.Event()
        self.stop = threading.Event()
        self.frames = queue.Queue(maxsize=1)
        self.stats = ""
        self.worker = threading.Thread(target=self.run, daemon=True)
        self.worker.start()

    def run(self):
        while not self.stop.is_set():
            if not self.enabled.wait(0.25):
                continue
            channel = Channel()
            try:
                channel.connect()
                start, count, size = time.monotonic(), 0, 0
                quality = AdaptiveVideo()
                while self.enabled.is_set() and not self.stop.is_set():
                    before = time.monotonic()
                    frame = channel.request("frame", width=quality.width, quality=quality.jpeg)
                    image = Image.open(io.BytesIO(base64.b64decode(frame["jpeg"])))
                    image.load()
                    try:
                        self.frames.put_nowait(image)
                    except queue.Full:
                        try:
                            self.frames.get_nowait()
                        except queue.Empty:
                            pass
                        self.frames.put_nowait(image)
                    count += 1
                    size += len(frame["jpeg"])
                    elapsed = time.monotonic() - start
                    if elapsed >= 1:
                        self.stats = f"{count / elapsed:.1f} fps   {8 * size / elapsed / 1e6:.2f} Mb/s   {channel.last_ms:.0f} ms"
                        quality.adjust(count / elapsed, 8 * size / elapsed / 1e6, channel.last_ms)
                        start, count, size = time.monotonic(), 0, 0
                    self.stop.wait(max(0, 1 / quality.fps - (time.monotonic() - before)))
            except (ValueError, OSError, RuntimeError, queue.Empty) as error:
                self.stats = "Reconnecting video"
                self.stop.wait(1)
            finally:
                channel.close()


class Dashboard:
    def __init__(self):
        self.identity = initialize()
        self.root = TkinterDnD.Tk()
        self.root.title("NODAL Workspace • 0.2.0 alpha")
        self.root.geometry("990x665")
        self.root.minsize(850, 560)
        self.root.configure(bg="#101b26")
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.update_idletasks()
        self.link = Workspace(self.root.winfo_id())
        self.compute_panel = None
        self.video = Video()
        self.position = tk.StringVar(value="Right")
        self.alignment = tk.StringVar(value="Center")
        if SETTINGS.exists():
            try:
                settings = json.loads(SETTINGS.read_text())
                position = settings["position"]
                if settings.get("alignment") in ("Start", "Center", "End"):
                    self.alignment.set(settings["alignment"])
                if position in ("Left", "Right", "Above", "Below"):
                    self.position.set(position)
            except (OSError, ValueError, KeyError):
                pass
        self.clip = tk.BooleanVar(value=False)
        self.link.sync_enabled = False
        self.control = tk.BooleanVar(value=False)
        self.stream = tk.BooleanVar(value=False)
        self.remote = None
        self.reverse = None
        self.remote_size = (1366, 768)
        self.window_size = (self.root.winfo_screenwidth(), self.root.winfo_screenheight())
        self.armed = False
        self.last_update = 0
        self.device_name = "Remote device"
        self.boot_process = None
        self.boot_status = tk.StringVar(value="Checking boot engine")
        self.boot_version = tk.StringVar(value=read_profile())
        self.emergency = Emergency()
        from intelligence import Assistant
        self.assistant = Assistant(self)
        self.core = WorkspaceCore(self)
        self.manager_process = None
        self.last_service_check = 0
        self.manager_status = tk.StringVar(value="Local registry ready")
        self.manager_events = queue.SimpleQueue()
        self.build()
        if PEER.exists():
            self.link.worker.start()
        else:
            self.device.configure(text="Local only • configure a v10 peer in Settings")
            self.notice.configure(text="Remote features require a verified peer.")
            self.link.sync_enabled = False
        self.tick_job = self.root.after(20, self.tick)

    def build(self):
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TFrame", background="#101b26")
        style.configure("TLabel", background="#101b26", foreground="#dce9f4", font=("Segoe UI", 10))
        style.configure("Title.TLabel", font=("Segoe UI", 18, "bold"), foreground="#7ce8d5")
        style.configure("TCheckbutton", background="#101b26", foreground="#dce9f4", font=("Segoe UI", 10))
        style.map("TCheckbutton", background=[("active", "#20384a")])
        style.configure("TButton", font=("Segoe UI", 10), padding=6)
        self.tabs = ttk.Notebook(self.root)
        self.tabs.pack(fill="both", expand=True)
        self.sections = {}
        for section in SECTIONS:
            frame = ttk.Frame(self.tabs, padding=12)
            self.sections[section] = frame
            self.tabs.add(frame, text=section)
        body = self.sections["Overview"]
        title = ttk.Frame(body)
        title.pack(fill="x")
        ttk.Label(title, text="NODAL Workspace • Alpha", style="Title.TLabel").pack(side="left")
        ttk.Button(title, text="Intelligence", command=self.assistant.show).pack(side="right", padx=6)
        ttk.Button(title, text="Compute", command=self.open_compute).pack(side="right")
        self.local = ttk.Label(body)
        self.local.pack(anchor="w", pady=(12, 3))
        self.device = ttk.Label(body, text="Connecting to HP …")
        self.device.pack(anchor="w", pady=3)
        self.status = ttk.Label(body)
        self.status.pack(anchor="w", pady=(3, 5))
        boot = self.boot_row = ttk.Frame(body)
        boot.pack(fill="x", pady=(0, 10))
        ttk.Label(boot, textvariable=self.boot_status).pack(side="left")
        ttk.Button(boot, text="Boot log", command=self.open_log).pack(side="right")
        version = ttk.Combobox(boot, values=VERSIONS, textvariable=self.boot_version,
                               state="readonly", width=6)
        version.pack(side="right", padx=6)
        version.bind("<<ComboboxSelected>>", self.select_profile)
        ttk.Label(boot, text="Next boot").pack(side="right")
        row = ttk.Frame(body)
        row.pack(fill="x")
        ttk.Checkbutton(row, text="Sync clipboard", variable=self.clip, command=self.clip_changed).pack(side="left")
        ttk.Checkbutton(row, text="Share input", variable=self.control, command=self.control_changed).pack(side="left", padx=14)
        ttk.Label(row, text="HP position").pack(side="left")
        choice = ttk.Combobox(row, values=("Left", "Right", "Above", "Below"), state="readonly",
                              width=7, textvariable=self.position)
        choice.pack(side="left", padx=6)
        choice.bind("<<ComboboxSelected>>", self.save_position)
        ttk.Checkbutton(row, text="Stream screen", variable=self.stream, command=self.video_changed).pack(side="right")
        placement = ttk.Frame(body)
        placement.pack(fill="x", pady=(4, 0))
        ttk.Label(placement, text="Screen alignment").pack(side="left")
        offset = ttk.Combobox(placement, values=("Start", "Center", "End"), state="readonly",
                              width=8, textvariable=self.alignment)
        offset.pack(side="left", padx=6)
        offset.bind("<<ComboboxSelected>>", self.save_position)
        self.help = ttk.Label(placement, text="F12 or Ctrl+Alt+F12 releases input.")
        self.help.pack(side="left", padx=14, pady=5)
        center = ttk.Frame(body)
        center.pack(expand=True, fill="both")
        files = ttk.Frame(center)
        files.pack(side="left", fill="both", padx=(0, 12))
        ttk.Label(files, text="HP shared files").pack(anchor="w")
        self.files = tk.Listbox(files, width=26, height=8, exportselection=False, bg="#1d3040", fg="#e0eef7",
                                selectbackground="#24776d", relief="flat", font=("Segoe UI", 10))
        self.files.pack(fill="both", expand=True, pady=6)
        self.files.bind("<Double-1>", self.download)
        self.files.bind("<Return>", self.download)
        self.files.drop_target_register(DND_FILES)
        self.files.dnd_bind("<<Drop>>", self.drop)
        ttk.Button(files, text="Send files…", command=self.choose).pack(fill="x")
        ttk.Button(files, text="Save selected…", command=self.download).pack(fill="x", pady=4)
        ttk.Button(files, text="Refresh files", command=lambda: self.link.send("files")).pack(fill="x")
        self.preview = tk.Label(center, bg="#182938", fg="#b9cbd7", text="Screen streaming is off")
        self.preview.pack(side="left", expand=True, fill="both")
        ttk.Button(files, text="HP controls Acer", command=self.reverse_input).pack(fill="x")
        ttk.Button(files, text="Cancel transfer", command=self.link.cancel_transfer).pack(fill="x", pady=4)
        self.notice = ttk.Label(body, text="Drop files onto the HP file list to send them.")
        self.notice.pack(anchor="w", pady=(12, 0))
        self.root.bind("<F12>", self.release)
        self.build_sections()
        self.waiting_for_hotkey = not self.emergency.registered
        if self.waiting_for_hotkey:
            self.notice.configure(text="Waiting for Ctrl+Alt+F12. Input sharing is disabled.")

    def build_sections(self):
        from compute_ui import ComputePanel
        self.compute_panel = ComputePanel(self.root)
        self.compute_panel.show(self.sections["Compute"])
        for section in ("Devices", "Intelligence", "Files and Clipboard", "Displays and Input", "Activity", "Settings"):
            frame = self.sections[section]
            if section == "Devices":
                from link_ui import LinkPanel
                self.link_panel = LinkPanel(self, frame)
                self.device_info = ttk.Label(frame, justify="left")
                self.device_info.pack(anchor="w")
                ttk.Label(frame, textvariable=self.manager_status).pack(anchor="w")
                ttk.Button(frame, text="Boot log", command=self.open_log).pack(anchor="w")
            elif section == "Intelligence":
                from optional import install_voice
                ttk.Button(frame, text="Install local voice and model assets…", command=lambda: install_voice(self.root)).pack(anchor="w")
                ttk.Label(frame, text="Text works offline. Voice needs models and microphone access.").pack(anchor="w")
                ttk.Button(frame, text="Open assistant", command=self.assistant.show).pack(anchor="w")
                ttk.Button(frame, text="Permissions", command=self.assistant.permissions).pack(anchor="w")
                ttk.Button(frame, text="Task history", command=self.assistant.history).pack(anchor="w")
                ttk.Button(frame, text="Cancel action", command=self.assistant.cancel).pack(anchor="w")
                ttk.Label(frame, textvariable=self.assistant.hotkey).pack(anchor="w")
                ttk.Label(frame, textvariable=self.assistant.status).pack(anchor="w")
                ttk.Label(frame, textvariable=self.assistant.feedback, wraplength=700).pack(anchor="w")
            elif section == "Files and Clipboard":
                ttk.Checkbutton(frame, text="Sync clipboard", variable=self.clip, command=self.clip_changed).pack(anchor="w")
                controls = ttk.Frame(frame)
                controls.pack(fill="x")
                for label, command in (("Send files…", self.choose), ("Save selected…", self.download),
                                       ("Refresh", lambda:self.link.send("files")), ("Cancel transfer",self.link.cancel_transfer)):
                    ttk.Button(controls, text=label, command=command).pack(side="left")
                self.file_view = tk.Listbox(frame, exportselection=False)
                self.file_view.pack(fill="both", expand=True)
                self.file_view.drop_target_register(DND_FILES)
                self.file_view.dnd_bind("<<Drop>>", self.drop)
                self.file_view.bind("<<ListboxSelect>>", self.select_file)
                self.file_view.bind("<Double-1>", self.download)
                self.file_view.bind("<Return>", self.download)
                self.file_status = ttk.Label(frame)
                self.file_status.pack(anchor="w")
            elif section == "Displays and Input":
                ttk.Checkbutton(frame, text="Share input", variable=self.control, command=self.control_changed).pack(anchor="w")
                ttk.Checkbutton(frame, text="Stream screen", variable=self.stream, command=self.video_changed).pack(anchor="w")
                for label, var, values in (("HP position", self.position, ("Left","Right","Above","Below")),
                                          ("Alignment", self.alignment, ("Start","Center","End"))):
                    ttk.Label(frame,text=label).pack(anchor="w")
                    choice = ttk.Combobox(frame, textvariable=var, values=values, state="readonly")
                    choice.pack(anchor="w")
                    choice.bind("<<ComboboxSelected>>", self.save_position)
                ttk.Button(frame, text="HP controls Acer", command=self.reverse_input).pack(anchor="w")
                ttk.Button(frame, text="Release input", command=lambda:self.core.action("release_input")).pack(anchor="w")
                ttk.Label(frame, text="Ctrl+Alt+F12 releases input and cancels assistant actions.").pack(anchor="w")
            elif section == "Activity":
                self.activity = tk.Listbox(frame)
                self.activity.pack(fill="both", expand=True)
                self.core.subscribe("*", self.on_activity)
                ttk.Button(frame, text="Open diagnostics", command=lambda:__import__("os").startfile(ROOT/"logs")).pack(anchor="w")
            elif section == "Settings":
                ttk.Label(frame,textvariable=self.boot_status).pack(anchor="w")
                ttk.Label(frame, text="Installation ID  " + self.identity).pack(anchor="w")
                ttk.Button(frame, text="Open data folder", command=lambda:__import__("os").startfile(ROOT)).pack(anchor="w")
                ttk.Button(frame, text="Create / view SSH identity", command=create_key).pack(anchor="w")
                ttk.Label(frame, text="Manual v10 peer setup • see installation guide. Restart after configuration.").pack(anchor="w")
                ttk.Label(frame, text="Experimental: reverse input, remote GPU and boot. FFmpeg and Blender are optional.").pack(anchor="w")
                ttk.Label(frame,text="Next boot").pack(anchor="w")
                version = ttk.Combobox(frame, values=VERSIONS, textvariable=self.boot_version, state="readonly")
                version.pack(anchor="w")
                version.bind("<<ComboboxSelected>>", self.select_profile)
                ttk.Label(frame,text="Assistant language").pack(anchor="w")
                language = ttk.Combobox(frame, values=("English","Hinglish"), textvariable=self.assistant.language, state="readonly")
                language.pack(anchor="w")
                language.bind("<<ComboboxSelected>>", self.assistant.save)
                ttk.Button(frame,text="Assistant settings",command=self.assistant.show).pack(anchor="w")
        if not BOOT_NETWORK.exists():
            for panel in (self.sections["Settings"], self.boot_row):
                for widget in panel.winfo_children():
                    if isinstance(widget, ttk.Combobox) and str(widget.cget("textvariable")) == str(self.boot_version):
                        widget.configure(state="disabled")
        self.tabs.bind("<<NotebookTabChanged>>", self.tab_changed)

    def tab_changed(self, event=None):
        if self.tabs.tab(self.tabs.select(), "text") == "Files and Clipboard":
            self.link.send("files")

    def select_file(self, event=None):
        self.files.selection_clear(0,"end")
        for index in self.file_view.curselection():
            self.files.selection_set(index)

    def on_activity(self, event):
        if event.topic in ("device.metrics", "task.progress", "transfer.progress"):
            return
        label = time.strftime("%H:%M:%S",time.localtime(event.time))
        self.activity.insert(0, f"{label}  {event.topic}  {event.payload}")
        if self.activity.size() > 200:
            self.activity.delete(200,"end")

    def open_compute(self):
        from compute_ui import ComputePanel
        if self.compute_panel is None:
            self.compute_panel = ComputePanel(self.root)
        self.tabs.select(self.sections["Compute"])

    def select_profile(self, event=None):
        try:
            set_profile(self.boot_version.get())
            self.notice.configure(text="Next boot uses NODAL OS " + self.boot_version.get())
        except OSError as error:
            self.notice.configure(text=str(error))

    def open_log(self):
        import os
        log = ROOT / "logs" / "boot.log"
        if log.exists():
            os.startfile(log)
        else:
            self.notice.configure(text="Boot log is empty")

    def monitor_manager(self):
        now = time.monotonic()
        while not self.manager_events.empty():
            status = self.manager_events.get_nowait()
            if status != self.manager_status.get():
                self.manager_status.set(status)
                self.core.publish("service", {"name": "Device manager", "state": status})
        if now - self.last_service_check < 10:
            return
        self.last_service_check = now
        def check():
            try:
                if self.manager_process is None or self.manager_process.poll() is not None:
                    self.manager_process = subprocess.Popen([sys.executable, "-I", "-B", str(APP/"host.py"), "--managed"],
                                                        cwd=ROOT, creationflags=subprocess.CREATE_NO_WINDOW)
                self.manager_events.put("Device manager running (local)")
            except OSError as exc:
                self.manager_events.put("Device manager unavailable: " + type(exc).__name__)
        threading.Thread(target=check,daemon=True).start()

    def monitor_boot(self):
        if not BOOT_NETWORK.exists():
            self.boot_status.set("Boot engine • disabled")
            return
        try:
            data = json.loads(STATUS.read_text())
            if time.time() - data["updated"] < 9:
                self.boot_status.set(f"Boot engine   •   {data['state']}   •   {data['address']}:{data['port']}")
                return
        except (OSError, KeyError, ValueError):
            pass
        self.boot_status.set("Boot engine   •   Starting")
        if self.boot_process is None or self.boot_process.poll() is not None:
            self.boot_process = subprocess.Popen([sys.executable, "-I", "-B", str(APP / "host.py"), "--boot-engine"],
                                                cwd=ROOT, creationflags=subprocess.CREATE_NO_WINDOW)

    def save_position(self, event=None):
        self.release()
        self.armed = False
        SETTINGS.write_text(json.dumps({"position": self.position.get(), "alignment": self.alignment.get()}))

    def clip_changed(self):
        if not PEER.exists():
            self.clip.set(False)
            self.notice.configure(text="Configure a v10 peer in Settings first.")
        self.link.sync_enabled = self.clip.get()

    def reverse_input(self):
        from tkinter import messagebox
        from reverse_host import Reverse
        if self.reverse:
            self.reverse.cancel()
            return
        if not self.emergency.registered or not self.link.online:
            self.notice.configure(text="Connect HP and enable emergency release first")
            return
        probe = Channel()
        try:
            probe.connect()
            probe.request("reverse-status")
        except (ValueError, OSError):
            self.notice.configure(text="HP → Acer control requires the v10 agent")
            return
        finally:
            probe.close()
        if not messagebox.askyesno("HP controls Acer", "Allow HP keyboard and mouse control? "
                                   "Press F12 on HP or Ctrl+Alt+F12 on Acer to stop.", parent=self.root):
            return
        self.control.set(False)
        self.release()
        self.reverse = Reverse(self.link.events)
        threading.Thread(target=self.reverse.run, daemon=True).start()

    def control_changed(self):
        if not PEER.exists():
            self.control.set(False)
        if self.reverse:
            self.reverse.cancel()
        self.armed = False
        if self.control.get() and not self.emergency.registered:
            self.control.set(False)
            self.notice.configure(text="Ctrl+Alt+F12 unavailable. Input sharing is disabled.")
        if not self.control.get():
            self.release()

    def video_changed(self):
        if not PEER.exists():
            self.stream.set(False)
        if self.stream.get():
            self.video.enabled.set()
        else:
            self.video.enabled.clear()
            self.preview.configure(image="", text="Screen streaming is off")
            self.preview.image = None

    def drop(self, event):
        for path in self.root.tk.splitlist(event.data):
            self.link.send("upload", path=path)
        return "copy"

    def choose(self):
        if not self.link.online:
            self.notice.configure(text='Connect a verified peer first.')
            return
        for path in filedialog.askopenfilenames(parent=self.root):
            self.link.send("upload", path=path)

    def download(self, event=None):
        selection = self.files.curselection()
        if not selection:
            return
        name = self.files.get(selection[0])
        path = filedialog.asksaveasfilename(parent=self.root, initialfile=name)
        if path:
            self.link.send("download", path=path, name=name)

    def map_edge(self, coordinate, source, target):
        # Align the shared part of the two screen edges without stretching it.
        shift = {"Start": 0, "Center": (target - source) // 2, "End": target - source}[self.alignment.get()]
        return coordinate + shift

    def edge(self, x, y):
        width, height = self.window_size
        side = self.position.get()
        horizontal = side in ("Left", "Right")
        point = self.map_edge(y, height, self.remote_size[1]) if horizontal else self.map_edge(x, width, self.remote_size[0])
        limit = self.remote_size[1] if horizontal else self.remote_size[0]
        return 0 <= point < limit and {"Left": x <= 0, "Right": x >= width - 1,
                "Above": y <= 0, "Below": y >= height - 1}[side]

    def enter(self, x, y):
        width, height = self.window_size
        remote_w, remote_h = self.remote_size
        self.cursor = [self.map_edge(x, width, remote_w), self.map_edge(y, height, remote_h)]
        side = self.position.get()
        if side in ("Left", "Right"):
            self.cursor[0] = remote_w - 2 if side == "Left" else 1
        else:
            self.cursor[1] = remote_h - 2 if side == "Above" else 1
        self.remote = tk.Toplevel(self.root)
        self.remote.title("NODAL • HP input • F12 to return")
        self.remote.attributes("-topmost", True)
        self.remote.geometry(f"{width}x{height}+0+0")
        self.remote.overrideredirect(True)
        self.remote.configure(bg="#101b26", cursor="none")
        self.remote.attributes("-alpha", 0.16)
        self.remote.bind("<KeyPress>", self.key)
        self.remote.bind("<KeyRelease>", self.key)
        self.remote.bind("<Motion>", self.move)
        self.remote.bind("<ButtonPress>", self.button)
        self.remote.bind("<ButtonRelease>", self.button)
        self.remote.bind("<MouseWheel>", self.scroll)
        self.remote.bind("<FocusOut>", self.release)
        self.remote.bind("<Escape>", self.release)
        self.remote.bind("<Control-Alt-F12>", self.release)
        self.remote.bind("<F12>", self.release)
        self.remote.update_idletasks()
        self.remote.focus_force()
        self.center = width // 2, height // 2
        win32api.SetCursorPos(self.center)
        self.link.send("input", event="move", x=self.cursor[0], y=self.cursor[1])

    def move(self, event):
        if self.remote is None:
            return
        dx, dy = event.x_root - self.center[0], event.y_root - self.center[1]
        if not dx and not dy:
            return
        x, y = self.cursor[0] + dx, self.cursor[1] + dy
        width, height = self.remote_size
        if {"Left": x >= width, "Right": x < 0, "Above": y >= height, "Below": y < 0}[self.position.get()]:
            self.release()
            return
        self.cursor = [min(width-1, max(0, x)), min(height-1, max(0, y))]
        self.link.send("input", event="move", x=self.cursor[0], y=self.cursor[1])
        win32api.SetCursorPos(self.center)

    def key(self, event):
        if event.keysym in ("F12", "Escape"):
            self.release()
            return "break"
        if self.remote:
            self.link.send("input", event="press" if event.type == tk.EventType.KeyPress else "release",
                           key=event.keysym)
        return "break"

    def button(self, event):
        if self.remote and event.num in (1, 2, 3):
            self.link.send("input", event="down" if event.type == tk.EventType.ButtonPress else "up",
                           button=event.num)

    def scroll(self, event):
        if self.remote:
            button = 4 if event.delta > 0 else 5
            self.link.send("input", event="down", button=button)
            self.link.send("input", event="up", button=button)

    def release(self, event=None):
        if self.remote:
            window, self.remote = self.remote, None
            self.link.send("input", event="release-all")
            window.destroy()
            self.armed = False
            w, h = self.window_size
            rw, rh = self.remote_size
            x = min(w - 1, max(0, self.map_edge(self.cursor[0], rw, w)))
            y = min(h - 1, max(0, self.map_edge(self.cursor[1], rh, h)))
            side = self.position.get()
            if side in ("Left", "Right"):
                x = 12 if side == "Left" else w - 13
            else:
                y = 12 if side == "Above" else h - 13
            try:
                win32api.SetCursorPos((x, y))
            except pywintypes.error:
                self.control.set(False)
        return "break"

    def tick(self):
        if self.waiting_for_hotkey and self.emergency.registered:
            self.waiting_for_hotkey = False
            self.notice.configure(text="Ctrl+Alt+F12 is ready. Drop files onto the HP file list to send them.")
        if self.emergency.release.is_set():
            self.emergency.release.clear()
            if self.reverse:
                self.reverse.cancel()
            self.assistant.cancel()
            self.link.cancel_transfer()
            self.control.set(False)
            self.release()
        while not self.link.events.empty():
            kind, data = self.link.events.get_nowait()
            if kind == "reverse-end":
                self.reverse = None
            elif kind == "device":
                self.device_name = data["hostname"]
            elif kind == "health":
                health, latency = data
                self.core.device("HP", Device(self.device_name.split("   •")[0], True, health["cpu"],
                    health["ram"], round(latency,2), health.get("boot_id"), health.get("disk_free"),
                    health["width"], health["height"]))
                self.remote_size = health["width"], health["height"]
                if "disk_free" in health:
                    self.device_name = self.device_name.split("   •")[0] + f"   •   Free {health['disk_free']/2**30:.1f} GiB"
                self.device.configure(text=f"{self.device_name}   •   Connected   •   CPU {health['cpu']}%   •   RAM {health['ram']}%")
                power = health.get("battery")
                battery = f"  •  Battery {power['percent']}% {power['status']}" if power else ""
                self.status.configure(text=f"Ethernet    {latency:.1f} ms    {self.video.stats if self.stream.get() else ''}{battery}")
            elif kind == "progress":
                name, done, size = data
                self.core.publish("transfer.progress", {"bytes":done, "total":size})
                self.notice.configure(text=f"{name}   •   {done / max(size, 1):.0%}   •   {done / 1048576:.1f} / {size / 1048576:.1f} MiB")
            elif kind == "offline":
                self.core.device("HP", Device("HP", False))
                if self.reverse:
                    self.reverse.cancel()
                self.control.set(False)
                self.release()
                self.device.configure(text="HP disconnected • reconnecting")
                self.status.configure(text="")
            elif kind == "files":
                self.core.files = tuple(data)
                self.core.publish("files.changed", {"count":len(data)})
                selected = self.files.curselection()
                name_before = self.files.get(selected[0]) if selected else None
                self.files.delete(0, "end")
                self.file_view.delete(0, "end")
                for index, name in enumerate(data):
                    self.files.insert("end", name)
                    self.file_view.insert("end", name)
                    if name == name_before:
                        self.files.selection_set(index)
                        self.file_view.selection_set(index)
            else:
                self.notice.configure(text=data)
                self.core.publish("transfer.state", {"state":"Verified" if "verified" in str(data).lower()
                                          else "Cancelled" if "cancel" in str(data).lower() else "Notice"})
        self.file_status.configure(text=self.notice.cget("text"))
        self.core.tick()
        now = time.monotonic()
        if now - self.last_update >= 1:
            self.local.configure(text=f"{socket.gethostname()}   •   Windows Host   •   CPU {psutil.cpu_percent()}%   •   RAM {psutil.virtual_memory().percent}%")
            self.monitor_boot()
            if PEER.exists():
                self.monitor_manager()
            self.core.device("Acer", Device(socket.gethostname(), True, psutil.cpu_percent(),
                psutil.virtual_memory().percent, width=self.window_size[0], height=self.window_size[1]))
            hp = self.core.devices["HP"]
            self.device_info.configure(text="\n".join((self.local.cget("text"), self.device.cget("text"),
                self.status.cget("text"), self.boot_status.get(), "HP boot ID " + (hp.boot_id or "Unavailable"))))
            self.last_update = now
        channel = self.link.channel
        process, started = channel.process, channel.started
        if process and started and now - started > 8:
            process.kill()
        if self.remote and now - self.link.last_seen > 1.5:
            self.control.set(False)
            self.release()
        if self.control.get() and self.link.online and not self.remote and not self.reverse:
            try:
                x, y = win32api.GetCursorPos()
            except pywintypes.error:
                self.control.set(False)
                self.armed = False
                self.notice.configure(text="Cursor unavailable. Enable Share input after unlocking Windows.")
                self.tick_job = self.root.after(20, self.tick)
                return
            if not self.edge(x, y):
                self.armed = True
            elif self.armed and now - self.link.last_seen < 1:
                self.enter(x, y)
        if self.stream.get() and not self.video.frames.empty():
            frame = self.video.frames.get_nowait()
            frame.thumbnail((max(1, self.preview.winfo_width()), max(1, self.preview.winfo_height())))
            self.preview.image = ImageTk.PhotoImage(frame)
            self.preview.configure(image=self.preview.image, text="")
        self.tick_job = self.root.after(20, self.tick)

    def close(self):
        if self.compute_panel is not None:
            for job in self.compute_panel.scheduler.jobs.values():
                if not job.done.is_set():
                    job.cancel()
        self.link_panel.link.close()
        self.root.after_cancel(self.tick_job)
        self.release()
        if self.reverse:
            self.reverse.cancel()
        self.link.stop.set()
        self.link.cancel_transfer()
        if self.link.channel.process and self.link.channel.process.poll() is None:
            self.link.channel.process.kill()
        self.video.stop.set()
        self.video.enabled.set()
        self.assistant.quit.set()
        self.assistant.cancel()
        self.emergency.stop.set()
        self.core.publish("service", {"name":"Workspace", "state":"Closed"})
        for process in (self.manager_process, self.boot_process):
            if process and process.poll() is None:
                process.terminate()
        self.root.destroy()


if __name__ == "__main__":
    dashboard = Dashboard()
    dashboard.root.mainloop()
