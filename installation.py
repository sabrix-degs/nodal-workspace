"""Independent per-user state and strictly pinned v10 transport."""
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import uuid

APP = Path(__file__).resolve().parent
ROOT = Path(os.getenv("NODAL_DATA_ROOT") or Path(os.environ["LOCALAPPDATA"]) / "NODAL" / "WorkspaceAlphaData")
CONFIG = ROOT / "config"
PEER = CONFIG / "peer.json"
BOOT_NETWORK = CONFIG / "boot-network.json"
SSH = Path(os.environ["SystemRoot"]) / "System32" / "OpenSSH"


def initialize():
    for name in ("config", "logs", "data", "storage/compute/queue", "models"):
        (ROOT / name).mkdir(exist_ok=True, parents=True)
    for name, value in (("device.id", str(uuid.uuid4())), ("node.key", secrets.token_hex(32))):
        try:
            with (CONFIG / name).open("x", encoding="ascii") as f:
                f.write(value)
        except FileExistsError:
            pass
    return str(uuid.UUID((CONFIG / "device.id").read_text()))


def ssh_args(service):
    if service not in {"nodal-agent", "nodal-compute", "nodal-workspace"}:
        raise ValueError("Unknown service")
    if not PEER.exists():
        raise ConnectionError("No peer configured. See Settings → Open data folder.")
    peer = json.loads(PEER.read_text(encoding="utf-8-sig"))
    address = str(ipaddress.IPv4Address(peer["address"]))
    user = peer["user"]
    port = int(peer["port"])
    if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", user) or not 1 <= port <= 65535:
        raise ValueError("Invalid peer configuration")
    key = CONFIG / "agent_ed25519"
    pins = CONFIG / "peer.known_hosts"
    if not key.is_file() or not pins.is_file():
        raise ConnectionError("Missing SSH identity or verified host pin")
    return [str(SSH / "ssh.exe"), "-F", "none", "-T", "-p", str(port), "-i", str(key),
            "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=yes",
            "-o", "GlobalKnownHostsFile=none", "-o", "UpdateHostKeys=no",
            "-o", "UserKnownHostsFile=" + str(pins), "-o", "ConnectTimeout=5",
            "-o", "ServerAliveInterval=3", "-o", "ServerAliveCountMax=2",
            user + "@" + address, service]


def create_key():
    key = CONFIG / "agent_ed25519"
    if not key.exists():
        subprocess.run([str(SSH / "ssh-keygen.exe"), "-q", "-t", "ed25519", "-N", "",
                        "-C", "NODAL-" + initialize(), "-f", str(key)],
                       check=True, stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    os.startfile(CONFIG)

