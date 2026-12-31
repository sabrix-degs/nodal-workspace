"""NODAL Linux Agent. The Host invokes one bounded request over authenticated SSH."""
import base64
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

MAX_FILE = 8 * 1024 * 1024
MAX_TEXT = 1024 * 1024
SHARED = Path.home() / "NODAL" / "Shared"


def get_hardware():
    ram = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    return {
        "hostname": socket.gethostname(),
        "os": platform.platform(),
        "cpu_cores": os.cpu_count() or 1,
        "ram_gb": round(ram / 1024**3, 2),
    }


def register():
    # Compatibility mode is explicit and only accepts local or HTTPS endpoints.
    host = os.environ["NODAL_HOST"].rstrip("/")
    if not host.startswith(("https://", "http://127.0.0.1:")):
        raise ValueError("NODAL_HOST must use HTTPS or loopback")
    request = urllib.request.Request(
        host + "/nodes/register",
        data=json.dumps(get_hardware()).encode(),
        headers={"Content-Type": "application/json", "X-Node-Key": os.environ["NODAL_KEY"]},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.loads(response.read())


def shared_file(name):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._ -]{0,127}", name):
        raise ValueError("Invalid shared filename")
    SHARED.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = SHARED / name
    if path.is_symlink():
        raise ValueError("Symlinks are unsupported")
    return path


def read_shared(name):
    with shared_file(name).open("rb") as stream:
        data = stream.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise ValueError("File exceeds 8 MiB")
    return data


def put_file(request):
    path = shared_file(request["name"])
    data = base64.b64decode(request["data"], validate=True)
    digest = hashlib.sha256(data).hexdigest()
    if len(data) > MAX_FILE or digest != request["sha256"]:
        raise ValueError("File size or checksum mismatch")
    with tempfile.NamedTemporaryFile(dir=SHARED, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            os.link(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    return {"sha256": digest, "bytes": len(data)}


def clipboard(action, request):
    xclip = shutil.which("xclip") or str(Path.home() / ".local/nodal/usr/bin/xclip")
    env = dict(os.environ, DISPLAY=":0", XAUTHORITY=str(Path.home() / ".Xauthority"))
    command = [xclip, "-selection", "clipboard", "-target", "UTF8_STRING"]
    if action == "clipboard-read":
        text = subprocess.check_output(command + ["-out"], env=env, timeout=5)
        if len(text) > MAX_TEXT:
            raise ValueError("Clipboard exceeds 1 MiB")
        return {"text": text.decode("utf-8")}
    text = request["text"].encode("utf-8")
    if len(text) > MAX_TEXT:
        raise ValueError("Clipboard exceeds 1 MiB")
    subprocess.run(command + ["-in"], input=text, env=env, timeout=5, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return {"bytes": len(text)}


def handle(request):
    action = request["action"]
    if action == "files":
        return {"files": sorted(p.name for p in SHARED.glob("*") if p.is_file() and not p.is_symlink())[:200]}
    if action == "inventory":
        return get_hardware()
    if action == "put":
        return put_file(request)
    if action in ("get", "hash"):
        data = read_shared(request["name"])
        result = {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
        if action == "get":
            result["data"] = base64.b64encode(data).decode("ascii")
        return result
    if action in ("clipboard-read", "clipboard-write"):
        return clipboard(action, request)
    raise ValueError("Unsupported action")


def serve():
    try:
        raw = sys.stdin.buffer.readline(12 * 1024 * 1024 + 1)
        if len(raw) > 12 * 1024 * 1024:
            raise ValueError("Request too large")
        response = {"result": handle(json.loads(raw))}
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        response = {"error": str(exc)}
    print(json.dumps(response), flush=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["--stdio"]:
        if os.environ.get("SSH_ORIGINAL_COMMAND") == "nodal-compute":
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            from compute_worker import serve as compute
            compute()
            sys.exit(0)
        if os.environ.get("SSH_ORIGINAL_COMMAND") == "nodal-workspace":
            os.environ.update(DISPLAY=":0", XAUTHORITY=str(Path.home() / ".Xauthority"))
            folder = Path(__file__).resolve().parent
            sys.path.insert(0, str(folder))
            local = Path.home() / ".local/nodal/usr/lib/python3/dist-packages"
            if local.is_dir() and str(folder).startswith(str(Path.home())):
                libraries = str(local.parents[1] / "x86_64-linux-gnu")
                if os.environ.get("LD_LIBRARY_PATH") != libraries:
                    os.environ["LD_LIBRARY_PATH"] = libraries
                    os.execv(sys.executable, [sys.executable, "-I", str(Path(__file__).resolve()), "--stdio"])
                sys.path.insert(0, str(local))
            from session import serve as workspace
            workspace()
            sys.exit(0)
        serve()
    elif sys.argv[1:] == ["--register"]:
        while True:
            try:
                print("Connected:", register()["status"], flush=True)
            except (OSError, ValueError, KeyError) as error:
                print("Registration failed:", error, flush=True)
            time.sleep(5)
    else:
        raise SystemExit("Use --stdio or --register")
