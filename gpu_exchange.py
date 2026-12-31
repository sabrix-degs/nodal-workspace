"""Pull an HP request over the pinned Workspace channel. A local operator approves each job."""
import hashlib
import json
from pathlib import Path
import re
import time
from compute import RESULTS, make_units
from transfer import download, upload
from workspace_link import Channel

REQUEST = re.compile(r"NODAL-GPU-([a-f0-9]{12})\.json")


def prepare(filename):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._ -]{0,115}\.(?:mp4|mkv|mov)", filename, re.I):
        raise ValueError("Select a video in HP Shared")
    link = Channel()
    link.connect()
    try:
        if filename not in link.request("files")["files"]:
            raise ValueError("Select a video in HP Shared")
        try:
            result = link.request("ai-gpu-request", name=filename)
        except ValueError as exc:
            if "Unknown Intelligence action" not in str(exc):
                raise
            # v9 supports the same exchange via its existing verified file operations.
            import uuid, base64
            meta = link.request("hash", name=filename)
            data = {"kind":"cuda", "name":filename, "sha256":meta["sha256"], "size":meta["bytes"]}
            if not 0 < data["size"] <= 8 * 2**20:
                raise ValueError("v9 requires the HP request helper for files over 8 MiB")
            name = "NODAL-GPU-" + uuid.uuid4().hex[:12] + ".json"
            raw = json.dumps(data).encode()
            link.request("put", name=name, data=base64.b64encode(raw).decode(),
                         sha256=hashlib.sha256(raw).hexdigest())
        else:
            name = result["request"]
        return name, inspect(name)
    finally:
        link.close()


def requests():
    link = Channel()
    link.connect()
    try:
        return [name for name in link.request("files")["files"] if REQUEST.fullmatch(name)]
    finally:
        link.close()


def inspect(name):
    match = REQUEST.fullmatch(name)
    if not match:
        raise ValueError("Invalid request name")
    link = Channel()
    link.connect()
    try:
        import base64
        meta = link.request("hash", name=name)
        if meta["bytes"] > 1024:
            raise ValueError("Request too large")
        raw = base64.b64decode(link.request("get", name=name)["data"], validate=True)
        if hashlib.sha256(raw).hexdigest() != meta["sha256"]:
            raise ValueError("Request changed")
        data = json.loads(raw)
        if set(data) != {"kind", "name", "sha256", "size"} or data["kind"] != "cuda":
            raise ValueError("Only CUDA video requests are supported")
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._ -]{0,115}\.(?:mp4|mkv|mov)", data["name"], re.I):
            raise ValueError("Invalid input filename")
        if type(data["size"]) is not int or not 0 < data["size"] <= 256 * 2**20:
            raise ValueError("Input exceeds 256 MiB")
        if not re.fullmatch(r"[a-f0-9]{64}", data["sha256"]):
            raise ValueError("Invalid input digest")
        return data
    finally:
        link.close()


def execute(scheduler, name, data, progress, check=lambda:None):
    check()
    if inspect(name) != data:
        raise ValueError("Request changed after approval")
    start = time.perf_counter()
    token = REQUEST.fullmatch(name)[1]
    folder = RESULTS / "hp-requests" / token
    folder.mkdir(parents=True, exist_ok=False)
    link = Channel()
    link.connect()
    try:
        path = folder / data["name"]
        def update(text):
            check()
            progress(text)
        if link.request("file-open", name=path.name)["size"] != data["size"]:
            raise ValueError("Input size changed")
        result = download(link, path.name, path, lambda n, size: update(f"HP → Acer {n}/{size} bytes"))
        if result["sha256"] != data["sha256"]:
            raise ValueError("Input verification failed")
        received = time.perf_counter()
        job = scheduler.submit(make_units("cuda", [path]), "Acer")
        while not job.done.wait(.25):
            try:
                update("Acer • CUDA " + job.status)
            except InterruptedError:
                job.cancel()
                raise
        if job.status != "Complete":
            raise RuntimeError(job.error or job.status)
        check()
        produced = time.perf_counter()
        output = folder / ("NODAL-result-" + token + ".mp4")
        output.write_bytes((job.folder / "0000.mp4").read_bytes())
        result = upload(link, output, lambda n, size: update(f"Acer → HP {n}/{size} bytes"))
        if result["sha256"] != job.results[0]:
            raise ValueError("Result verification failed")
        return {"job": job.id, "name": output.name, "sha256": result["sha256"], "input_s": received-start,
                "compute_s": produced-received, "output_s": time.perf_counter()-produced,
                "tx": link.sent, "rx": link.received}
    finally:
        link.close()

