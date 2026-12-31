from installation import ssh_args
"""Windows Host transport for the HP's restricted SSH Agent."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import subprocess
import sys

from installation import ROOT, APP
CONFIG = ROOT / "config"
MAX_FILE = 8 * 1024 * 1024


def request(action, **fields):
    command = ssh_args("nodal-agent")
    response = subprocess.run(
        command, input=json.dumps({"action": action, **fields}).encode() + b"\n",
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30, check=False,
    )
    if response.returncode:
        raise RuntimeError(response.stderr.decode(errors="replace").strip())
    body = json.loads(response.stdout)
    if "error" in body:
        raise RuntimeError(body["error"])
    return body["result"]


def send(path):
    if path.stat().st_size > MAX_FILE:
        from workspace_link import Channel
        from transfer import upload
        channel = Channel()
        channel.connect()
        try:
            return upload(channel, path, show_progress)
        finally:
            channel.close()
    with path.open("rb") as stream:
        data = stream.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise ValueError("File exceeds 8 MiB")
    digest = hashlib.sha256(data).hexdigest()
    result = request("put", name=path.name, sha256=digest,
                     data=base64.b64encode(data).decode("ascii"))
    if result["sha256"] != digest:
        raise RuntimeError("Agent checksum mismatch")
    return result


def show_progress(done, size):
    print(f"\r{done / max(size, 1):.0%}  {done} / {size} bytes", end="", file=sys.stderr, flush=True)
    if done == size:
        print(file=sys.stderr)


def receive(name, destination):
    try:
        result = request("get", name=name)
    except RuntimeError as exc:
        if "File exceeds 8 MiB" not in str(exc):
            raise
        from workspace_link import Channel
        from transfer import download
        channel = Channel()
        channel.connect()
        try:
            return download(channel, name, destination, show_progress)
        finally:
            channel.close()
    data = base64.b64decode(result.pop("data"), validate=True)
    if len(data) > MAX_FILE or hashlib.sha256(data).hexdigest() != result["sha256"]:
        raise RuntimeError("Download size or checksum mismatch")
    with destination.open("xb") as stream:
        stream.write(data)
    return result


def clipboard(action):
    command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command"]
    if action == "clipboard-push":
        code = "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); [Console]::Write((Get-Clipboard -Raw))"
        text = subprocess.check_output(command + [code], timeout=5).decode("utf-8")
        return request("clipboard-write", text=text)
    text = request("clipboard-read")["text"]
    code = "[Console]::InputEncoding=[Text.UTF8Encoding]::new($false); Set-Clipboard -Value ([Console]::In.ReadToEnd())"
    subprocess.run(command + [code], input=text.encode(), timeout=5, check=True)
    return {"bytes": len(text.encode())}


def main():
    parser = argparse.ArgumentParser(description="NODAL Host - HP Agent")
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("inventory", "clipboard-push", "clipboard-pull"):
        actions.add_parser(name)
    actions.add_parser("put").add_argument("path", type=Path)
    actions.add_parser("hash").add_argument("name")
    get = actions.add_parser("get")
    get.add_argument("name")
    get.add_argument("destination", type=Path)
    args = parser.parse_args()
    if args.action == "put":
        result = send(args.path)
    elif args.action == "get":
        result = receive(args.name, args.destination)
    elif args.action == "hash":
        result = request("hash", name=args.name)
    elif args.action == "inventory":
        from nodes import refresh_agent
        result = refresh_agent()
    else:
        result = clipboard(args.action)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
