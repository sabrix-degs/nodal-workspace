"""Windows receiver for an explicitly enabled, short-lived reverse input session."""
import time
import win32api
import win32con
import threading
from workspace_link import Channel

KEYS = {0xff08:8, 0xff09:9, 0xff0d:13, 0xff50:36, 0xff51:37, 0xff52:38, 0xff53:39,
        0xff54:40, 0xff57:35, 0xffe1:16, 0xffe2:16, 0xffe3:17, 0xffe4:17}
BUTTONS = {1:(2,4), 2:(32,64), 3:(8,16)}


class Reverse:
    def __init__(self, events):
        self.events = events
        self.stop = threading.Event()
        self.keys = set()
        self.buttons = set()
        self.link = Channel()

    def apply(self, event):
        kind, code, value = event
        if kind == "move":
            if abs(code) <= 1366 and abs(value) <= 768:
                win32api.mouse_event(win32con.MOUSEEVENTF_MOVE, code, value, 0, 0)
        elif kind == "button":
            if code in (4,5) and value:
                win32api.mouse_event(win32con.MOUSEEVENTF_WHEEL, 0, 0, 120 if code == 4 else -120, 0)
            elif code in BUTTONS:
                win32api.mouse_event(BUTTONS[code][0 if value else 1], 0, 0, 0, 0)
                (self.buttons.add if value else self.buttons.discard)(code)
        elif kind == "key":
            vk = KEYS.get(code)
            if 32 <= code <= 126:
                vk = win32api.VkKeyScan(chr(code)) & 255
            if vk and vk != 255:
                win32api.keybd_event(vk, 0, 0 if value else win32con.KEYEVENTF_KEYUP, 0)
                (self.keys.add if value else self.keys.discard)(vk)

    def cancel(self):
        self.stop.set()
        process = self.link.process
        if process and process.poll() is None:
            process.kill()

    def run(self):
        try:
            self.link.connect()
            self.link.request("reverse-start")
            self.events.put(("notice", "HP controls Acer • Escape or F12 to release"))
            while not self.stop.wait(.015):
                batch = self.link.request("reverse-poll")
                if not batch["active"]:
                    break
                for event in batch["events"]:
                    if self.stop.is_set():
                        break
                    self.apply(event)
        except Exception as exc:
            self.events.put(("notice", "HP input stopped: " + str(exc)))
        finally:
            for vk in self.keys:
                win32api.keybd_event(vk, 0, win32con.KEYEVENTF_KEYUP, 0)
            for button in self.buttons:
                win32api.mouse_event(BUTTONS[button][1], 0, 0, 0, 0)
            self.link.close()
            self.events.put(("reverse-end", None))

