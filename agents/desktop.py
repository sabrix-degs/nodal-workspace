"""X11 workspace operations for the SSH-only NODAL Agent."""
import base64
import io
import os
from pathlib import Path
import shutil
import subprocess
import time

from PIL import Image
from Xlib import X, XK, display
from Xlib.ext import xtest

MAX_CLIP = 6 * 1024 * 1024
MAX_PIXELS = 12_000_000


class Desktop:
    def __init__(self):
        self.display = display.Display()
        self.screen = self.display.screen()
        self.root = self.screen.root
        self.width = self.screen.width_in_pixels
        self.height = self.screen.height_in_pixels
        self.keys = set()
        self.buttons = set()
        self.clipboard = self.display.intern_atom("CLIPBOARD")
        self.revision = 0
        self.display.xfixes_query_version()
        self.display.xfixes_select_selection_input(self.root, self.clipboard, 7)
        self.display.sync()
        self.xclip = shutil.which("xclip") or str(Path.home() / ".local/nodal/usr/bin/xclip")
        self.cpu = self.cpu_counters()

    def cpu_counters(self):
        with open("/proc/stat") as stats:
            values = [int(n) for n in stats.readline().split()[1:9]]
        return sum(values), values[3] + values[4]

    def health(self):
        total, idle = self.cpu_counters()
        delta = total - self.cpu[0]
        usage = 100 * (1 - (idle - self.cpu[1]) / delta) if delta else 0
        self.cpu = total, idle
        with open("/proc/meminfo") as stats:
            memory = {line.split(":")[0]: int(line.split()[1]) for line in stats}
        with open("/proc/self/status") as stats:
            rss = next(int(line.split()[1]) for line in stats if line.startswith("VmRSS:"))
        return {"width": self.width, "height": self.height,
                "cpu": round(usage, 1), "ram": round(100 * (1 - memory["MemAvailable"] / memory["MemTotal"]), 1),
                "rss_kib": rss, "revision": self.clip_revision(),
                "available_kib": memory["MemAvailable"], "disk_free": shutil.disk_usage(Path.home()).free,
                "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                "battery": self.battery()}

    @staticmethod
    def battery():
        battery = Path("/sys/class/power_supply/BAT0")
        if not battery.exists():
            return None
        return {"percent": int((battery / "capacity").read_text()),
                "status": (battery / "status").read_text().strip()}

    def clip_revision(self):
        while self.display.pending_events():
            self.display.next_event()
            self.revision += 1
        return self.revision

    def clip_command(self, target, mode):
        return [self.xclip, "-selection", "clipboard", "-target", target, mode]

    def read_clip(self):
        if not self.display.get_selection_owner(self.clipboard):
            return {"kind": "empty"}
        targets = subprocess.check_output(self.clip_command("TARGETS", "-out"), timeout=2,
                                          stderr=subprocess.DEVNULL).splitlines()
        if b"image/png" in targets:
            kind, target = "image", "image/png"
        elif b"UTF8_STRING" in targets:
            kind, target = "text", "UTF8_STRING"
        else:
            return {"kind": "unsupported"}
        raw = subprocess.check_output(self.clip_command(target, "-out"), timeout=3,
                                      stderr=subprocess.DEVNULL)
        if len(raw) > MAX_CLIP:
            raise ValueError("Clipboard exceeds 6 MiB")
        return {"kind": kind, "data": base64.b64encode(raw).decode("ascii")}

    def write_clip(self, request):
        kind = request["kind"]
        if kind not in ("text", "image"):
            raise ValueError("Unsupported clipboard type")
        data = base64.b64decode(request["data"], validate=True)
        if len(data) > MAX_CLIP:
            raise ValueError("Clipboard exceeds 6 MiB")
        if kind == "image":
            with Image.open(io.BytesIO(data), formats=["PNG"]) as image:
                if image.width * image.height > MAX_PIXELS:
                    raise ValueError("Image too large")
                image.verify()
        else:
            data.decode("utf-8")
        target = "image/png" if kind == "image" else "UTF8_STRING"
        subprocess.run(self.clip_command(target, "-in"), input=data, timeout=3, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.display.sync()
        return {"revision": self.clip_revision()}

    def frame(self, request):
        started = time.monotonic()
        raw = self.root.get_image(0, 0, self.width, self.height, X.ZPixmap, 0xffffffff)
        image = Image.frombytes("RGB", (self.width, self.height), raw.data, "raw", "BGRX")
        width = min(1920, max(320, int(request.get("width", 960))))
        quality = min(88, max(40, int(request.get("quality", 72))))
        image.thumbnail((width, round(width * self.height / self.width)), Image.Resampling.BILINEAR)
        output = io.BytesIO()
        image.save(output, "JPEG", quality=quality, optimize=False)
        return {"jpeg": base64.b64encode(output.getvalue()).decode("ascii"),
                "capture_ms": round((time.monotonic() - started) * 1000, 1)}

    def input(self, request):
        event = request["event"]
        if event == "move":
            x = min(self.width - 1, max(0, int(request["x"])))
            y = min(self.height - 1, max(0, int(request["y"])))
            xtest.fake_input(self.display, X.MotionNotify, x=x, y=y)
        elif event in ("press", "release"):
            symbol = XK.string_to_keysym(request["key"])
            if not symbol and len(request["key"]) == 1:
                symbol = ord(request["key"])
            key = self.display.keysym_to_keycode(symbol)
            if not key:
                return {"accepted": False}
            if event == "press":
                self.keys.add(key)
                xtest.fake_input(self.display, X.KeyPress, key)
            elif key in self.keys:
                self.keys.remove(key)
                xtest.fake_input(self.display, X.KeyRelease, key)
        elif event in ("down", "up"):
            button = int(request["button"])
            if button not in (1, 2, 3, 4, 5, 6, 7):
                raise ValueError("Invalid button")
            if event == "down":
                self.buttons.add(button)
                xtest.fake_input(self.display, X.ButtonPress, button)
            elif button in self.buttons:
                self.buttons.remove(button)
                xtest.fake_input(self.display, X.ButtonRelease, button)
        elif event == "release-all":
            self.release()
        else:
            raise ValueError("Unsupported event")
        self.display.sync()
        return {"accepted": True}

    def release(self):
        for key in self.keys:
            xtest.fake_input(self.display, X.KeyRelease, key)
        for button in self.buttons:
            xtest.fake_input(self.display, X.ButtonRelease, button)
        self.keys.clear()
        self.buttons.clear()
        self.display.sync()

    def handle(self, request):
        action = request["action"]
        if action == "health":
            return self.health()
        if action == "frame":
            return self.frame(request)
        if action == "clip-read":
            return self.read_clip()
        if action == "clip-write":
            return self.write_clip(request)
        if action == "input":
            return self.input(request)
        raise ValueError("Unsupported workspace request")
