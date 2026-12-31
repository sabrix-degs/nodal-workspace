# NODAL Link v0.2 alpha

This experimental Windows peer transport runs in the Devices tab. Both endpoints use the same application. Keep the existing v10 SSH profile separate.

## Pairing

Install v0.2 on both computers. Open Workspace on both, connect Ethernet and select Devices. Windows must assign usable addresses. DHCP, automatic IPv4 link-local addresses and scoped IPv6 link-local addresses are supported by the detector. Allow the app on a trusted private network if Windows asks. Do not disable the firewall. Local multicast DNS, IPv4 broadcast UDP 41726 and the advertised TCP endpoint must be reachable. No connection is required to the internet.

Select the discovered peer on one computer and click Pair. Each screen displays a code. Compare them in person. Enter the other computer's code only if both match. Cancel unexpected requests. The first session creates a trusted record. Further connections use the stored static public key. If trust is missing on either side, both must confirm again. Forget removes local trust. Block denies the specific public key, including automatic reconnects. Unblock removes that block and requires a new confirmation.

Select a connected device. The checkboxes control what that peer may send to this computer. Each starts disabled. Files go into the local LinkInbox directory under storage. The current Windows transport accepts files up to 64 MiB with simple ASCII names, no overwrite, and a SHA-256 check. Send clipboard text is an explicit one-time operation. The receiving clipboard can be overwritten when its permission is on. CPU runs a bounded Mandelbrot tile. The result is verified on the requesting computer.

## Updates and recovery

Use Private updates to open the authenticated GitHub release page in your browser. Compare the tag with the version in the title bar. Read the release notes, download the installer and checksum, and compare SHA-256 with the digest displayed on GitHub. This workflow requires an authorized account. These alpha installers are unsigned. A checksum confirms file integrity, not a publisher identity. There is no automatic update, token storage or background download.

Close Workspace and uninstall the previous alpha before installing this build. Both versions retain the same WorkspaceAlphaData directory. Keep an encrypted backup on the same Windows account and device. Roll back by reinstalling the preserved v0.1 release. The v0.1 app does not use the Link vault. An interrupted browser download can be restarted before uninstalling the old version.

## Limitations

Physical Ethernet discovery, firewall behavior, automatic reconnect after a cable change, and two-PC pairing remain unverified. Timing measured on loopback excludes device discovery and human confirmation. Windows Link does not yet expose remote input, screen streaming, remote application launch, GPU execution, multi-device scheduling, automated clipboard sync, image clipboard or Intelligence actions. Existing v10 workflows continue to use SSH. No resource pooling is performed.

