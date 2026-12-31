"""Estimate wall time from verified jobs with comparable inputs and lane counts."""
import json
from pathlib import Path
from statistics import median

from installation import ROOT, APP
SETTINGS = ROOT / "config" / "compute.json"


def limits():
    return json.loads(SETTINGS.read_text()) if SETTINGS.exists() else {"Acer": 8, "HP": 2, "reserve": 1536}


def history(folder):
    for path in sorted(folder.glob("*/manifest.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:100]:
        try:
            record = json.loads(path.read_text())
            if record["status"] == "Complete" and record.get("lanes"):
                yield record
        except (OSError, ValueError, KeyError):
            continue


def predict(folder, kind, count, size, slots):
    samples = list(history(folder))
    costs = {}
    for device, lanes in slots.items():
        if not lanes:
            continue
        rates, overhead, network = [], [], []
        for entry in samples:
            if entry["kind"] != kind or entry["plan"] != device or entry["lanes"].get(device) != lanes:
                continue
            stat = entry["workers"][device]
            units = stat["units"]
            if not units or not 0.5 <= (size + 1) / (entry["input_bytes"] / units + 1) <= 2:
                continue
            work = stat["worker_ms"] / units
            transport = max(0, stat["request_ms"] - stat["worker_ms"]) / units
            rates.append((work + transport) / 1000)
            network.append(transport if device == "HP" else 0)
            overhead.append(max(0, entry["elapsed"] - rates[-1] * units / lanes))
            if len(rates) == 7:
                break
        if rates:
            costs[device] = {"startup": median(overhead), "unit": median(rates),
                             "transport_ms": median(network), "lanes": lanes}
    def estimate(device, units):
        c = costs[device]
        return c["startup"] + c["unit"] * ((units + c["lanes"] - 1) // c["lanes"])
    times = {device: estimate(device, count) for device in costs}
    if len(costs) == 2:
        # The two pools run concurrently. Compare each feasible split, allowing for startup.
        times["Combined"] = min((max(estimate("Acer", count - n), estimate("HP", n))
                                 for n in range(1, count)), default=float("inf"))
        if times["Combined"] >= min(times["Acer"], times["HP"]) * 0.92:
            del times["Combined"]
    if "Acer" in slots and "Acer" not in times:
        choice = "Acer"
    else:
        choice = min(times, key=times.get) if times else next(iter(slots))
    return choice, {"costs": costs, "seconds": times}

