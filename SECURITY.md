# Private alpha security

Install only from the private repository after comparing SHA-256. The checksum detects corruption but is not a publisher signature. Restrict write access to the installation and data directories. Local code and optional extensions run as the current user. Treat downloaded extensions, FFmpeg, Blender projects, boot media and operating system images as trusted code.

The installation ID is a random UUID, not an authentication credential. The loopback API key is generated separately. SSH uses a dedicated client key, an explicit peer pin, strict host verification, batch mode and fixed service names. A public key by itself does not authorize a remote connection. Avoid copying any existing private SSH key to another machine. Use the restricted command on the Linux side. No unknown host key is accepted automatically.

The local service is loopback-only. Boot HTTP is experimental and lacks transport encryption. Use it on an isolated network only. Do not expose it to a public network. Never enable input sharing without a functional release shortcut. Clipboard and transfers can expose private content to a trusted peer. Inspect the destination before sending. Microphone activation is explicit. Cloud commands require explicit configuration and user initiation. Keep cloud tokens out of Git and logs.

Logs, results, model files and credentials remain under the user data directory after uninstall. Do not submit them unredacted. Report security issues privately to the repository owner using a minimal reproducer with all credentials, filenames and personal data removed.
