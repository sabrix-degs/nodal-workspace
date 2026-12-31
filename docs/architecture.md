# Architecture

Launcher.cs starts the isolated Python runtime with a dedicated data directory. launch.py initializes the device identity, logging and optional local extensions. dashboard.py owns the Tk event loop. WorkspaceCore publishes snapshots, dispatches named actions and accepts queued events from background threads. The checks in launch.py exercise all tabs through the packaged executable.

- workspace_link.py and agent_link.py use the same strict SSH arguments from installation.py. The v10 remote services are nodal-workspace, nodal-agent and nodal-compute. The bounded JSON protocol and transfer.py handle files, clipboard and screen frames. Remote input uses explicit controls and release shortcuts.
- compute.py schedules workers, records manifests and verifies result hashes. adaptive.py uses prior timings and current resources. compute_worker.py supports tile, image and video tasks. Blender and GPU exchange are separate adapters. No shared physical CPU, VRAM or memory pool is implied.
- intelligence.py normalizes commands, checks permissions and dispatches validated actions. workspace_context.py handles local window and selection information. voice_io.py handles microphone capture. optional.py installs verified model assets. cloud_plan.py is an opt-in adapter.
- host.py exposes local service functions. The manager uses an ephemeral loopback port and a per-install mutex. Boot is an explicit opt-in. No automatic discovery or inbound pairing listener ships with the desktop.
- agents/ preserves the Linux-side protocol reference. Windows Setup does not install or update the Linux agent.

## Future NODAL Link

Use installation.device.id as a local registry identifier only. A new Link adapter should bind verified peer credentials and negotiated capabilities to separate device records. Add a transport at the existing Channel boundary with request, close, timeouts and strict service allowlists. Keep peer permission decisions independent of discovery. Replace legacy route aliases at a later migration. Keep compatibility with the v10 protocol and avoid sharing private keys between installations.
