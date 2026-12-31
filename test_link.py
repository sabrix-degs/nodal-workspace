"""Two independent vaults on loopback. No network configuration or live user data."""
import tempfile
import time
import socket
import queue
from pathlib import Path
from nodal_link import Vault, Link, Session, ROOT
from link_actions import upload, tile


def run():
    with tempfile.TemporaryDirectory() as temp:
        paths = [Path(temp) / name for name in ("A", "B")]
        for path in paths:
            path.mkdir()
        vaults = [Vault(path) for path in paths]
        assert vaults[0].public != vaults[1].public
        codes = []
        def accept(peer, name, code, outgoing):
            codes.append(code)
            return True
        links = [Link(v, accept, queue.Queue()) for v in vaults]
        def pair():
            server = socket.socket()
            server.bind(('127.0.0.1', 0))
            server.listen(1)
            client = socket.socket()
            links[0].connect(client, '127.0.0.1', True, 1000, vaults[1].public, ('127.0.0.1', server.getsockname()[1], 0))
            conn, addr = server.accept()
            server.close()
            links[1].connect(conn, addr[0], False, 1000)
        def wait():
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if all(l.sessions for l in links):
                    return
                time.sleep(.02)
            raise AssertionError([list(l.events.queue) for l in links])
        start = time.monotonic()
        pair()
        wait()
        print("Pairing seconds", round(time.monotonic() - start, 3))
        assert len(codes) == 2 and codes[0] == codes[1] and len(codes[0]) == 6
        for i, link in enumerate(links):
            peer = vaults[1-i].public
            session = link.sessions[peer]
            try:
                tile(session)
                raise AssertionError("Permission bypass")
            except ValueError as exc:
                assert "PermissionError" in str(exc)
        for i, link in enumerate(links):
            peer = vaults[1-i].public
            link.vault.change(peer, {"name": "test", "permissions": ["cpu", "files", "clipboard"]})
        for i, link in enumerate(links):
            session = next(iter(link.sessions.values()))
            print(tile(session))
            source = paths[i] / ("test"+str(i)+".bin")
            source.write_bytes(bytes(range(256))*300)
            print(upload(session, source))
            assert (ROOT / "storage/LinkInbox" / source.name).read_bytes() == source.read_bytes()
            assert session.request("clipboard", text="Unicode ✓") == "Queued"
        for link in links:
            link.close()
        time.sleep(.2)
        links = [Link(Vault(path), accept, queue.Queue()) for path in paths]
        start = time.monotonic()
        pair()
        wait()
        assert len(codes) == 2
        print("Reconnection seconds", round(time.monotonic() - start, 3))
        links[0].revoke(vaults[1].public, True)
        assert Vault(paths[0]).peers[vaults[1].public]["blocked"]
        for link in links:
            link.close()
        print("Pass")


if __name__ == "__main__":
    run()

