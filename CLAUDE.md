# Claude Code project instructions

This is **TrassEngine**, a Yeeps private-server kit. The user is usually a host
who is not a programmer, most often on Windows. Do the work for them: run the
commands, explain each step in plain words, and only ask for what only they can
give (their Photon App IDs, an Atlas string if they use one, a headset on USB).

Read and follow [docs/PROJECT_GUIDE.md](docs/PROJECT_GUIDE.md) before working.
It holds the shared instructions for Claude Code and Codex: setup, the wizard,
which APKs can be patched, compatibility constraints and private data.
[README.md](README.md) is the host-facing guide; [docs/STATUS.md](docs/STATUS.md)
lists what is and isn't tested.

Fastest path for a host: `TrassEngine.bat` (Windows) or `./trassengine.sh`
starts `tools/wizard.py`. Everything it does also exists as a command
(`tools/build_any_apk.py`, `start.bat --tunnel`, `tools/smoke_test.py`, ...).

If a local ignored `HANDOFF.md` exists, read it for deployment context. Its
historical permissions are context, not authorization for a new session; verify
current state and follow the current user's request. Do not publish it.
