"""Devices tab integration. Only the Tk thread handles prompts and clipboard."""
import os
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import ttk, messagebox, filedialog, simpledialog
import webbrowser
from nodal_link import Link, Vault, PERMISSIONS, ROOT
from link_actions import upload, tile


class LinkPanel:
    def __init__(self, dashboard, frame):
        self.root = dashboard.root
        self.events = queue.Queue()
        self.vault = Vault()
        self.link = Link(self.vault, self.confirm, self.events)
        self.profiles = {}
        self.keys = []
        self.status = tk.StringVar(value="Searching for Ethernet…")
        self.info = tk.StringVar()
        self.detail = tk.StringVar()
        ttk.Label(frame, text="NODAL Link • Windows pairing (experimental)").pack(anchor="w")
        ttk.Label(frame, textvariable=self.status).pack(anchor="w")
        self.list = tk.Listbox(frame, height=4, exportselection=False)
        self.list.pack(fill="x")
        self.list.bind("<<ListboxSelect>>", self.select)
        for actions in ((("Pair", self.pair), ("Forget", lambda: self.remove(False)),
                         ("Block", lambda: self.remove(True)), ("Unblock", lambda: self.remove(False))),
                        (("Send file", self.file), ("Send clipboard text", self.clip),
                         ("Run remote CPU tile", lambda: self.work(tile)),
                         ("Inbox", self.inbox), ("Private updates", self.updates))):
            row = ttk.Frame(frame)
            row.pack(anchor="w")
            for label, action in actions:
                ttk.Button(row, text=label, command=action).pack(side="left")
        row = ttk.Frame(frame)
        row.pack(anchor="w")
        ttk.Label(row, text="Allow selected peer to send").pack(side="left")
        self.flags = {}
        for name in PERMISSIONS:
            self.flags[name] = tk.BooleanVar()
            ttk.Checkbutton(row, text=name, variable=self.flags[name], command=self.permissions).pack(side="left")
        ttk.Label(frame, textvariable=self.info, wraplength=870).pack(anchor="w")
        ttk.Label(frame, textvariable=self.detail, wraplength=870).pack(anchor="w")
        self.refresh()
        self.root.after(150, self.poll)
        if "--smoke" not in __import__("sys").argv:
            self.link.start()

    def confirm(self, peer, name, code, outgoing):
        response = queue.Queue()
        self.events.put(("confirm", (name, code, outgoing, response)))
        try:
            return response.get(timeout=60)
        except queue.Empty:
            return False

    def poll(self):
        for _ in range(30):
            try:
                kind, value = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "confirm":
                name, code, outgoing, response = value
                label = "Pairing request" if not outgoing else "Confirm pairing"
                answer = simpledialog.askstring(label, f"{name}\nVerification code: {code}\n"
                    "Compare both screens. Enter the other device’s code only if it matches.", parent=self.root)
                response.put(answer == code)
            elif kind == "profile":
                key, profile = value
                self.profiles[key] = profile
                if key == self.selected():
                    self.select()
            elif kind == "clipboard":
                peer, text = value
                if "clipboard" in self.vault.peers.get(peer, {}).get("permissions", []):
                    self.root.clipboard_clear()
                    self.root.clipboard_append(text)
                    self.detail.set("Received clipboard text")
            elif kind == "status":
                self.status.set(value)
                self.refresh()
            elif kind == "diagnostic":
                self.detail.set(value)
            else:
                self.refresh()
        self.root.after(150, self.poll)

    def selected(self):
        index = self.list.curselection()
        return self.keys[index[0]] if index else None

    def refresh(self):
        selected = self.selected()
        self.keys = sorted(set(self.vault.peers) | set(self.link.discovered) | set(self.link.sessions))
        self.list.delete(0, "end")
        for key in self.keys:
            record = self.vault.peers.get(key, {})
            state = ("Blocked" if record.get("blocked") else "Connected" if key in self.link.sessions
                     else "Trusted • reconnecting" if record else "Discovered")
            self.list.insert("end", f"{record.get('name', 'Windows peer')}  {key[:12]}  •  {state}")
        if selected in self.keys:
            self.list.selection_set(self.keys.index(selected))
        self.select()

    def select(self, event=None):
        key = self.selected()
        record = self.vault.peers.get(key, {})
        for name, flag in self.flags.items():
            flag.set(name in record.get("permissions", []))
        data = self.profiles.get(key)
        if key not in self.link.sessions or not data:
            self.info.set("Select a discovered device to pair. Both devices must confirm.")
            return
        self.info.set(f"{data.get('os')} • {data.get('cpu')} • {data.get('logical')} threads • "
                      f"CPU {data.get('cpu_load')}% • RAM {data.get('memory_load')}% "
                      f"of {data.get('memory')} bytes • storage free {data.get('disk_free')} bytes • "
                      f"{data.get('link_mbps')} Mbps\n{data.get('gpu')} • Peer allows {data.get('permissions')}")

    def permissions(self):
        key = self.selected()
        record = self.vault.peers.get(key)
        if record and not record.get("blocked"):
            self.vault.change(key, dict(record, permissions=[n for n, v in self.flags.items() if v.get()]))
        self.select()

    def pair(self):
        key = self.selected()
        if key and not self.vault.peers.get(key, {}).get("blocked"):
            self.link.pair(key)

    def remove(self, block):
        key = self.selected()
        if key and messagebox.askyesno("NODAL Link", "Block device?" if block else "Remove trust or block?", parent=self.root):
            self.link.revoke(key, block)
            self.refresh()

    def work(self, operation):
        session = self.link.sessions.get(self.selected())
        if not session:
            self.detail.set("Select a connected device first.")
            return
        def run():
            try:
                self.events.put(("diagnostic", operation(session)))
            except Exception as exc:
                self.events.put(("diagnostic", "Link operation failed: " + str(exc)[:120]))
        threading.Thread(target=run, daemon=True).start()

    def file(self):
        path = filedialog.askopenfilename(parent=self.root)
        if path:
            self.work(lambda session: upload(session, Path(path)))

    def clip(self):
        try:
            text = self.root.clipboard_get()
        except tk.TclError:
            self.detail.set("No clipboard text")
            return
        if messagebox.askyesno("NODAL Link", "Send clipboard text to selected peer?", parent=self.root):
            self.work(lambda session: session.request("clipboard", text=text))

    def inbox(self):
        folder = ROOT / "storage/LinkInbox"
        folder.mkdir(exist_ok=True)
        os.startfile(folder)

    def updates(self):
        webbrowser.open("https://github.com/sabrix-degs/nodal-workspace/releases")

