"""Compute panel for the existing NODAL Workspace."""
import os
import json
import adaptive
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import threading
import time
import queue

from compute import Scheduler, make_units, capabilities, capacity, ROUTES


class ComputePanel:
    def __init__(self, root):
        self.root = root
        self.scheduler = Scheduler()
        self.window = None
        self.messages = queue.Queue()

    def show(self, parent=None):
        if self.window and self.window.winfo_exists():
            if parent is None:
                self.window.lift()
            return
        self.window = parent if parent is not None else tk.Toplevel(self.root)
        if parent is None:
            self.window.title("NODAL Compute v0.3")
            self.window.geometry("920x510")
            self.window.minsize(740, 400)
        body = ttk.Frame(self.window, padding=8)
        body.pack(fill="both", expand=True)
        self.profiles = {}
        for device in ("Acer", "HP"):
            label = ttk.Label(body, text=device + " • checking capacity")
            label.pack(anchor="w", pady=4)
            self.profiles[device] = label
        controls = ttk.Frame(body)
        controls.pack(fill="x", pady=12)
        self.route = tk.StringVar(value="Auto")
        ttk.Combobox(controls, textvariable=self.route, state="readonly",
                     values=ROUTES, width=10).pack(side="left")
        self.count = tk.IntVar(value=64)
        self.background = tk.BooleanVar(value=False)
        ttk.Spinbox(controls, textvariable=self.count, from_=1, to=4096, width=6).pack(side="left", padx=6)
        ttk.Button(controls, text="Python tiles", command=lambda: self.submit("python")).pack(side="left")
        ttk.Button(controls, text="Images…", command=lambda: self.submit("image")).pack(side="left", padx=6)
        ttk.Button(controls, text="Video clips…", command=lambda: self.submit("ffmpeg")).pack(side="left")
        ttk.Button(controls, text="CUDA video…", command=lambda: self.submit("cuda")).pack(side="left", padx=6)
        ttk.Button(controls, text="Blender…", command=self.blender).pack(side="left")
        ttk.Label(body, text="Acer = local Windows • HP = v10 Linux peer • GPU exchange experimental").pack(anchor="w")
        row = ttk.Frame(body)
        row.pack(fill="x", pady=6)
        ttk.Checkbutton(row, text="HP background", variable=self.background).pack(side="left")
        self.limits = {}
        for key, bound in (("Acer", 10), ("HP", 2), ("reserve", 8192)):
            ttk.Label(row, text=key + (" MiB" if key == "reserve" else " cores")).pack(side="left")
            value = self.limits[key] = tk.IntVar(value=adaptive.limits()[key])
            ttk.Spinbox(row, textvariable=value, from_=1024 if key=="reserve" else 1, to=bound,
                        width=6, increment=256 if key=="reserve" else 1).pack(side="left", padx=4)
        ttk.Button(row, text="Apply limits", command=self.apply_limits).pack(side="left")
        ttk.Button(row, text="History", command=self.history).pack(side="right")
        self.table = ttk.Treeview(body, show="headings", columns=("job", "kind", "route", "status", "progress"))
        for name, width in (("job", 128), ("kind", 95), ("route", 100), ("status", 130), ("progress", 120)):
            self.table.heading(name, text=name.title())
            self.table.column(name, width=width)
        self.table.pack(fill="both", expand=True)
        buttons = ttk.Frame(body)
        buttons.pack(fill="x", pady=8)
        ttk.Button(buttons, text="Cancel selected", command=self.cancel).pack(side="left")
        ttk.Button(buttons, text="Open results", command=self.open_results).pack(side="left", padx=6)
        ttk.Button(buttons, text="Refresh capacity", command=self.refresh).pack(side="right")
        ttk.Button(buttons, text="HP video → GPU", command=self.hp_video).pack(side="left")
        ttk.Button(buttons, text="HP GPU requests", command=self.gpu_requests).pack(side="left")
        ttk.Button(buttons, text="Recover", command=self.recover).pack(side="left", padx=6)
        self.status = ttk.Label(body, text="384 MiB per lane • up to 256 MiB per file • Auto uses measured job times")
        self.status.pack(anchor="w")
        self.refresh()
        self.update()
        self.window.after(10000, self.monitor)

    def recover(self):
        from tkinter import simpledialog
        ids = self.scheduler.recovery()
        if not ids:
            self.status.configure(text="No interrupted jobs")
            return
        ident = simpledialog.askstring("Recover", "Restart a job from its original input?\n" + ", ".join(ids),
                                       parent=self.window)
        if ident in ids:
            try:
                self.scheduler.retry(ident)
            except (OSError, ValueError, KeyError) as exc:
                messagebox.showerror("Recover", str(exc), parent=self.window)

    def hp_video(self):
        import gpu_exchange
        from workspace_link import Channel
        from tkinter import simpledialog
        link = Channel()
        link.connect()
        try:
            names = [name for name in link.request("files")["files"]
                     if Path(name).suffix.lower() in (".mov", ".mp4", ".mkv")]
        except (OSError, ValueError) as exc:
            self.status.configure(text=str(exc))
            return
        finally:
            link.close()
        if not names:
            self.status.configure(text="No videos in HP Shared")
            return
        name = simpledialog.askstring("HP video", "Video in HP Shared\n" + "\n".join(names),
                                      initialvalue=names[0], parent=self.window)
        if name in names and messagebox.askyesno("Run CUDA on Acer?",
            "Process " + name + " on the Acer and send the result to HP Shared?", parent=self.window):
            def run():
                try:
                    request, data = gpu_exchange.prepare(name)
                    result = gpu_exchange.execute(self.scheduler, request, data,
                               lambda text: self.messages.put(("notice", text)))
                    self.messages.put(("notice", "HP verified " + result["name"]))
                except Exception as exc:
                    self.messages.put(("notice", str(exc)))
            threading.Thread(target=run, daemon=True).start()

    def gpu_requests(self):
        import gpu_exchange
        from tkinter import simpledialog
        def check():
            try:
                ids = gpu_exchange.requests()
                self.messages.put(("requests", ids))
            except Exception as exc:
                self.messages.put(("notice", str(exc)))
        threading.Thread(target=check, daemon=True).start()

    def approve_gpu(self, ids):
        from tkinter import simpledialog
        import gpu_exchange
        if not ids:
            self.status.configure(text="No HP GPU requests")
            return
        name = simpledialog.askstring("HP GPU request", "Select a request by name\n" + "\n".join(ids),
                                      initialvalue=ids[0], parent=self.window)
        if name not in ids:
            return
        try:
            data = gpu_exchange.inspect(name)
        except (OSError, ValueError, KeyError) as exc:
            self.status.configure(text=str(exc))
            return
        if not messagebox.askyesno("Run CUDA on Acer?", data["name"] + " • " + str(data["size"]) +
                                   " bytes\nReturn the encoded video to HP Shared?", parent=self.window):
            return
        def run():
            try:
                result = gpu_exchange.execute(self.scheduler, name, data,
                                lambda text: self.messages.put(("notice", text)))
                self.messages.put(("notice", "HP verified " + result["name"]))
            except Exception as exc:
                self.messages.put(("notice", str(exc)))
        threading.Thread(target=run, daemon=True).start()

    def blender(self):
        scene = filedialog.askopenfilename(parent=self.window, filetypes=[("Blender", "*.blend")])
        if scene and messagebox.askyesno("Render preview", "Render this trusted scene on the Acer?\n" + scene,
                                        parent=self.window):
            from tkinter import simpledialog
            count = simpledialog.askinteger("Blender preview", "Frames from 1", initialvalue=1,
                                            minvalue=1, maxvalue=24, parent=self.window)
            if count:
                self.scheduler.submit([{"kind": "blender", "path": scene, "frame": frame}
                                       for frame in range(1, count+1)], "Acer")

    def apply_limits(self):
        try:
            settings = {key: value.get() for key, value in self.limits.items()}
            if not (1 <= settings["Acer"] <= 10 and 1 <= settings["HP"] <= 2 and
                    1024 <= settings["reserve"] <= 8192):
                raise ValueError("Check the CPU and memory limits")
            temp = adaptive.SETTINGS.with_suffix(".tmp")
            temp.write_text(json.dumps(settings))
            temp.replace(adaptive.SETTINGS)
            self.refresh()
        except (tk.TclError, ValueError, OSError) as exc:
            messagebox.showerror("Compute", str(exc), parent=self.window)

    def history(self):
        from compute import RESULTS
        view = tk.Toplevel(self.window)
        view.title("Compute history")
        table = ttk.Treeview(view, show="headings", columns=("id", "kind", "route", "units", "seconds", "HP MiB"))
        for col in table["columns"]:
            table.heading(col, text=col)
            table.column(col, width=105)
        for entry in adaptive.history(RESULTS):
            hp = entry["workers"]["HP"]
            table.insert("", "end", values=(entry["job"], entry["kind"], entry["plan"], len(entry["results"]),
                        round(entry["elapsed"], 2), round((hp["tx"]+hp["rx"])/2**20, 2)))
        table.pack(fill="both", expand=True)

    def monitor(self):
        if self.window.winfo_exists():
            self.refresh()
            self.window.after(10000, self.monitor)

    def refresh(self):
        def collect():
            for device in ("Acer", "HP"):
                try:
                    profile = capabilities(device)
                    free = profile["available"] / 2**30
                    text = f"{device}  •  {profile['physical']} cores  •  {free:.1f} GiB free  •  {capacity(device, profile)} lanes  •  {profile['gpu']}"
                except (OSError, RuntimeError, ValueError):
                    text = device + " • unavailable"
                self.messages.put((device, text))
        threading.Thread(target=collect, daemon=True).start()

    def submit(self, kind):
        try:
            files = ()
            if kind != "python":
                files = filedialog.askopenfilenames(parent=self.window)
                if not files:
                    return
            units = make_units(kind, files, self.count.get())
            background = self.background.get() and kind != "cuda"
            route = "HP" if background else ("Acer" if kind == "cuda" else self.route.get())
            job = self.scheduler.submit(units, route, background=background)
            self.table.insert("", "end", iid=job.id, values=(job.id, kind, job.route, job.status, "0%"))
            self.table.selection_set(job.id)
        except (OSError, ValueError, tk.TclError) as ex:
            messagebox.showerror("NODAL Compute", str(ex), parent=self.window)

    def selected(self):
        ids = self.table.selection()
        return self.scheduler.jobs.get(ids[0]) if ids else None

    def cancel(self):
        job = self.selected()
        if job and not job.done.is_set():
            job.cancel()

    def open_results(self):
        job = self.selected()
        if job and job.folder.exists():
            os.startfile(job.folder)

    def update(self):
        if not self.window.winfo_exists():
            return
        while not self.messages.empty():
            device, text = self.messages.get_nowait()
            if device == "requests":
                self.approve_gpu(text)
            elif device == "notice":
                self.status.configure(text=text)
            else:
                self.profiles[device].configure(text=text)
        for job in self.scheduler.jobs.values():
            if not self.table.exists(job.id):
                self.table.insert("", "end", iid=job.id)
            self.table.item(job.id, values=(job.id, job.kind, job.plan, job.status,
                            f"{job.completed}/{job.total}   {job.completed/job.total:.0%}"))
        job = self.selected()
        if job:
            elapsed = time.perf_counter() - job.started if job.status == "Running" and job.started else job.seconds
            detail = job.error or f"{elapsed:.2f}s   Acer: {job.stats['Acer']['units']} units   HP: {job.stats['HP']['units']} units"
            self.status.configure(text=detail)
        self.window.after(250, self.update)
