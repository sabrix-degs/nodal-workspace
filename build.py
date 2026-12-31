"""Build from a clean Windows x64 CPython 3.12 venv. Output stays outside source."""
import hashlib
import importlib.metadata as md
from pathlib import Path
import shutil
import subprocess
import sys
import os
import zipfile

src = Path(__file__).resolve().parent
build = src.parent / "build-v02"
base = Path(sys.base_prefix)
site = Path(sys.prefix) / "Lib/site-packages"
target = build / "payload"
runtime = target / "runtime"
app = target / "app"
ignore = shutil.ignore_patterns("__pycache__", "tests", "*.pyc", "*.chm", "*.pdb", "*.lib",
                                "pip", "pip-*.dist-info", "av", "av.libs", "av-*.dist-info",
                                "gpt4all", "gpt4all-*.dist-info", "imageio_ffmpeg*",
                                "pythonwin", "isapi", "adodbapi", "win32comext")
assert sys.version_info[:2] == (3, 12) and sys.maxsize > 2**32 and site.is_dir()
build.mkdir(exist_ok=True)
if "--package" not in sys.argv:
    runtime.mkdir(parents=True)
    app.mkdir()
    for name in ("python.exe", "pythonw.exe", "python312.dll", "python3.dll",
                 "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt"):
        shutil.copy2(base / name, runtime)
    for f in (base / "DLLs").iterdir():
        if f.suffix in (".dll", ".pyd") and "test" not in f.name:
            shutil.copy2(f, runtime)
    for name in ("tcl8.6", "tk8.6"):
        shutil.copytree(base / "tcl" / name, runtime / "tcl" / name, ignore=ignore)
    shutil.copytree(site, runtime, dirs_exist_ok=True, ignore=ignore)
    for f in (runtime / "pywin32_system32").glob("*.dll"):
        shutil.copy2(f, runtime)
    with zipfile.ZipFile(runtime / "python312.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for f in (base / "Lib").rglob("*.py"):
            if not set(f.relative_to(base / "Lib").parts) & {"site-packages", "test", "tests", "idlelib",
                                                             "ensurepip", "venv", "turtledemo", "lib2to3"}:
                z.write(f, f.relative_to(base / "Lib").as_posix())
    (runtime / "python312._pth").write_text("python312.zip\n.\nwin32\nwin32/lib\n../app\n")
    entries = []
    for pkg in sorted(md.distributions(path=[str(site)]), key=lambda d: d.name.lower()):
        meta = pkg.metadata
        license_name = meta.get("License-Expression") or meta.get("License") or ""
        if len(license_name) > 100 or not license_name:
            license_name = ", ".join(c.split(" :: ")[-1] for c in meta.get_all("Classifier", []) if c.startswith("License ::"))
        if pkg.name.lower() == "gpt4all":
            license_name = "optional upstream GPT4All runtime (MIT project, see upstream notices for backends)"
        entries.append((pkg.name, pkg.version, license_name.replace("\n", " ") or "See upstream notices"))
    (src / "requirements-build.txt").write_text("".join(f"{n}=={v}\n" for n,v,_ in entries), encoding="utf-8")
    (build / "dependencies.md").write_text("# Runtime inventory\n\n" +
        "\n".join(f"- {n} {v} — {lic}" for n,v,lic in entries) + "\n", encoding="utf-8")
    print("Runtime prepared")
else:
    for f in src.glob("*.py"):
        if f.name not in ("build.py", "test_link.py"):
            shutil.copy2(f, app)
    for f in (src / "docs").glob("*.md"):
        shutil.copy2(f, target)
    for f in src.glob("*.md"):
        shutil.copy2(f, target)
    csc = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    def compile_cs(name, path, *extra):
        subprocess.run([str(csc), "/nologo", "/platform:x64", "/target:winexe", "/out:"+str(path),
                        "/r:System.IO.Compression.dll", "/r:System.IO.Compression.FileSystem.dll",
                        "/r:Microsoft.CSharp.dll", str(src / name), *extra], check=True)
    compile_cs("Launcher.cs", target / "NODAL Workspace.exe")
    archive = build / "payload.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=3) as z:
        for f in sorted(target.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(target).as_posix())
    setup = build / "NODAL-Workspace-0.2.0-alpha-Setup.exe"
    compile_cs("Setup.cs", setup, "/resource:"+str(archive)+",Payload")
    with setup.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    Path(str(setup)+".sha256").write_text(digest+"  "+setup.name+"\n", encoding="ascii")
    print(setup.stat().st_size, digest)

