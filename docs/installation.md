# Installation and recovery

Use 64-bit Windows 10 or 11 with .NET Framework 4.8, a current Microsoft Visual C++ x64 runtime and a desktop session. Allow 1 GB free for setup and 3 GB more for optional Intelligence assets. Use the private release's checksum with PowerShell Get-FileHash -Algorithm SHA256. Verify the full digest before launch. Alpha is unsigned and may trigger a Windows trust prompt. Obtain the installer only from the authenticated repository.

Run Setup as your normal user. Setup installs under %LOCALAPPDATA%\NODAL\WorkspaceAlpha and creates a Start menu entry and a per-user uninstall entry. The existing NODAL directory and HP configuration are independent. On first launch, the app creates %LOCALAPPDATA%\NODAL\WorkspaceAlphaData. Each profile has a distinct device ID and local API secret. Do not share or clone this folder. Close other Workspace instances to free the global shortcuts. Manual controls work when shortcuts are busy.

## Optional components

- Intelligence → Install local voice and model assets downloads pinned PyAV, GPT4All, Whisper tiny.en, Whisper base and Qwen2.5 1.5B Instruct Q4_K_M. Restart when finished. Allow microphone access in Windows Privacy settings. Use Ctrl+Alt+Space or Mic. Choose English or Hinglish. Speech output depends on Windows SAPI. Offline provisioning uses the same files in models and extensions, with hashes in optional.py.
- Place a trusted ffmpeg.exe in the data folder's tools directory or use a trusted system PATH. NVIDIA video requires a compatible driver, CUDA support and an FFmpeg build with NVENC. Blender requires a trusted installation of Blender 5.3 under Program Files and a trusted scene.
- For a v10 Linux peer install Windows OpenSSH Client. In Settings select Create / view SSH identity. Have the peer administrator authorize only agent_ed25519.pub under the restricted v10 forced command. Never copy the private file. Independently verify the peer's Ed25519 fingerprint. In the data folder's config directory add peer.known_hosts containing an OpenSSH line with the verified public host key and matching address. For nonstandard ports use the bracketed address and port syntax. Add peer.json with address (IPv4 string), user (Linux account name), and port (integer). Restart. A changed host key requires fresh out-of-band verification.
- Experimental boot requires a dedicated network, the approved boot manifest and images under storage/boot, and config/boot-network.json with address, subnet, mac and port. Use only an isolated link. The service uses HTTP and a MAC filter. Leave it disabled unless required. Images are external. See boot_engine.py for the approved filenames.

## Remove or upgrade

Close the app. Select NODAL Workspace Alpha in Windows Installed apps and choose Uninstall. Personal data, identity, diagnostics, models and compute results remain. Reinstalling in this profile reuses its identity. A clean installation on another profile generates a different one. Back up personal files before any intentional data cleanup.

## Build

Use a clean checkout and a clean x64 CPython 3.12.10 venv. Install the pinned requirements with pip install -r requirements-build.txt. Run python build.py then python build.py --package. The first step creates a fresh sibling build directory with the isolated runtime. The second compiles with .NET Framework csc, embeds the ZIP and emits the installer and checksum. Use a new build directory for dependency changes. The Git tree contains no machine settings, credentials, models or binary payloads.
