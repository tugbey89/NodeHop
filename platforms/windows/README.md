# NodeHop on Windows — not tested yet

Needs Python 3.10+ from python.org (tick "Add python.exe to PATH") or `uv`.
Double-click `run.bat`, or from a terminal at the repo root:

```bat
platforms\windows\run.bat
```

## Known blockers to check while testing

These parts of the shared code are written for Linux and are the first places to look:

- **App will not start yet:** `nodehop/ui/embedded_terminal.py` imports `fcntl` and `termios`
  at the top, and `nodehop/ui/transfer_widget.py` imports that module. Neither exists on
  Windows, so the import fails. The local shell (`LocalPtyChannel`, `os.openpty`, `setsid`)
  needs a Windows path (e.g. `pywinpty`) or has to be turned off there. The SSH terminal
  itself only uses paramiko and should work once the import is guarded.
- Opening files / folders uses `xdg-open` (`nodehop/ui/local_pane.py`) → `os.startfile`.
- "Open in desktop terminal" tries GNOME/KDE terminals → `wt.exe` / `cmd.exe`.
- `Ctrl+L` (follow the file manager) uses `xprop` and Linux file manager names
  (`nodehop/sftp_engine.py`, `nodehop/utils/formatters.py`).
- Job-finished notifications use `notify-send` (`nodehop/ui/slurm_monitor.py`) →
  `QSystemTrayIcon.showMessage`.
- Terminal font comes from `gsettings` (falls back quietly; fine to leave).
- Agent forwarding for server-to-server copies expects an SSH agent; on Windows that is the
  OpenSSH Authentication Agent service or Pageant.
