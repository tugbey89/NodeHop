# NodeHop on macOS (implemented, pending real-Mac verification)

Requires **Python 3.10+** from [python.org](https://www.python.org/downloads/) or `brew install python`, or `uv`.

Double-click `run.command` in Finder (the first time: right-click → Open to get past Gatekeeper), or run from Terminal at the repo root:

```bash
chmod +x platforms/macos/run.command
./platforms/macos/run.command
```

To start the local test SFTP server on `127.0.0.1:2222`:

```bash
./platforms/macos/start_test_server.command
```

## macOS Support Details

- **Embedded Terminal:** Uses macOS POSIX PTY (`os.openpty` + `os.setsid()` + `TIOCSCTTY` for job control / `Ctrl+C`), defaults to `/bin/zsh`, uses `SF Mono` / `Menlo` / `Monaco`, supports `Cmd+C` / `Cmd+V`, and resolves the local shell's working directory via `lsof`.
- **Desktop Terminal:** Opening a local or remote SSH session in a desktop terminal launches **Terminal.app** (`open -a Terminal`).
- **Finder Integration:** Opening files/folders uses `open` and `open -R` (Reveal in Finder), and `Ctrl+L` detects open Finder windows via AppleScript (`osascript`).
- **Notifications:** SLURM job-finished notifications use native macOS notifications via `osascript` (with `QSystemTrayIcon` fallback).
- **Dock Icon & `.app` Bundle:** The running window sets its icon via Qt (`app.setWindowIcon`); packaging as a standalone `.app` bundle (PyInstaller / py2app) is a separate future step.
