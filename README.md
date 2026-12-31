# NODAL Workspace 0.2.0-alpha

Private Windows x64 engineering preview. The desktop app runs locally without a Python installation, Codex or a separate service launcher. Each Windows profile has an independent identity. The existing Linux v10 agent is the optional remote endpoint.

## Quick start

Download the installer and its adjacent SHA-256 file from the private release. Compare the reported hash against the checksum before running the unsigned installer. Open **NODAL Workspace Alpha** from Start. Start with Overview and Compute → Python tiles. Choose Auto for a local-only installation. Intelligence accepts text such as “Show connected devices” and “Dono laptops ka status dikhao”. Use the Intelligence tab to opt into offline voice assets.

| Module | Availability |
| --- | --- |
| Overview, Devices, Activity, Settings | Local CPU/RAM, device registry, settings and diagnostics |
| Compute | Local Python tiles and image conversion. Optional FFmpeg, NVIDIA NVENC and Blender. |
| Intelligence | English and Hinglish commands. Local speech and Qwen require an explicit download. Cloud requests are optional. |
| Files, Clipboard, Displays and Input | Require a manually authorized v10 Linux endpoint. Clipboard sync starts off. |
| Boot, reverse input, GPU exchange | Experimental. Boot requires separate boot media and configuration. |
| Windows peer pairing | Experimental NODAL Link in Devices. See the pairing guide for scope and test status. |

The legacy route names Acer and HP denote the local Windows worker and the Linux peer respectively. A fresh install contains no peer address, keys, previous jobs, models or OS images.

## Documentation

- [Installation and build](docs/installation.md)
- [Link setup, updates, limitations](docs/link.md)
- [Architecture and Link boundary](docs/architecture.md)
- [Security](SECURITY.md)
- [Runtime inventory and licenses](docs/dependencies.md)
- [Changes](CHANGELOG.md)

Source and builds are for authorized private testing. Third-party components retain their own licenses. See the installed runtime's license files and package metadata.
