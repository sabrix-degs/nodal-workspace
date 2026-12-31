"""Opt-in HP input capture. Release on Escape, F12 or a lost heartbeat."""
from Xlib import X, XK
import time


class ReverseInput:
    def __init__(self, desktop):
        self.display = desktop.display
        self.root = desktop.root
        self.width, self.height = desktop.width, desktop.height
        self.center = self.width // 2, self.height // 2
        self.active = False
        self.deadline = 0

    def release(self):
        if self.active:
            self.display.ungrab_keyboard(X.CurrentTime)
            self.display.ungrab_pointer(X.CurrentTime)
            self.display.sync()
            self.active = False

    def start(self):
        if self.active:
            raise ValueError("Input already captured")
        mask = X.PointerMotionMask | X.ButtonPressMask | X.ButtonReleaseMask
        result = self.root.grab_pointer(False, mask, X.GrabModeAsync, X.GrabModeAsync,
                                        X.NONE, X.NONE, X.CurrentTime)
        if result != X.GrabSuccess:
            raise ValueError("HP pointer is busy")
        self.active = True
        try:
            status = self.root.grab_keyboard(False, X.GrabModeAsync, X.GrabModeAsync, X.CurrentTime)
            if status != X.GrabSuccess:
                raise ValueError("HP keyboard is busy")
            self.root.warp_pointer(*self.center)
            self.display.sync()
            self.deadline = time.monotonic() + 1
        except Exception:
            self.release()
            raise

    def poll(self):
        if not self.active or time.monotonic() > self.deadline:
            self.release()
            return {"active": False, "events": []}
        self.deadline = time.monotonic() + 1
        events = []
        while self.display.pending_events() and len(events) < 64:
            event = self.display.next_event()
            if event.type in (X.KeyPress, X.KeyRelease):
                code = self.display.keycode_to_keysym(event.detail, 0)
                if code in (XK.XK_Escape, XK.XK_F12):
                    self.release()
                    return {"active": False, "events": []}
                events.append(["key", code, event.type == X.KeyPress])
            elif event.type in (X.ButtonPress, X.ButtonRelease):
                events.append(["button", event.detail, event.type == X.ButtonPress])
            elif event.type == X.MotionNotify:
                dx, dy = event.root_x-self.center[0], event.root_y-self.center[1]
                if dx or dy:
                    events.append(["move", dx, dy])
                    self.root.warp_pointer(*self.center)
                    self.display.flush()
                    break
        return {"active": True, "events": events}

