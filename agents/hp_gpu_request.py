"""HP-side request writer for the existing authenticated Shared directory."""
import hashlib
import json
from pathlib import Path
import re
import sys
import uuid

SHARED = Path.home() / "NODAL" / "Shared"


def submit(filename):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._ -]{0,115}\.(?:mp4|mkv|mov)", filename, re.I):
        raise ValueError("Choose an MP4, MKV or MOV in Shared")
    path = SHARED / filename
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 256 * 2**20:
        raise ValueError("Unsupported input")
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    request = SHARED / ("NODAL-GPU-" + uuid.uuid4().hex[:12] + ".json")
    with request.open("x", encoding="utf-8") as stream:
        json.dump({"name": filename, "size": path.stat().st_size, "sha256": digest, "kind": "cuda"}, stream)
    return request.name


if __name__ == "__main__":
    print(submit(sys.argv[1]))

