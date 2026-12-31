import platform
import socket
import subprocess
import psutil
import uvicorn
from fastapi import FastAPI, Depends
from security import authenticate_node

app = FastAPI(
    title="NODAL Core",
    version="0.1.0"
)

def get_gpu():
    try:
        result = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total,memory.used,utilization.gpu,temperature.gpu",
                "--format=csv,noheader,nounits"
            ],
            text=True,
            timeout=5
        ).strip()

        name, total, used, load, temp = result.splitlines()[0].split(",")

        return {
            "name": name.strip(),
            "vram_total_mb": int(total),
            "vram_used_mb": int(used),
            "utilization": int(load),
            "temperature": float(temp)
        }
    except Exception as e:
        return {"error": str(e)}

@app.get("/")
def root():
    return {
        "product": "NODAL",
        "version": "0.1.0",
        "role": "host",
        "status": "online"
    }

@app.get("/hardware")
def hardware():
    ram = psutil.virtual_memory()

    return {
        "hostname": socket.gethostname(),
        "os": platform.platform(),
        "cpu": {
            "architecture": platform.machine(),
            "physical_cores": psutil.cpu_count(logical=False),
            "logical_cores": psutil.cpu_count(),
            "utilization": psutil.cpu_percent(interval=0.5)
        },
        "memory": {
            "total_gb": round(ram.total / 1024**3, 2),
            "available_gb": round(ram.available / 1024**3, 2),
            "utilization": ram.percent
        },
        "gpu": get_gpu()
    }

from nodes import router, refresh_agent, device_health
app.include_router(router)

if __name__ == "__main__":
    print("NODAL CORE v0.1.0")
    print("Initializing host engine...")
    import sys
    if sys.argv[1:] == ["--boot-engine"]:
        from boot_engine import main
        main()
        sys.exit(0)
    if sys.argv[1:] == ["--workspace"]:
        from dashboard import Dashboard
        Dashboard().root.mainloop()
        sys.exit(0)
    if sys.argv[1:] == ["--managed"]:
        from fastapi import HTTPException

        @app.get("/devices/health", dependencies=[Depends(authenticate_node)])
        def health():
            try:
                return device_health()
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                raise HTTPException(503, "Agent unavailable")

        @app.post("/nodes/refresh", dependencies=[Depends(authenticate_node)])
        def refresh():
            try:
                return refresh_agent()
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                raise HTTPException(503, "Agent unavailable")

        import win32event, win32api, winerror
        from installation import initialize
        mutex = win32event.CreateMutex(None, False, "Local\\NODAL-DeviceManager-" + initialize())
        if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
            sys.exit(0)
        uvicorn.run(app, host="127.0.0.1", port=0)
    else:
        uvicorn.run(app, host="127.0.0.1", port=0)


