# NodeHop on macOS — not tested yet

Needs Python 3.10+ (python.org installer or `brew install python`) or `uv`.
Double-click `run.command` in Finder (the first time: right-click → Open, to get past
Gatekeeper), or from Terminal at the repo root:

```bash
./platforms/macos/run.command
```

## Known blockers to check while testing

macOS has `fcntl`, `termios` and `os.openpty`, so the app and the local shell should start.
These parts are Linux-specific and will need a macOS path:

- `setsid` is not installed on macOS; the code already falls back to running the shell
  directly (`nodehop/ui/embedded_terminal.py`) — check that job control works.
- Opening files / folders uses `xdg-open` (`nodehop/ui/local_pane.py`) → `open`.
- "Open in desktop terminal" tries GNOME/KDE terminals → `open -a Terminal <folder>`.
- `Ctrl+L` (follow the file manager) uses `xprop` and Linux file manager names → Finder via
  AppleScript (`osascript`).
- Job-finished notifications use `notify-send` (`nodehop/ui/slurm_monitor.py`) → `osascript`
  `display notification`, or `QSystemTrayIcon`.
- Dock icon recolouring (`nodehop/ui/brand.py`) only touches a Linux `.desktop` launcher and
  quietly does nothing on macOS. A real `.app` bundle (e.g. with PyInstaller or py2app) would
  be a later step.
