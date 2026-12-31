"""NODAL Boot Engine. Serve only the approved BIOS boot assets on the ICS link."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ctypes
import hashlib
import ipaddress
import json
import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path
import socket
import threading
import time

from installation import ROOT, APP
BOOT = ROOT / "storage" / "boot"
IMAGES = BOOT / "images"
STATUS = ROOT / "data" / "boot-status.json"
CONFIG = ROOT / "config" / "boot.json"
from installation import BOOT_NETWORK
network = json.loads(BOOT_NETWORK.read_text()) if BOOT_NETWORK.exists() else {}
ADDRESS = str(ipaddress.IPv4Address(network["address"])) if network else None
PORT = int(network.get("port", 8780))
HP_MAC = bytes.fromhex(network["mac"].replace(":", "")) if network else None
FILES = ("vmlinuz", "initrd.img", "filesystem-v6.squashfs", "filesystem-v5.squashfs", "filesystem-v7.squashfs", "filesystem-v8.squashfs", "filesystem-v9.squashfs", "filesystem-v10.squashfs")
VERSIONS = ("v6", "v5", "v7", "v8", "v9", "v10")
LOG = logging.getLogger("nodal.boot")


def verify_images():
    expected = {}
    for line in (BOOT / "images.sha256").read_text().splitlines():
        digest, name = line.split()
        expected[name] = digest
    approved = {}
    for name in FILES:
        path = IMAGES / name
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"Missing boot file {name}")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected[name]:
                raise ValueError(f"Checksum mismatch for {name}")
        info = path.stat()
        approved[name] = (info.st_size, info.st_mtime_ns)
    return approved


def authorized(address):
    if address == ADDRESS:
        return True
    if ipaddress.IPv4Address(address) not in ipaddress.IPv4Network(network["subnet"], strict=False):
        return False
    # The ICS lease can change between boots. Match the attached HP Ethernet adapter.
    target = int.from_bytes(socket.inet_aton(address), "little")
    source = int.from_bytes(socket.inet_aton(ADDRESS), "little")
    mac = (ctypes.c_ubyte * 8)()
    length = ctypes.c_ulong(8)
    result = ctypes.windll.iphlpapi.SendARP(target, source, ctypes.byref(mac), ctypes.byref(length))
    return result == 0 and bytes(mac[:length.value]) == HP_MAC


def boot_script(version):
    return f"""#!ipxe
set base http://{ADDRESS}:{PORT}
menu NODAL Workspace
item {version} NODAL OS {version}
item recovery Recovery console
item previous Previous OS
choose --default {version} --timeout 3000 profile || goto failed
set image filesystem-{version}.squashfs
set extra
iseq ${{profile}} recovery && set extra nodal.console ||
iseq ${{profile}} previous && set image filesystem-{'v9' if version == 'v10' else 'v8' if version == 'v9' else 'v7' if version == 'v8' else 'v5' if version == 'v6' else 'v6'}.squashfs ||
kernel ${{base}}/live/vmlinuz initrd=initrd.img boot=live components BOOTIF=${{bootif}} fetch=${{base}}/live/${{image}} ${{extra}} || goto failed
initrd --name initrd.img ${{base}}/live/initrd.img || goto failed
boot || goto failed
:failed
echo NODAL boot failed. Returning to the boot key.
exit 1
""".encode("ascii")


def read_profile():
    if CONFIG.exists():
        profile = json.loads(CONFIG.read_text()).get("version")
        if profile not in VERSIONS:
            raise ValueError("Unsupported boot profile")
        return profile
    return "v6"


def set_profile(version):
    if version not in VERSIONS:
        raise ValueError("Unsupported boot profile")
    temp = CONFIG.with_suffix(".tmp")
    temp.write_text(json.dumps({"version": version}))
    temp.replace(CONFIG)


class BootHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, fmt, *args):
        pass

    def do_HEAD(self):
        self.serve_asset(False)

    def do_GET(self):
        self.serve_asset(True)

    def serve_asset(self, body):
        address = self.client_address[0]
        if not authorized(address):
            self.send_error(403)
            return
        if self.path == "/boot.ipxe":
            data = boot_script(read_profile())
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if body:
                self.wfile.write(data)
            LOG.info("Boot profile requested by %s", address)
            return
        name = self.path.removeprefix("/live/")
        if name not in FILES or self.path != "/live/" + name:
            self.send_error(404)
            return
        path = IMAGES / name
        info = path.stat()
        if (info.st_size, info.st_mtime_ns) != self.server.approved[name]:
            self.send_error(503, "Boot image changed")
            LOG.error("Rejected changed asset %s", name)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(info.st_size))
        self.end_headers()
        if body:
            start = time.monotonic()
            with path.open("rb") as stream:
                while chunk := stream.read(1024 * 256):
                    self.wfile.write(chunk)
            LOG.info("Sent %s to %s in %.2f seconds", name, address, time.monotonic() - start)


class Engine:
    def __init__(self):
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.state = "Checking images"
        self.server = None

    def start(self):
        self.thread.start()

    def serve(self):
        delay = 1
        while not self.stop.is_set():
            try:
                approved = verify_images()
                with ThreadingHTTPServer((ADDRESS, PORT), BootHandler) as server:
                    server.approved = approved
                    self.server = server
                    server.timeout = 0.5
                    self.state = "Ready"
                    LOG.info("Ready on %s:%d", ADDRESS, PORT)
                    delay = 1
                    while not self.stop.is_set():
                        server.handle_request()
            except (OSError, ValueError, KeyError) as ex:
                self.state = "Retrying"
                LOG.error("%s", ex)
                self.stop.wait(delay)
                delay = min(30, delay * 2)
            finally:
                self.server = None
        self.state = "Stopped"


def main():
    import win32event
    import win32api
    import winerror
    mutex = win32event.CreateMutex(None, False, "Local\\NODAL-BootEngine")
    if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
        return
    (ROOT / "logs").mkdir(exist_ok=True)
    (ROOT / "data").mkdir(exist_ok=True)
    handler = RotatingFileHandler(ROOT / "logs" / "boot.log", maxBytes=512000, backupCount=3)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    LOG.addHandler(handler)
    LOG.setLevel(logging.INFO)
    engine = Engine()
    engine.start()
    try:
        while engine.thread.is_alive():
            status = {"state": engine.state, "updated": time.time(), "address": ADDRESS, "port": PORT,
                      "pid": os.getpid()}
            temp = STATUS.with_suffix(".tmp")
            temp.write_text(json.dumps(status))
            temp.replace(STATUS)
            time.sleep(2)
    finally:
        engine.stop.set()
        engine.thread.join(2)


if __name__ == "__main__":
    main()
