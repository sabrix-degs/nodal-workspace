"""Bounded Windows peer actions. Permissions are per receiving installation."""
import base64
import hashlib
import re
import time
from pathlib import Path
from installation import ROOT
from nodal_link import capabilities
from compute_worker import python_tile


class Actions:
    def __init__(self, link, session, speed):
        self.link, self.session, self.speed = link, session, speed
        self.inbox = ROOT / "storage" / "LinkInbox"
        self.file = None
        self.last_job = 0

    def handle(self, message):
        peer = self.session.peer
        record = self.link.vault.peers.get(peer)
        if not record or record.get("blocked"):
            raise PermissionError("Revoked")
        action = message["action"]
        if action == "profile":
            self.link.events.put(("profile", (peer, message["profile"])))
            return capabilities(self.link.vault, peer, self.speed)
        if action not in record.get("permissions", []):
            raise PermissionError("Disabled")
        if action == "clipboard":
            text = message["text"]
            if not isinstance(text, str) or "\x00" in text or len(text.encode()) > 12000:
                raise ValueError("Clipboard size")
            self.link.events.put(("clipboard", (peer, text)))
            return "Queued"
        if action == "cpu":
            index = message["index"]
            if type(index) != int or not 0 <= index < 4096 or time.monotonic() - self.last_job < 2:
                raise ValueError("Invalid or busy")
            self.last_job = time.monotonic()
            data = python_tile({"index": index})
            return {"data": base64.b64encode(data).decode(), "sha256": hashlib.sha256(data).hexdigest()}
        if action == "files":
            return self.file_action(message)
        raise ValueError("Action")

    def file_action(self, message):
        step = message["step"]
        if step == "begin":
            self.close()
            name, size = message["name"], message["size"]
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._ -]{0,110}", name) or name.endswith((" ", ".")):
                raise ValueError("Invalid name")
            if type(size) != int or not 0 <= size <= 64 * 1024**2:
                raise ValueError("Invalid size")
            self.inbox.mkdir(parents=True, exist_ok=True)
            from transfer import Receiver
            self.file = Receiver(self.inbox / name, size)
            return 0
        if not self.file:
            raise ValueError("No transfer")
        if step == "add":
            return self.file.add(message["offset"], message["data"])
        if step == "finish":
            result = self.file.finish(message["sha256"])
            self.close()
            self.link.events.put(("diagnostic", "File verified in LinkInbox"))
            return result
        raise ValueError("Invalid step")

    def close(self):
        if self.file:
            self.file.close()
            self.file = None


def upload(session, path):
    size = path.stat().st_size
    session.request("files", step="begin", name=path.name, size=size)
    digest = hashlib.sha256()
    offset = 0
    with path.open("rb") as source:
        while data := source.read(32768):
            new = session.request("files", step="add", offset=offset, data=base64.b64encode(data).decode())
            digest.update(data)
            offset += len(data)
            if new != offset:
                raise ValueError("Offset mismatch")
    result = session.request("files", step="finish", sha256=digest.hexdigest())
    if result["sha256"] != digest.hexdigest():
        raise ValueError("Checksum mismatch")
    return "File verified"


def tile(session):
    response = session.request("cpu", index=0)
    data = base64.b64decode(response["data"], validate=True)
    if hashlib.sha256(data).hexdigest() != response["sha256"]:
        raise ValueError("Tile mismatch")
    return "Remote CPU tile verified"

