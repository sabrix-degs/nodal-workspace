"""NODAL Workspace assistant. Only explicit user input reaches the planner."""
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import queue
import re
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox
import uuid

import psutil
import win32gui
from PIL import Image
from workspace_link import Channel, read_clipboard, clip_digest, write_clipboard
from transfer import upload
from compute import make_units
import workspace_context as ctx
import hashlib

from installation import ROOT, APP, PEER
CONFIG = ROOT / "config" / "intelligence.json"
LOG = ROOT / "logs" / "intelligence.jsonl"
KEYS = {"Ctrl+Alt+Space": 32, "Ctrl+Alt+F8": 119, "Ctrl+Alt+F9": 120}
COMMANDS = {
    "chrome_hp": r"open chrome on (?:my |the )?hp",
    "chrome_acer": r"open chrome on (?:my |the )?acer",
    "copy": r"copy (?:my )?(?:current )?clipboard to (?:the )?(?:other laptop|hp)",
    "copy_back": r"copy (?:the )?hp clipboard to (?:the )?acer",
    "transfer": r"transfer (?:this |the )?selected image to (?:the )?hp",
    "open": r"open (?:the )?transferred image",
    "monitor": r"show (?:me )?(?:the )?resource utilization of both computers",
    "process": r"process (?:these |the )?images using (?:the )?most efficient available hardware",
    "cancel": r"cancel (?:the )?current compute job",
    "active": r"show active applications",
    "gpu_hp": r"(?:process|encode|transcode|convert) (?:this|the selected|the) (?:hp|remote) (?:video|clip) (?:on|using|with) (?:the )?(?:acer|gpu|acer gpu)",
}
COMMANDS.update(ctx.EXTRA)
DOCUMENT = re.compile(r"create (?:a )?text document on (?:my |the )?hp(?: and write)?[ :]+(.+)", re.I | re.S)


def plan(text, model=None):
    text = ctx.normalize(text)
    if not text or len(text) > 8000:
        raise ValueError("Enter a short command")
    text = re.sub(r"(?i)\b(?:H\.?\s*P\.?|H P)\b", "HP", text)
    document = DOCUMENT.fullmatch(text)
    if document:
        content = document[1]
        if content.lower().rstrip(".") in ("my dictated content", "my text"):
            raise ValueError("Say the document content after ‘and write’")
        return ["document"], content
    words = text.lower().rstrip(".!?").replace(",", " ").split()
    if words[0] in ("show", "check", "tell") and set(words) <= {
            "show", "check", "tell", "me", "the", "cpu", "memory", "ram", "resource", "system",
            "device", "computer", "laptop", "usage", "and", "utilization", "of", "both", "on",
            "my", "computers", "laptops", "devices", "status", "stats", "load", "performance"}:
        if set(words) & {"cpu","memory","ram","resource","usage","status","stats","load","performance"}:
            return ["monitor"], None
    actions = []
    for part in re.split(r"\s+(?:and then|then|and)\s+", text.lower().rstrip(".!?")):
        match = next((name for name, pattern in COMMANDS.items() if re.fullmatch(pattern, part)), None)
        if not match:
            if not model:
                raise ValueError("Command unavailable. Try ‘Show me the resource utilization of both computers’")
            actions = model(text)
            break
        actions.append(match)
    if type(actions) is not list or not 1 <= len(actions) <= 4 or any(
            type(a) is not str or a not in COMMANDS for a in actions):
        raise ValueError("Invalid action plan")
    if len(actions) != len(set(actions)):
        raise ValueError("Repeated steps need separate commands")
    if "cancel" in actions and actions != ["cancel"]:
        raise ValueError("Cancel must be a separate command")
    return actions, None


def selected_images(hwnd):
    import win32com.client
    for window in win32com.client.Dispatch("Shell.Application").Windows():
        if int(window.HWND) != hwnd:
            continue
        files = []
        for item in window.Document.SelectedItems():
            path = Path(item.Path)
            if str(path).startswith(("\\\\", "//")) or not path.is_file() or path.suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp"):
                raise ValueError("Select only local images")
            if str(path).startswith("\\\\") or path.is_symlink():
                raise ValueError("Select local files")
            with Image.open(path, formats=["JPEG", "PNG", "WEBP"]) as image:
                if image.width * image.height > 12000000:
                    raise ValueError("Image too large")
                image.verify()
            files.append(path)
        if files:
            return files
    raise ValueError("Select images in File Explorer and use push-to-talk")


def local_plan(text):
    from gpt4all import GPT4All
    model = ROOT / "models" / "qwen.gguf"
    if not model.exists() or psutil.virtual_memory().available < 3 * 2**30:
        raise ValueError("Local model unavailable or memory busy")
    labels = {"chrome_hp":"launch HP Chrome", "chrome_acer":"launch Acer Chrome", "copy":"send clipboard to HP",
              "copy_back":"send clipboard to Acer", "transfer":"send selected picture to HP",
              "open":"open last transferred picture", "monitor":"CPU RAM usage on both devices",
              "active":"show current apps", "process":"process selected images", "cancel":"stop running compute"}
    prompt = "Return only a JSON array of action names or [] if unsupported. " + json.dumps(labels)
    prompt += "\nExample: How busy are both computers? [\"monitor\"]"
    with GPT4All(model.name, model_path=model.parent, allow_download=False, device="cpu",
                 n_threads=4, n_ctx=1024) as engine:
        prompt = "<|im_start|>system\n" + prompt + "<|im_end|>\n<|im_start|>user\n" + text[:512] + "<|im_end|>\n<|im_start|>assistant\n"
        answer = engine.generate(prompt, max_tokens=32, temp=0, callback=lambda token, chunk: "]" not in chunk)
    return json.loads(answer.strip())


def transcribe(audio, language="English"):
    from faster_whisper import WhisperModel
    if psutil.virtual_memory().available < 1536 * 2**20:
        raise ValueError("Memory busy. Wait for background tasks or use text input.")
    model = "whisper" if language == "English" else "multilingual"
    engine = WhisperModel(str(ROOT / "models" / model), device="cpu", compute_type="int8",
                          cpu_threads=2, local_files_only=True)
    lang = {"English": "en", "Hinglish": None}[language]
    hint = None if language == "English" else "लैपटॉप, स्थिति, स्टेटस, कंप्यूटर, एचपी, क्रोम, Chrome, HP, laptop, status."

    segments, _ = engine.transcribe(audio, language=lang, beam_size=1, condition_on_previous_text=False,
                                    initial_prompt=hint)
    return " ".join(segment.text for segment in segments).strip()


class Tools:
    def __init__(self, scheduler, hwnd):
        self.scheduler = scheduler
        self.hwnd = hwnd
        self.last_image = None
        self.context = ctx.Context()
        self.hp_video = None
        self.progress = lambda text: None
        self.stop = threading.Event()
        self.channel = None
        self.job = None

    def cancel(self):
        self.stop.set()
        if self.channel and self.channel.process:
            self.channel.process.kill()
        if self.job and not self.job.done.is_set():
            self.job.cancel()

    def check(self):
        if self.stop.is_set():
            raise InterruptedError("Cancelled")

    def run(self, actions, content=None, files=()):
        output = []
        channel = Channel()
        self.channel = channel
        try:
            self.check()
            if any(action in ("chrome_hp", "open", "active") for action in actions):
                channel.connect()
                try:
                    channel.request("ai-active")
                except ValueError as exc:
                    if "Unsupported workspace request" in str(exc):
                        raise ValueError("HP needs the v9 agent for application actions. No steps started.") from exc
                    raise
            for index, action in enumerate(actions, 1):
                self.check()
                target = "Acer" if action in ("chrome_acer","current","clipboard","selection") else "HP"
                if action in ("monitor","devices","active"):
                    target = "Acer + HP"
                if action in ("process","render","video","cancel"):
                    target = "Compute"
                if output:
                    self.progress("Completed: " + output[-1])
                self.progress(f"{index}/{len(actions)}  {target}  {action}")
                if action in ("transfer", "process") and not files:
                    raise ValueError("Select images first")
                if action in ("process", "render", "video"):
                    if action == "render":
                        if len(files) != 1 or files[0].suffix.lower() != ".blend":
                            raise ValueError("Select one trusted Blender project")
                        units = [{"kind": "blender", "path": str(files[0])}]
                        route = "Acer"
                    else:
                        if action == "process" and any(f.suffix.lower() not in ctx.IMAGE_TYPES for f in files):
                            raise ValueError("Select PNG, JPEG or WebP images")
                        units = make_units("image" if action == "process" else "ffmpeg", files)
                        route = "Auto"
                    self.job = self.scheduler.submit(units, route)
                    self.context.last_job = self.job.id
                    while not self.job.done.wait(.25):
                        self.check()
                        self.progress(f"{index}/{len(actions)}  {self.job.plan}  {self.job.completed}/{self.job.total}")
                    self.check()
                    if self.job.status != "Complete":
                        raise RuntimeError(self.job.error or self.job.status)
                    self.context.remember(files)
                    output.append(f"{self.job.plan} finished {self.job.id} in {self.job.seconds:.2f}s")
                    continue
                if action == "gpu_hp":
                    import gpu_exchange
                    if not self.hp_video:
                        raise ValueError("Select a video in HP Shared")
                    name, data = gpu_exchange.prepare(self.hp_video)
                    result = gpu_exchange.execute(self.scheduler, name, data, self.progress, self.check)
                    self.context.last_job = result["job"]
                    output.append("HP verified " + result["name"])
                    continue
                if action == "current":
                    output.append("Acer: " + ctx.application(self.context.hwnd))
                    continue
                if action == "selection":
                    output.append(f"{len(files)} selected: " + ", ".join(f.name for f in files[:4]))
                    continue
                if action == "clipboard":
                    output.append("Acer clipboard: " + ctx.clipboard_type())
                    continue
                if action == "cancel":
                    job = next((j for j in self.scheduler.jobs.values() if j.status == "Running"), None)
                    if not job:
                        raise ValueError("No running job")
                    job.cancel()
                    output.append("Cancellation requested")
                    continue
                if action == "chrome_acer":
                    import subprocess
                    path = Path(os.environ["ProgramFiles"]) / "Google/Chrome/Application/chrome.exe"
                    subprocess.Popen([str(path), "--new-window", "about:blank"])
                    output.append("Chrome on Acer")
                    continue
                if not PEER.exists() and action in ("monitor", "devices"):
                    output.append(f"Local CPU {psutil.cpu_percent(interval=0.25)}% RAM {psutil.virtual_memory().percent}% • no peer configured")
                    continue
                if not channel.process:
                    channel.connect()
                if action == "devices":
                    channel.request("health")
                    output.append("Acer online • HP connected over verified SSH")
                elif action == "chrome_hp":
                    channel.request("ai-chrome")
                    output.append("Chrome on HP")
                elif action == "active":
                    hwnd = self.context.hwnd or win32gui.GetForegroundWindow()
                    output.append("Acer " + win32gui.GetClassName(hwnd) + " • HP " +
                                  str(channel.request("ai-active")["application"]))
                elif action == "monitor":
                    channel.request("health")
                    cpu = psutil.cpu_percent(interval=0.25)
                    hp = channel.request("health")
                    output.append(f"Acer CPU {cpu}% RAM {psutil.virtual_memory().percent}%\n"
                                  f"HP CPU {hp['cpu']}% RAM {hp['ram']}%")
                elif action in ("copy", "copy_back"):
                    payload = read_clipboard() if action == "copy" else channel.request("clip-read")
                    if not payload or payload["kind"] not in ("image", "text"):
                        raise ValueError("No supported clipboard data")
                    digest = clip_digest(payload)
                    self.check()
                    if action == "copy":
                        channel.request("clip-write", **payload)
                        received = channel.request("clip-read")
                    else:
                        write_clipboard(self.hwnd, payload)
                        received = read_clipboard()
                    if clip_digest(received) != digest:
                        raise ValueError("Clipboard changed during copy")
                    output.append("Clipboard verified")
                elif action == "document":
                    name = "NODAL-" + uuid.uuid4().hex[:10] + ".txt"
                    import base64
                    raw = content.encode("utf-8")
                    if not 0 < len(raw) <= 65536:
                        raise ValueError("Document must be 1–65536 bytes")
                    digest = hashlib.sha256(raw).hexdigest()
                    result = channel.request("put", name=name, data=base64.b64encode(raw).decode(), sha256=digest)
                    if result["sha256"] != digest or channel.request("hash", name=name)["sha256"] != digest:
                        raise ValueError("Document verification failed")
                    self.context.last_transfer = name
                    output.append("HP Shared/" + name)
                elif action == "transfer":
                    for path in ctx.checked(files):
                        self.check()
                        def progress(offset, size):
                            self.check()
                            self.progress(f"{index}/{len(actions)}  HP  {path.name}  {offset}/{size} bytes")
                        upload(channel, path, progress)
                        self.context.last_transfer = path.name
                        self.last_image = path.name if path.suffix.lower() in ctx.IMAGE_TYPES else None
                        output.append("HP verified " + path.name)
                    self.context.remember(files)
                elif action == "open":
                    if not self.last_image or self.context.last_transfer != self.last_image or time.monotonic()-self.context.when > 900:
                        raise ValueError("No image transferred in this session")
                    channel.request("ai-open-image", name=self.last_image)
                    output.append("Opened on HP")
                else:
                    raise ValueError("Unsupported tool")
            return "\n".join(output)
        finally:
            channel.close()
            self.channel = None



class Assistant:
    def __init__(self, dashboard):
        self.dashboard = dashboard
        self.root = dashboard.root
        self.events = queue.Queue()
        self.quit = threading.Event()
        self.busy = False
        self.tools = None
        self.context = ctx.Context()
        self.steps = tk.StringVar()
        self.window = None
        self.allowed = set(COMMANDS) | {"document"}
        self.shortcut = tk.StringVar(value="Ctrl+Alt+Space")
        self.voice = tk.BooleanVar(value=True)
        self.status = tk.StringVar(value="Ready")
        if CONFIG.exists():
            settings = json.loads(CONFIG.read_text())
            self.shortcut.set(settings.get("shortcut", "Ctrl+Alt+Space"))
            self.voice.set(settings.get("voice", True))
            self.allowed.intersection_update(settings.get("allowed", self.allowed))
        if self.shortcut.get() not in KEYS:
            self.shortcut.set("Ctrl+Alt+Space")
        self.key = KEYS[self.shortcut.get()]
        self.mode = tk.StringVar(value="Hold" if not CONFIG.exists() else settings.get("mode", "Hold"))
        saved = settings.get("language", "English") if CONFIG.exists() else "English"
        self.language = tk.StringVar(value="English" if saved == "English" else "Hinglish")
        self.mic = tk.StringVar()
        self.mics = {}
        self.level = tk.DoubleVar()
        self.feedback = tk.StringVar()
        self.hotkey = tk.StringVar(value="Registering shortcut")
        self.recording = threading.Event()
        self.manual = False
        self.started = 0
        self.metrics = {}
        self.stage = "Ready"
        self.refresh_inputs()
        self.listener = threading.Thread(target=self.listen, daemon=True)
        self.listener.start()
        self.root.after(50, self.tick)

    def listen(self):
        try:
            self.hotkeys()
        except Exception as exc:
            self.events.put(("hotkey", "Shortcut failed: " + type(exc).__name__))

    def hotkeys(self):
        user = ctypes.windll.user32
        key = None
        registered = False
        msg = wintypes.MSG()
        try:
            while not self.quit.wait(0.025):
                if key != self.key or not registered:
                    if registered:
                        user.UnregisterHotKey(None, 73)
                    key = self.key
                    registered = user.RegisterHotKey(None, 73, 0x4003, key)
                    if not registered:
                        self.events.put(("hotkey", "Shortcut busy. Choose another or use Mic."))
                        self.quit.wait(1)
                        continue
                    self.events.put(("hotkey", "Shortcut registered"))
                if user.PeekMessageW(ctypes.byref(msg), None, 0x312, 0x312, 1) and msg.wParam == 73:
                    self.events.put(("record", (key, win32gui.GetForegroundWindow())))
        finally:
            if registered:
                user.UnregisterHotKey(None, 73)

    def refresh_inputs(self):
        try:
            from voice_io import microphones, default_mic
            self.mics = microphones()
            chosen = self.mic.get()
            if not chosen and CONFIG.exists():
                chosen = json.loads(CONFIG.read_text()).get("mic")
            self.mic.set(chosen if chosen in self.mics else default_mic(self.mics))
        except Exception as exc:
            self.feedback.set("Input discovery failed: " + str(exc)[:120])

    def save(self, event=None):
        self.key = KEYS[self.shortcut.get()]
        CONFIG.write_text(json.dumps({"shortcut": self.shortcut.get(), "voice": self.voice.get(), "allowed": sorted(self.allowed), "mic": self.mic.get(), "mode": self.mode.get(), "language": self.language.get()}))

    def show(self):
        if self.window:
            foreground = win32gui.GetForegroundWindow()
            if foreground and win32gui.GetClassName(foreground) not in ("TkTopLevel", "TkChild"):
                self.context.hwnd = foreground
            self.window.deiconify()
            self.window.lift()
            return
        self.context.hwnd = win32gui.GetForegroundWindow()
        self.window = tk.Toplevel(self.root)
        self.window.title("NODAL Intelligence")
        self.window.attributes("-topmost", True)
        self.window.protocol("WM_DELETE_WINDOW", self.hide)
        panel = ttk.Frame(self.window, padding=12)
        panel.pack(fill="both", expand=True)
        row = ttk.Frame(panel)
        row.pack(fill="x")
        mode = ttk.Combobox(row, textvariable=self.mode, values=("Hold", "Toggle"), width=8, state="readonly")
        mode.pack(side="left")
        mode.bind("<<ComboboxSelected>>", self.save)
        choice = ttk.Combobox(row, values=list(KEYS), textvariable=self.shortcut, state="readonly", width=16)
        choice.pack(side="left", padx=8)
        choice.bind("<<ComboboxSelected>>", self.save)
        ttk.Checkbutton(row, text="Speak results", variable=self.voice, command=self.save).pack(side="right")
        language = ttk.Combobox(panel, textvariable=self.language, values=("English", "Hinglish"),
                                width=12, state="readonly")
        language.pack(anchor="w")
        language.bind("<<ComboboxSelected>>", self.save)
        ttk.Label(panel, textvariable=self.hotkey).pack(anchor="w")
        inputs = ttk.Frame(panel)
        inputs.pack(fill="x")
        self.mic_button = ttk.Button(inputs, text="Mic", command=self.manual_mic)
        self.mic_button.pack(side="left")
        selector = ttk.Combobox(inputs, textvariable=self.mic, values=list(self.mics), width=45, state="readonly")
        selector.pack(side="left", fill="x", expand=True, padx=6)
        selector.bind("<<ComboboxSelected>>", self.save)
        ttk.Progressbar(panel, variable=self.level, maximum=100).pack(fill="x", pady=4)
        ttk.Label(panel, textvariable=self.feedback, wraplength=460).pack(anchor="w")
        ttk.Label(panel, textvariable=self.steps, wraplength=460).pack(anchor="w")
        ttk.Button(panel, text="Select files", command=self.pick).pack(anchor="w")
        self.entry = ttk.Entry(panel, width=60)
        self.entry.pack(fill="x", pady=8)
        self.entry.bind("<Return>", self.submit)
        ttk.Label(panel, textvariable=self.status, wraplength=440).pack(anchor="w")
        ttk.Button(panel, text="Run", command=self.submit).pack(side="left")
        ttk.Button(panel, text="Stop", command=self.cancel).pack(side="left", padx=5)
        ttk.Button(panel, text="History", command=self.history).pack(side="right")
        ttk.Button(panel, text="Permissions", command=self.permissions).pack(side="right", padx=5)
        self.window.bind("<Escape>", self.cancel)
        import cloud_plan
        if cloud_plan.endpoint():
            ttk.Button(panel, text="Cloud plan", command=self.cloud_request).pack(side="left")
        self.entry.focus_set()

    def pick(self):
        from tkinter import filedialog
        paths = filedialog.askopenfilenames(parent=self.window)
        if paths:
            self.context.picked = tuple(Path(p) for p in paths)
            self.feedback.set(f"{len(paths)} selected")

    def hide(self):
        if self.busy:
            self.cancel()
        self.window.withdraw()

    def manual_mic(self):
        if self.recording.is_set():
            self.recording.clear()
        elif not self.busy:
            self.start("", (None, win32gui.GetForegroundWindow()))

    def cloud_request(self):
        import cloud_plan
        text = self.entry.get().strip()
        if not text or len(text) > 512 or DOCUMENT.fullmatch(text):
            self.status.set("Cloud planning accepts only short commands")
            return
        if messagebox.askyesno("Send this command?", cloud_plan.endpoint() + "\n" + text,
                                parent=self.window):
            self.start(text, None, cloud=True)

    def permissions(self):
        dialog = tk.Toplevel(self.window or self.root)
        dialog.title("Allowed actions")
        options = {}
        for name in sorted(set(COMMANDS) | {"document"}):
            options[name] = tk.BooleanVar(value=name in self.allowed)
            ttk.Checkbutton(dialog, text=name.replace("_", " "), variable=options[name]).pack(anchor="w")
        def apply():
            self.allowed = {name for name, value in options.items() if value.get()}
            self.save()
            dialog.destroy()
        ttk.Button(dialog, text="Save", command=apply).pack()

    def history(self):
        if not self.window:
            self.show()
        if LOG.exists():
            entries = LOG.read_text(encoding="utf-8").splitlines()[-6:]
            self.status.set("\n".join(" · ".join(str(v) for v in json.loads(line).values()) for line in entries))

    def cancel(self, event=None):
        self.recording.clear()
        if self.tools:
            self.tools.cancel()
        self.status.set("Cancelled")
        self.feedback.set("")
        self.level.set(0)

    def submit(self, event=None):
        self.start(self.entry.get(), None)

    def start(self, text, record, cloud=False):
        if self.busy:
            return
        from compute_ui import ComputePanel
        if not self.dashboard.compute_panel:
            self.dashboard.compute_panel = ComputePanel(self.root)
        if not self.tools:
            self.tools = Tools(self.dashboard.compute_panel.scheduler, self.root.winfo_id())
        self.tools.context = self.context
        self.tools.hp_video = None
        if hasattr(self.dashboard, "files"):
            selection = self.dashboard.files.curselection()
            if selection:
                self.tools.hp_video = self.dashboard.files.get(selection[0])
        self.current_language = self.language.get()
        self.tools.progress = lambda value: self.events.put(("progress", value))
        self.steps.set("")
        if record and record[0] is not None:
            self.context.hwnd = record[1]
        self.tools.stop.clear()
        self.tools.job = None
        self.busy = True
        self.started = time.perf_counter()
        self.metrics = {}
        self.feedback.set("")
        self.heard = ""
        self.stage = "Listening" if record else "Thinking"
        self.status.set(self.stage)
        if record:
            self.manual = record[0] is None or self.mode.get() == "Toggle"
            self.device = self.mics.get(self.mic.get())
            self.recording.set()
            self.mic_button.configure(text="Finish")
        threading.Thread(target=self.work, args=(text, record, self.voice.get(), cloud), daemon=True).start()

    def record(self, key):
        from voice_io import capture
        if not self.device:
            raise ValueError("No microphone available. Check Windows privacy settings.")
        def held():
            return self.recording.is_set() and (self.manual or bool(ctypes.windll.user32.GetAsyncKeyState(key) & 0x8000))
        try:
            samples, peak = capture(self.device, held, self.tools.check, lambda value: self.events.put(("meter", value)))
        finally:
            self.recording.clear()
            self.events.put(("meter", 0))
        self.metrics.update(seconds=round(len(samples)/16000,2), peak=round(peak,4), input=self.device[0])
        self.events.put(("stage", "Transcribing"))
        started = time.perf_counter()
        text = transcribe(samples, self.current_language)
        self.metrics["whisper_s"] = round(time.perf_counter()-started,3)
        if not text:
            raise ValueError("No speech recognized. Please try again.")
        self.events.put(("transcript", text))
        return text

    def work(self, text, record, speak, cloud):
        initialized = False
        error = ""
        stage = "Listening" if record else "Thinking"
        actions = []
        outcome = "Failed"
        try:
            import pythoncom
            pythoncom.CoInitialize()
            initialized = True
            if record:
                text = self.record(record[0])
            stage = "Thinking"
            self.events.put(("stage", stage))
            self.tools.check()
            inferred = False
            try:
                if cloud:
                    raise ValueError("Cloud requested")
                actions, content = plan(text)
            except ValueError:
                if cloud:
                    import cloud_plan
                    actions, content = plan(text, lambda prompt: cloud_plan.classify(prompt, COMMANDS))
                else:
                    actions, content = plan(text, local_plan)
                inferred = True
            if not set(actions) <= self.allowed:
                raise PermissionError("Action disabled in Permissions")
            files = ()
            if set(actions) & {"process", "transfer", "render", "video", "selection"}:
                files = self.context.files(text)
            if "open" in actions and "transfer" in actions and (len(files) != 1 or files[0].suffix.lower() not in ctx.IMAGE_TYPES):
                raise ValueError("Select one supported image to transfer and open")
            if "open" in actions and "transfer" not in actions and (
                    not self.tools.last_image or self.context.last_transfer != self.tools.last_image or
                    time.monotonic() - self.context.when > 900):
                raise ValueError("No transferred image in this session")
            if "gpu_hp" in actions and not self.tools.hp_video:
                raise ValueError("Select a video in the Workspace HP shared files list")
            if inferred or set(actions) & {"transfer", "copy", "copy_back", "render", "open", "gpu_hp"}:
                self.tools.check()
                stage = "Awaiting permission"
                self.events.put(("stage", stage))
                decision = queue.Queue()
                detail = " → ".join(actions)
                if "gpu_hp" in actions:
                    detail += "\nHP Shared/" + self.tools.hp_video + " → Acer CUDA → HP Shared"
                if files:
                    detail += "\n" + "\n".join(str(path) for path in files)
                if "open" in actions and not files:
                    detail += "\nHP Shared/" + self.tools.last_image
                if "transfer" in actions:
                    detail += "\nCopy to HP Shared"
                self.events.put(("confirm", (decision, detail)))
                while decision.empty():
                    self.tools.check()
                    time.sleep(0.05)
                if not decision.get():
                    raise InterruptedError("Declined")
            self.tools.check()
            stage = "Executing"
            self.events.put(("stage", stage))
            result = self.tools.run(actions, content, files)
            outcome = "Complete"
            self.events.put(("result", result))
            if self.tools.job:
                self.metrics["job"] = self.tools.job.id
            stage = "Playback"
            if speak and not self.tools.stop.is_set():
                import win32com.client
                speaker = win32com.client.Dispatch("SAPI.SpVoice")
                speaker.Speak(result, 17)
                self.metrics["playback"] = "started"
                while not speaker.WaitUntilDone(100):
                    if self.tools.stop.is_set():
                        speaker.Speak("", 3)
                        break
                else:
                    self.metrics["playback"] = "finished"
        except Exception as exc:
            outcome = "Cancelled" if self.tools.stop.is_set() or isinstance(exc, InterruptedError) else "Failed"
            error = type(exc).__name__
            self.events.put(("error", str(exc)[:180]))
        finally:
            if initialized:
                pythoncom.CoUninitialize()
            self.recording.clear()
            if self.tools.stop.is_set():
                outcome = "Cancelled"
            entry = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "actions": ", ".join(actions),
                     "status": outcome, "stage": stage, "error": error, "elapsed": round(time.perf_counter()-self.started,3),
                     **self.metrics}
            try:
                with LOG.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(entry) + "\n")
            except OSError:
                self.events.put(("error", "Cannot write task history"))
            self.events.put(("done", outcome))

    def tick(self):
        while not self.events.empty():
            kind, value = self.events.get_nowait()
            if kind == "record":
                if self.recording.is_set() and self.manual:
                    self.recording.clear()
                elif not self.busy:
                    self.dashboard.release()
                    self.show()
                    self.start("", value)
            elif kind == "hotkey":
                self.hotkey.set(value)
            elif kind == "meter":
                self.level.set(value)
            elif kind == "transcript":
                self.heard = value[:150]
                self.feedback.set("Heard: " + self.heard)
            elif kind == "progress":
                if value.startswith("Completed:"):
                    self.feedback.set(value)
                else:
                    self.steps.set(value)
            elif kind == "stage":
                self.status.set(value)
                if hasattr(self.dashboard,"core"):
                    self.dashboard.core.post("assistant.state", {"state":value})
            elif kind in ("result", "error"):
                if kind == "error" and self.heard:
                    self.feedback.set("Heard: " + self.heard + "\n" + value)
                else:
                    self.feedback.set(value)
            elif kind == "confirm":
                decision, detail = value
                approved = not self.tools.stop.is_set() and messagebox.askyesno(
                    "Confirm action", "Run " + detail + "?", parent=self.window)
                decision.put(approved)
            elif kind == "done":
                self.busy = False
                self.status.set("Completed" if value == "Complete" else value)
                if hasattr(self.dashboard,"core"):
                    self.dashboard.core.post("assistant.state", {"state":self.status.get()})
                self.mic_button.configure(text="Mic")
                self.level.set(0)
        self.root.after(50, self.tick)

