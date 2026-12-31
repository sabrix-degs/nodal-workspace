from installation import ssh_args
"""Persistent SSH transport, Windows clipboard and connection health."""
import base64
import hashlib
import io
import json
from pathlib import Path
import queue
import subprocess
import threading
import time

from PIL import Image, ImageGrab
import psutil
import pywintypes
import win32clipboard as clipboard
import win32con
from agent_link import CONFIG
from transfer import upload, download

MAX_CLIP = 6 * 1024 * 1024
MAX_PIXELS = 12_000_000


class Channel:
    def __init__(self):
        self.process = None
        self.sent = self.received = 0
        self.last_ms = 0
        self.started = None

    def connect(self, service="nodal-workspace"):
        if service not in ("nodal-compute", "nodal-workspace"):
            raise ValueError("Unknown NODAL service")
        self.process = subprocess.Popen(ssh_args(service), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW)

    def request(self, action, **fields):
        payload = json.dumps(dict(action=action, **fields), separators=(",", ":")).encode() + b"\n"
        started = time.perf_counter()
        self.started = time.monotonic()
        try:
            self.process.stdin.write(payload)
            self.process.stdin.flush()
            raw = self.process.stdout.readline(12 * 1024 * 1024 + 1)
        except OSError as exc:
            raise ConnectionError("Agent connection interrupted") from exc
        if not raw or len(raw) > 12 * 1024 * 1024:
            raise ConnectionError("Agent connection closed")
        self.sent += len(payload)
        self.received += len(raw)
        self.started = None
        self.last_ms = (time.perf_counter() - started) * 1000
        reply = json.loads(raw)
        if "error" in reply:
            raise ValueError(reply["error"])
        return reply["result"]

    def close(self):
        process, self.process = self.process, None
        self.started = None
        if process:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=3)
            for pipe in (process.stdin, process.stdout):
                if pipe is None:
                    continue
                try:
                    pipe.close()
                except OSError:
                    pass


def clip_payload(kind, data):
    if len(data) > MAX_CLIP:
        raise ValueError("Clipboard exceeds 6 MiB")
    return {"kind": kind, "data": base64.b64encode(data).decode("ascii")}


def clip_digest(payload):
    data = base64.b64decode(payload["data"], validate=True)
    if len(data) > MAX_CLIP:
        raise ValueError("Clipboard exceeds 6 MiB")
    if payload["kind"] == "image":
        with Image.open(io.BytesIO(data), formats=["PNG"]) as image:
            if image.width * image.height > MAX_PIXELS:
                raise ValueError("Clipboard image too large")
            data = image.convert("RGB").tobytes()
    else:
        data = data.decode().replace("\r\n", "\n").encode()
    return payload["kind"], hashlib.sha256(data).digest()


def read_clipboard():
    clipboard.OpenClipboard()
    try:
        if clipboard.IsClipboardFormatAvailable(win32con.CF_HDROP):
            return None
        if clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
            text = clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
            return clip_payload("text", text.encode("utf-8"))
        if not any(clipboard.IsClipboardFormatAvailable(fmt) for fmt in
                   (win32con.CF_DIB, win32con.CF_DIBV5, win32con.CF_BITMAP)):
            return None
    finally:
        clipboard.CloseClipboard()
    image = ImageGrab.grabclipboard()
    if not isinstance(image, Image.Image) or image.width * image.height > MAX_PIXELS:
        return None
    output = io.BytesIO()
    image.convert("RGB").save(output, "PNG")
    return clip_payload("image", output.getvalue())


def write_clipboard(hwnd, payload):
    data = base64.b64decode(payload["data"], validate=True)
    if payload["kind"] == "image":
        with Image.open(io.BytesIO(data), formats=["PNG"]) as image:
            output = io.BytesIO()
            image.convert("RGB").save(output, "BMP")
        fmt, value = win32con.CF_DIB, output.getvalue()[14:]
    else:
        fmt, value = win32con.CF_UNICODETEXT, data.decode("utf-8").replace("\r\n", "\n").replace("\n", "\r\n")
    clipboard.OpenClipboard(hwnd)
    try:
        clipboard.EmptyClipboard()
        clipboard.SetClipboardData(fmt, value)
    finally:
        clipboard.CloseClipboard()


class ClipboardSync:
    def __init__(self, hwnd):
        self.hwnd = hwnd
        self.reset()

    def reset(self):
        self.local = self.remote = self.digest = None

    def poll(self, channel, revision):
        sequence = clipboard.GetClipboardSequenceNumber()
        if self.local is None:
            self.local, self.remote = sequence, revision
            return
        if sequence != self.local:
            payload = read_clipboard()
            if payload:
                digest = clip_digest(payload)
                if digest != self.digest:
                    channel.request("clip-write", **payload)
                    self.digest = digest
            self.local = sequence
        elif revision != self.remote:
            payload = channel.request("clip-read")
            if payload["kind"] in ("image", "text"):
                digest = clip_digest(payload)
                if digest != self.digest:
                    if clipboard.GetClipboardSequenceNumber() != sequence:
                        return
                    write_clipboard(self.hwnd, payload)
                    self.digest = digest
                    self.local = clipboard.GetClipboardSequenceNumber()
        self.remote = revision


class Workspace:
    def __init__(self, hwnd):
        self.channel = Channel()
        self.clip = ClipboardSync(hwnd)
        self.events = queue.Queue()
        self.commands = queue.Queue()
        self.stop = threading.Event()
        self.sync_enabled = True
        self.online = False
        self.last_seen = 0
        self.last_move = None
        self.move_lock = threading.Lock()
        self.worker = threading.Thread(target=self.run, daemon=True)
        self.transfers = queue.Queue()
        self.transfer_cancel = threading.Event()
        self.transfer_channel = None
        self.transfer_worker = threading.Thread(target=self.run_transfers, daemon=True)
        self.transfer_worker.start()

    def send(self, action, **fields):
        from installation import PEER
        if not PEER.exists():
            return
        if action in ("upload", "download"):
            self.transfers.put((action, fields))
            return
        if action == "input" and fields["event"] == "move":
            with self.move_lock:
                self.last_move = fields
        else:
            if action == "input" and fields["event"] == "release-all":
                with self.move_lock:
                    self.last_move = None
            self.commands.put((action, fields))

    def cancel_transfer(self):
        self.transfer_cancel.set()
        current = self.transfer_channel
        if current and current.process and current.process.poll() is None:
            current.process.kill()

    def run_transfers(self):
        while not self.stop.is_set():
            try:
                action, fields = self.transfers.get(timeout=0.25)
            except queue.Empty:
                continue
            self.transfer_cancel.clear()
            path = Path(fields["path"])
            last = 0
            def progress(offset, size):
                nonlocal last
                if self.stop.is_set() or self.transfer_cancel.is_set():
                    raise InterruptedError("Transfer cancelled")
                now = time.monotonic()
                if now - last >= 0.1 or offset == size:
                    self.events.put(("progress", (path.name, offset, size)))
                    last = now
            for attempt in range(6):
                channel = Channel()
                self.transfer_channel = channel
                try:
                    if self.transfer_cancel.is_set() or self.stop.is_set():
                        raise InterruptedError("Transfer cancelled")
                    channel.connect()
                    if action == "upload":
                        upload(channel, path, progress)
                        self.send("files")
                    else:
                        download(channel, fields["name"], path, progress)
                    self.events.put(("notice", "SHA-256 verified for " + path.name))
                    break
                except (ConnectionError, subprocess.SubprocessError) as error:
                    if self.transfer_cancel.is_set() or self.stop.is_set():
                        self.events.put(("notice", "Transfer cancelled"))
                        break
                    if attempt == 5:
                        self.events.put(("notice", str(error)))
                        break
                    self.events.put(("notice", "Reconnecting transfer " + path.name))
                    self.transfer_cancel.wait(min(8, 0.5 * 2**attempt))
                except (ValueError, OSError, RuntimeError) as error:
                    self.events.put(("notice", "Transfer cancelled" if self.transfer_cancel.is_set() else str(error)))
                    break
                finally:
                    channel.close()
                    self.transfer_channel = None

    def command(self, action, fields):
        if action == "files":
            self.events.put(("files", self.channel.request("files")["files"]))
        else:
            self.channel.request(action, **fields)

    def run(self):
        delay = 0.5
        while not self.stop.is_set():
            try:
                self.channel.connect()
                device = self.channel.request("inventory")
                self.events.put(("device", device))
                self.events.put(("files", self.channel.request("files")["files"]))
                self.clip.reset()
                next_health = 0
                while not self.stop.is_set():
                    now = time.monotonic()
                    if now >= next_health:
                        health = self.channel.request("health")
                        self.online = True
                        self.last_seen = time.monotonic()
                        delay = 0.5
                        self.events.put(("health", (health, self.channel.last_ms)))
                        next_health = now + 0.2
                        if self.sync_enabled:
                            try:
                                self.clip.poll(self.channel, health["revision"])
                            except pywintypes.error as error:
                                # Windows temporarily locks the clipboard during a copy.
                                # Leave both revisions pending for the next health check.
                                if error.winerror not in (5, 1418):
                                    self.events.put(("notice", "Clipboard: " + str(error)))
                            except (ValueError, OSError, RuntimeError) as error:
                                self.events.put(("notice", "Clipboard: " + str(error)))
                        else:
                            self.clip.reset()
                    with self.move_lock:
                        move, self.last_move = self.last_move, None
                    if move:
                        self.channel.request("input", **move)
                    try:
                        action, fields = self.commands.get(timeout=0.01)
                    except queue.Empty:
                        continue
                    try:
                        self.command(action, fields)
                    except (ValueError, FileExistsError, FileNotFoundError, PermissionError) as error:
                        self.events.put(("notice", str(error)))
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                self.events.put(("offline", str(error)))
            finally:
                self.online = False
                self.last_move = None
                self.channel.close()
                while not self.commands.empty():
                    self.commands.get_nowait()
            self.stop.wait(delay)
            delay = min(8, delay * 2)
