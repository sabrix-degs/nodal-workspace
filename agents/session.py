"""Keep the restricted SSH channel open, and release held input on timeout."""
import json
import subprocess
import select
import sys
import time

from desktop import Desktop
from node import handle, shared_file
from transfer import Transfer


def serve():
    desktop = Desktop()
    transfer = Transfer(shared_file)
    deadline = time.monotonic() + 2
    reverse = None
    try:
        while True:
            if reverse and reverse.active and time.monotonic() >= reverse.deadline:
                reverse.release()
            if not select.select([sys.stdin], [], [], 0.25)[0]:
                if time.monotonic() >= deadline and (desktop.keys or desktop.buttons):
                    desktop.release()
                continue
            raw = sys.stdin.buffer.readline(12 * 1024 * 1024 + 1)
            if not raw or len(raw) > 12 * 1024 * 1024:
                return
            try:
                message = json.loads(raw)
                if message["action"] == "reverse-status":
                    result = {"available": True, "active": bool(reverse and reverse.active)}
                elif message["action"] == "reverse-start":
                    from reverse_input import ReverseInput
                    if reverse and reverse.active:
                        raise ValueError("Already active")
                    reverse = ReverseInput(desktop)
                    reverse.start()
                    result = {"active": True}
                elif message["action"] == "reverse-poll" and reverse:
                    result = reverse.poll()
                elif message["action"].startswith("ai-"):
                    from intelligence_tools import perform
                    result = perform(message, desktop)
                elif message["action"].startswith("file-"):
                    result = transfer.handle(message)
                elif message["action"] in ("inventory", "get", "put", "hash", "files"):
                    result = handle(message)
                else:
                    result = desktop.handle(message)
                response = {"result": result}
                deadline = time.monotonic() + 2
            except (ValueError, OSError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as ex:
                response = {"error": str(ex)}
            print(json.dumps(response, separators=(",", ":")), flush=True)
    finally:
        if reverse:
            reverse.release()
        transfer.close()
        desktop.release()
