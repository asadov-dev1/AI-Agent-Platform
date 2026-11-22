# Linux AppImage: unsupported / deferred

**Status for this release:** AppImage is **not** a supported or published artifact.
The supported Linux desktop artifact is the `.deb`, built by
`scripts/desktop_release_build.sh`. That script builds the deb target only and
fails if any other artifact appears. `clients/desktop/package.json` lists only
`deb` under `build.linux.target`; `clients/desktop/test/release-config.test.js`
guards this.

## Why

Evidence: `RELEASE_READINESS_REPORT.md` §14.2 (v0.1.0/v0.1.1, electron 33.4.11,
electron-builder 25.1.8, Ubuntu 22.04 container with FUSE, Xvfb and host networking).

- Launched normally, the AppImage aborts:
  `FATAL: The SUID sandbox helper binary was found, but is not configured correctly … chrome-sandbox … 4755`.
- An AppImage runs from a read-only `nosuid` FUSE mount, so `chrome-sandbox`
  cannot be setuid root there. Chromium's other sandbox path needs unprivileged
  user namespaces. Ubuntu 24.04+ restricts these by default
  (`kernel.apparmor_restrict_unprivileged_userns=1`, also set on the development
  host). With both unavailable, Chromium refuses to start.
- It does start with `--no-sandbox` (sign-in PASS, clean shutdown PASS). That
  flag disables the renderer sandbox for remote web content. **It is not used
  as a workaround or default, and must not be.**
- The `.deb` does not have the problem: its postinst makes
  `/opt/AI Agent Platform/chrome-sandbox` root-owned 4755. Clean install,
  packaged HTTPS sign-in, upgrade with data kept, shutdown and purge all
  PASS (§13.3, §14.2).
- Not tested: launching the AppImage directly on a desktop host. The abort on
  Ubuntu 24.04+ desktops is inferred from the sysctl and the container result.

Rejected for this release: `--no-sandbox` in any form, weakening Electron's
`webPreferences` (`sandbox`, `contextIsolation`, `nodeIntegration`), and
installing or changing host AppArmor configuration.

## Earlier "60 s timeout" (resolved, not a hang)

Every failure is fast and visible. Without `/dev/fuse` or libfuse2 it exits 1
(`AppImages require FUSE to run`). Without GTK/NSS/ALSA it exits 127 (the AppImage
uses the host's desktop libraries). Without an X display it exits 139. No devtools
endpoint ever appears in these cases, so a harness waiting for one runs to its
60 s limit. With FUSE, the libraries and Xvfb present, it starts in about 1 s.

## Options for future work (each needs its own decision and evidence)

1. **AppArmor `userns` profile shipped with a package.** On Ubuntu 24.04+ a
   profile granting `userns` to the app binary restores the namespace sandbox.
   An AppImage cannot install a profile itself, so this only helps an installed
   package (for example the deb) and does not make a bare AppImage work.
   Installing a profile is a host change: it needs explicit approval and
   per-distribution testing.
2. **Distribute through a sandboxing format** that provides its own namespace
   setup (Flatpak, Snap). This is a new packaging pipeline with its own review
   and store or signing requirements.
3. **Keep AppImage dropped** and document the deb (plus any later rpm) as the
   Linux artifacts.

Before AppImage is re-enabled, its default launch (no flags) must pass on
Ubuntu 22.04 and 24.04 desktops with `chrome-sandbox` checks intact. Then add
`AppImage` back to `build.linux.target` and update the release script and test
together.
