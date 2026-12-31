"""Desktop entry point. No console or external Python environment required."""
import logging
from logging.handlers import RotatingFileHandler
import sys
from installation import ROOT, initialize


def smoke(dashboard):
    import compute
    import intelligence
    from PIL import Image
    import hashlib
    import json
    from workspace_link import Channel

    for tab in dashboard.tabs.tabs():
        dashboard.tabs.select(tab)
        dashboard.root.update()
    assert not dashboard.link.worker.is_alive() and not dashboard.link.sync_enabled
    assert dashboard.boot_process is None and dashboard.manager_process is None
    try:
        Channel().connect()
        raise AssertionError("No peer expected")
    except ConnectionError:
        pass
    for prompt in ("Show connected devices", "Dono laptops ka status dikhao"):
        actions, content = intelligence.plan(prompt)
        assert actions == ["devices"]
        result = intelligence.Tools(dashboard.compute_panel.scheduler, None).run(actions)
        assert "Local CPU" in result
    picture = ROOT / "data" / "input.png"
    Image.new("RGB", (1280, 960)).save(picture)
    jobs = []
    for kind in ("python", "image"):
        units = compute.make_units(kind, [picture], count=2)
        job = dashboard.compute_panel.scheduler.submit(units, "Auto")
        assert job.done.wait(40) and job.status == "Complete", job.error
        for index, digest in job.results.items():
            path = job.folder / f"{index:04d}{compute.SUFFIXES[kind]}"
            assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
        jobs.append({"kind": kind, "plan": job.plan, "seconds": job.seconds, "verified": len(job.results)})
    (ROOT / "data/smoke.json").write_text(json.dumps({"tabs": len(dashboard.tabs.tabs()), "jobs": jobs,
                                                      "languages": ["English", "Hinglish"]}))
    dashboard.close()


def main():
    initialize()
    logging.basicConfig(handlers=[RotatingFileHandler(ROOT / "logs/launch.log", maxBytes=250000,
                        backupCount=2, encoding="utf8")], level=logging.WARNING)
    sys.path.append(str(ROOT / "extensions"))
    from dashboard import Dashboard
    dashboard = Dashboard()
    def error(*args):
        logging.error("Dashboard callback", exc_info=args)
        dashboard.notice.configure(text="Action failed • see Activity → Open diagnostics")
    dashboard.root.report_callback_exception = error
    if sys.argv[1:] == ["--smoke"]:
        dashboard.root.update()
        smoke(dashboard)
    else:
        dashboard.root.mainloop()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        logging.exception("Workspace launch failed")
        if sys.argv[1:] != ["--smoke"]:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, "Startup failed. Check the Alpha data folder logs.",
                                            "NODAL Workspace Alpha", 16)
        sys.exit(1)

