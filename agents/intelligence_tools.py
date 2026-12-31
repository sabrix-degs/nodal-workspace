"""HP tools exposed only through the existing authenticated Workspace channel."""
import hashlib
from pathlib import Path
import subprocess
from PIL import Image
from node import shared_file, put_file


def perform(message, desktop):
    action = message["action"]
    if action == "ai-gpu-request":
        from hp_gpu_request import submit
        return {"request": submit(message["name"])}
    if action == "ai-active":
        atom = desktop.display.intern_atom("_NET_ACTIVE_WINDOW")
        window = desktop.root.get_full_property(atom, 33)
        if not window or not len(window.value) or not window.value[0]:
            return {"application": ""}
        active = desktop.display.create_resource_object("window", int(window.value[0]))
        return {"application": list(active.get_wm_class() or ())}
    if action == "ai-document":
        name = message["name"]
        text = message["text"].encode("utf-8")
        if not name.endswith(".txt") or not 0 < len(text) <= 65536:
            raise ValueError("Expected a new text document up to 64 KiB")
        import base64
        return put_file({"name": name, "data": base64.b64encode(text).decode(),
                         "sha256": hashlib.sha256(text).hexdigest()})
    if action == "ai-open-image":
        path = shared_file(message["name"])
        if not path.is_file() or path.stat().st_size > 32 * 2**20:
            raise ValueError("Invalid image")
        with Image.open(path, formats=["PNG", "JPEG", "WEBP"]) as image:
            if image.width * image.height > 12000000 or image.format.lower() not in {
                    "png": ["png"], "jpg": ["jpeg"], "jpeg": ["jpeg"], "webp": ["webp"]
                    }.get(path.suffix.lower()[1:], []):
                raise ValueError("Unsupported image")
            image.verify()
        target = path.as_uri()
    elif action == "ai-chrome":
        target = "about:blank"
    else:
        raise ValueError("Unknown Intelligence action")
    process = subprocess.Popen(["/usr/bin/google-chrome", "--no-first-run", "--no-default-browser-check",
                                "--new-window", target], start_new_session=True, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return {"launched": process.pid}

