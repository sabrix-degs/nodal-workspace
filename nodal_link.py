"""NODAL Link v1. Discovery is untrusted. Noise XX authenticates each session."""
import base64
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import platform
import queue
import secrets
import socket
import subprocess
import threading
import time

import psutil
import win32crypt
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from noise.connection import NoiseConnection, Keypair
from installation import ROOT, CONFIG
from compute_worker import profile

PROTOCOL = b"Noise_XX_25519_ChaChaPoly_SHA256"
PORT = 41726
SERVICE = "_nodal._tcp.local."
LIMIT = 60000
PERMISSIONS = ("files", "clipboard", "cpu")


def packet(sock, data):
    if not 0 < len(data) <= LIMIT:
        raise ValueError("Frame length")
    sock.sendall(len(data).to_bytes(2, "big") + data)


def receive(sock):
    def read(size):
        data = bytearray()
        while len(data) < size:
            chunk = sock.recv(size - len(data))
            if not chunk:
                raise EOFError("Peer disconnected")
            data.extend(chunk)
        return bytes(data)
    size = int.from_bytes(read(2), "big")
    if not 0 < size <= LIMIT:
        raise ValueError("Frame length")
    return read(size)


class Vault:
    def __init__(self, folder=CONFIG):
        self.file = folder / "link.dpapi"
        self.lock = threading.RLock()
        if self.file.exists():
            state = json.loads(win32crypt.CryptUnprotectData(self.file.read_bytes(), None, None, None, 1)[1])
            self.key = bytes.fromhex(state["private"])
            self.peers = state["peers"]
        else:
            self.key = X25519PrivateKey.generate().private_bytes_raw()
            self.peers = {}
            self.save()
        self.public = X25519PrivateKey.from_private_bytes(self.key).public_key().public_bytes_raw().hex()

    def save(self):
        data = json.dumps(dict(private=self.key.hex(), peers=self.peers)).encode()
        blob = win32crypt.CryptProtectData(data, "NODAL Link v1", None, None, None, 1)
        temp = self.file.with_suffix(".new")
        temp.write_bytes(blob)
        temp.replace(self.file)

    def change(self, peer, record):
        with self.lock:
            if record is None:
                self.peers.pop(peer, None)
            else:
                self.peers[peer] = record
            self.save()


class Session:
    def __init__(self, sock, vault, outgoing, confirm, expected=None):
        self.sock = sock
        self.vault = vault
        self.lock = threading.Lock()
        self.write_lock = threading.Lock()
        self.answers = queue.Queue(maxsize=1)
        self.noise = n = NoiseConnection.from_name(PROTOCOL)
        n.set_prologue(b"NODAL-Link/1")
        n.set_keypair_from_private_bytes(Keypair.STATIC, vault.key)
        (n.set_as_initiator if outgoing else n.set_as_responder)()
        n.start_handshake()
        state = n.noise_protocol.handshake_state
        sock.settimeout(8)
        if outgoing:
            packet(sock, n.write_message())
            n.read_message(receive(sock))
            packet(sock, n.write_message())
        else:
            n.read_message(receive(sock))
            packet(sock, n.write_message())
            n.read_message(receive(sock))
        self.peer = state.rs.public_bytes.hex()
        if self.peer == vault.public or (expected and expected != self.peer):
            raise PermissionError("Wrong device")
        prior = vault.peers.get(self.peer)
        if prior and prior.get("blocked"):
            raise PermissionError("Blocked")
        transcript = n.get_handshake_hash()
        code = f"{int.from_bytes(transcript, 'big') % 1000000:06d}"
        sock.settimeout(65)
        self.send({"name": platform.node()[:64], "trusted": bool(prior)})
        hello = self.read()
        self.name = str(hello["name"])[:64]
        if not prior or hello["trusted"] is not True:
            if not confirm(self.peer, self.name, code, outgoing):
                raise PermissionError("Pairing declined")
        self.send({"accept": True})
        if self.read() != {"accept": True}:
            raise PermissionError("Peer declined")
        if not prior:
            vault.change(self.peer, {"name": self.name, "permissions": []})
        sock.settimeout(8)

    def send(self, data):
        with self.write_lock:
            packet(self.sock, self.noise.encrypt(json.dumps(data, separators=(",", ":")).encode()))

    def read(self):
        return json.loads(self.noise.decrypt(receive(self.sock)))

    def request(self, action, **fields):
        with self.lock:
            self.send(dict(action=action, **fields))
            try:
                answer = self.answers.get(timeout=12)
            except queue.Empty:
                self.sock.close()
                raise TimeoutError("No response")
            if "error" in answer:
                raise ValueError(answer["error"])
            return answer["result"]


def capabilities(vault, peer, speed):
    hw = profile()
    hw.update(os=platform.platform(), disk_free=psutil.disk_usage(str(ROOT)).free,
              cpu_load=psutil.cpu_percent(), memory_load=psutil.virtual_memory().percent,
              link_mbps=speed, features=list(PERMISSIONS),
              permissions=vault.peers[peer].get("permissions", []))
    return hw


def ethernet():
    """Use physical wired adapters only, including APIPA and scoped IPv6."""
    command = ("Get-NetAdapter -Physical | Where-Object {$_.Status -eq 'Up' -and "
               "$_.MediaType -eq '802.3'} | Select-Object Name,ifIndex,LinkSpeed | ConvertTo-Json -Compress")
    raw = subprocess.check_output(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                                  creationflags=subprocess.CREATE_NO_WINDOW, timeout=8)
    adapters = json.loads(raw or b"[]")
    if isinstance(adapters, dict):
        adapters = [adapters]
    addresses = psutil.net_if_addrs()
    result = []
    for item in adapters:
        name = item["Name"]
        speed = psutil.net_if_stats()[name].speed
        for address in addresses.get(name, ()):
            if address.family not in (socket.AF_INET, socket.AF_INET6):
                continue
            ip = ipaddress.ip_address(address.address.split("%")[0])
            if ip.is_loopback or ip.is_unspecified or (ip.version == 6 and not ip.is_link_local):
                continue
            result.append((str(ip), item["ifIndex"], speed, address.netmask))
    return sorted(result, key=lambda a: (-a[2], ":" not in a[0]))


class Link:
    def __init__(self, vault, confirm, events):
        self.vault, self.confirm, self.events = vault, confirm, events
        self.stop = threading.Event()
        self.sessions = {}
        self.discovered = {}
        self.lock = threading.RLock()
        self.pending = set()
        self.failures = {}
        self.listeners = []
        self.addresses = []
        self.zeroconf = []
        self.started = time.monotonic()

    def start(self):
        threading.Thread(target=self.monitor, daemon=True).start()

    def close(self):
        self.stop.set()
        threading.Thread(target=self.reset, daemon=True).start()

    def reset(self):
        for sock in self.listeners:
            sock.close()
        for z in self.zeroconf:
            z.close()
        self.zeroconf.clear()
        self.listeners.clear()
        for session in list(self.sessions.values()):
            session.sock.close()
        self.discovered.clear()

    def monitor(self):
        while not self.stop.is_set():
            try:
                addresses = ethernet()
                if addresses != self.addresses:
                    self.reset()
                    self.addresses = addresses
                    for ip, idx, speed, mask in addresses:
                        self.listen(ip, idx, speed, mask)
                self.events.put(("status", f"Ethernet • {len(addresses)} addresses • searching" if addresses
                                 else "Ethernet disconnected"))
            except Exception as exc:
                self.events.put(("status", "Ethernet scan: " + type(exc).__name__))
            self.stop.wait(5)

    def listen(self, ip, idx, speed, mask):
        from zeroconf import Zeroconf, ServiceInfo, ServiceBrowser, IPVersion
        v6 = ":" in ip
        family = socket.AF_INET6 if v6 else socket.AF_INET
        sock = socket.socket(family)
        self.listeners.append(sock)
        sock.bind((ip, 0, 0, idx) if v6 else (ip, 0))
        sock.listen(4)
        sock.settimeout(1)
        port = sock.getsockname()[1]
        def accept():
            while not self.stop.is_set():
                try:
                    conn, addr = sock.accept()
                    self.connect(conn, addr[0], False, speed)
                except socket.timeout:
                    continue
                except OSError:
                    break
        threading.Thread(target=accept, daemon=True).start()
        if not v6:
            self.broadcast(ip, mask, port, speed)
        try:
            z = Zeroconf(interfaces=[idx] if v6 else [ip], ip_version=IPVersion.V6Only if v6 else IPVersion.V4Only)
            self.zeroconf.append(z)
            name = self.vault.public[:24] + "." + SERVICE
            info = ServiceInfo(SERVICE, name, addresses=[socket.inet_pton(family, ip)], port=port,
                               properties={"key": self.vault.public}, server=self.vault.public[:24] + ".local.")
            z.register_service(info, allow_name_change=True)
            def found(zeroconf, service_type, name, state_change):
                from zeroconf import ServiceStateChange
                if state_change == ServiceStateChange.Removed:
                    return
                record = zeroconf.get_service_info(service_type, name, timeout=1000)
                if record and b"key" in record.properties:
                    for address in record.parsed_addresses():
                        self.discover(record.properties[b"key"].decode(), ip, address, record.port, idx, speed)
            ServiceBrowser(z, SERVICE, handlers=[found])
        except Exception as exc:
            self.events.put(("status", "mDNS: " + type(exc).__name__))

    def broadcast(self, ip, mask, port, speed):
        network = ipaddress.IPv4Interface(f"{ip}/{mask}").network
        udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.listeners.append(udp)
        udp.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        udp.bind((ip, PORT))
        udp.settimeout(1)
        def loop():
            while not self.stop.is_set():
                try:
                    udp.sendto(("NODAL1 " + self.vault.public + " " + str(port)).encode(),
                               (str(network.broadcast_address), PORT))
                    deadline = time.monotonic() + 3
                    while time.monotonic() < deadline:
                        try:
                            msg, addr = udp.recvfrom(128)
                            prefix, key, advertised = msg.decode().split()
                            if prefix == "NODAL1" and ipaddress.ip_address(addr[0]) in network:
                                self.discover(key, ip, addr[0], int(advertised), 0, speed)
                        except (ValueError, socket.timeout):
                            continue
                except OSError:
                    break
        threading.Thread(target=loop, daemon=True).start()

    def discover(self, key, local, remote, port, idx, speed):
        if key == self.vault.public or len(key) != 64 or not 1 <= port <= 65535:
            return
        try:
            bytes.fromhex(key)
            address = ipaddress.ip_address(remote)
            if address.version == 6 and not address.is_link_local:
                return
        except ValueError:
            return
        if key in self.sessions or len(self.discovered) >= 64 and key not in self.discovered:
            return
        if key in self.discovered and self.discovered[key][4] > speed:
            return
        self.discovered[key] = (local, remote, port, idx, speed)
        self.events.put(("found", key))
        if self.vault.peers.get(key) and not self.vault.peers[key].get("blocked") and self.vault.public < key:
            self.pair(key)

    def pair(self, key):
        if key not in self.discovered or key in self.sessions:
            return
        local, remote, port, idx, speed = self.discovered[key]
        sock = socket.socket(socket.AF_INET6 if ":" in local else socket.AF_INET)
        self.connect(sock, remote, True, speed, key, (local, port, idx))

    def connect(self, sock, address, outgoing, speed, key=None, endpoint=None):
        with self.lock:
            if address in self.pending or len(self.pending) >= 4 or self.failures.get(address, 0) > time.monotonic():
                sock.close()
                return
            self.pending.add(address)
        def run():
            peer = None
            try:
                sock.settimeout(5)
                if outgoing:
                    local, port, idx = endpoint
                    v6 = ":" in local
                    sock.bind((local, 0, 0, idx) if v6 else (local, 0))
                    sock.connect((address, port, 0, idx) if v6 else (address, port))
                session = Session(sock, self.vault, outgoing, self.confirm, key)
                peer = session.peer
                with self.lock:
                    if self.stop.is_set() or peer in self.sessions:
                        return
                    self.sessions[peer] = session
                self.events.put(("connected", peer))
                self.serve(session, outgoing, speed)
            except Exception as exc:
                self.failures[address] = time.monotonic() + (15 if peer is None else 2)
                self.events.put(("diagnostic", type(exc).__name__))
            finally:
                sock.close()
                with self.lock:
                    self.pending.discard(address)
                    if peer and self.sessions.get(peer) is locals().get("session"):
                        self.sessions.pop(peer, None)
                        self.events.put(("offline", peer))
        threading.Thread(target=run, daemon=True).start()

    def serve(self, session, outgoing, speed):
        from link_actions import Actions
        actions = Actions(self, session, speed)
        def monitor():
            while not self.stop.is_set() and self.sessions.get(session.peer) is session:
                try:
                    result = session.request("profile", profile=capabilities(self.vault, session.peer, speed))
                    self.events.put(("profile", (session.peer, result)))
                    self.stop.wait(2)
                except Exception:
                    session.sock.close()
                    break
        if outgoing:
            threading.Thread(target=monitor, daemon=True).start()
        try:
            while not self.stop.is_set():
                msg = session.read()
                if "action" not in msg:
                    session.answers.put_nowait(msg)
                    continue
                try:
                    session.send({"result": actions.handle(msg)})
                except (ValueError, PermissionError, OSError, KeyError) as exc:
                    session.send({"error": type(exc).__name__})
        finally:
            actions.close()

    def revoke(self, key, block):
        self.vault.change(key, {"blocked": True, "name": "Blocked"} if block else None)
        session = self.sessions.get(key)
        if session:
            session.sock.close()

