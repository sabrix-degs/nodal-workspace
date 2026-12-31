"""Explicit, hash-pinned downloads. No user files, prompts or audio are sent."""
import hashlib
from pathlib import Path
import queue
import tempfile
import threading
from tkinter import messagebox
import zipfile
from installation import ROOT

WHEELS = {
    "https://files.pythonhosted.org/packages/6b/d0/e684dc38aa450adc3734d3fd757d331728a90cb3e14812199ab874b7ed5d/av-19.1.0-cp312-abi3-win_amd64.whl":
        "08f65c244f6101d295d0562d7fccec842322c6835559054408d5a07a47b85bd7",
    "https://files.pythonhosted.org/packages/04/92/dd9dd077f0fc61218e4116a7154958eff36f06893506ad3290802218b1c9/gpt4all-2.8.2-py3-none-win_amd64.whl":
        "a164674943df732808266e5bf63332fadef95eac802c201b47c7b378e5bd9f45",
}
MODELS = {
    "whisper": ("Systran/faster-whisper-tiny.en", [
        "14b1b421a90349bc551b881461426b561a874049cb9e4c4864f2ca384f6a7cc5",
        "1a5afae06a4db91c975c9a9d78be5cc110ee4ea022ad57d55492e4550e936b2a",
        "929c5252409436dce1b38a75d1abbcb5e132d170d8e324e4e04ed915fa2d22df",
        "ff77588746d3a2595d32ab5b69ffd7b95ce2441ac57533cb66fc3eb575a115cf"]),
    "multilingual": ("Systran/faster-whisper-base", [
        "56a6d8110d311f19c8f0471e562832c7527f146b567275bfca59fcf7c184da9a",
        "d01c3014881c9c6f3133c182f3d2887eb6ca1c789a7538c5c007196857a0a6a9",
        "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab",
        "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913"]),
}


def assets():
    for folder, (repo, hashes) in MODELS.items():
        for name, digest in zip(("config.json", "model.bin", "tokenizer.json", "vocabulary.txt"), hashes):
            yield f"https://huggingface.co/{repo}/resolve/main/{name}", ROOT / "models" / folder / name, digest
    yield ("https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/main/qwen2.5-1.5b-instruct-q4_k_m.gguf",
           ROOT / "models/qwen.gguf", "6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e")


def fetch(url, dest, digest):
    import requests
    if dest.exists():
        with dest.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() == digest:
                return
        raise ValueError("Existing file differs: " + dest.name)
    dest.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
        file = Path(temp) / "download"
        h = hashlib.sha256()
        with requests.get(url, stream=True, timeout=(10, 90)) as r, file.open("wb") as f:
            r.raise_for_status()
            for chunk in r.iter_content(1024 * 1024):
                h.update(chunk)
                f.write(chunk)
                if f.tell() > 1300 * 1024**2:
                    raise ValueError("Unexpected download size")
        if h.hexdigest() != digest:
            raise ValueError("Checksum mismatch: " + dest.name)
        file.rename(dest)


def install():
    for url, dest, digest in assets():
        fetch(url, dest, digest)
    if not (ROOT / "extensions").exists():
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            folder = Path(temp) / "extensions"
            for url, digest in WHEELS.items():
                archive = Path(temp) / url.split("/")[-1]
                fetch(url, archive, digest)
                with zipfile.ZipFile(archive) as wheel:
                    wheel.extractall(folder)
            folder.rename(ROOT / "extensions")


def install_voice(root):
    if getattr(root, "installing", False):
        return
    if not messagebox.askyesno("Local Intelligence", "Download about 1.5 GB from PyPI and Hugging Face? "
                               "This installs PyAV, GPT4All, Whisper and Qwen for offline use. "
                               "Allow 3 GB free. Restart Workspace when finished.", parent=root):
        return
    root.installing = True
    result = queue.Queue()
    def run():
        try:
            install()
            result.put("Ready. Restart Workspace.")
        except Exception as exc:
            result.put("Installation failed: " + type(exc).__name__ + ". Check connectivity, disk space and asset hashes.")
    def poll():
        if result.empty():
            root.after(500, poll)
        else:
            root.installing = False
            messagebox.showinfo("Local Intelligence", result.get(), parent=root)
    threading.Thread(target=run, daemon=True).start()
    root.after(500, poll)

