# NodeHop on Windows

Requires **Python 3.10+** from [python.org](https://www.python.org/downloads/) (tick **"Add python.exe to PATH"**) or `uv`.

Double-click `run.bat`, or run from a terminal at the repo root:

```bat
platforms\windows\run.bat
```

On first run, `run.bat` creates `.venv`, installs the dependencies from `requirements.txt` (including `pywinpty` for the embedded Windows local terminal), and launches NodeHop.

To run with a console window attached (for troubleshooting):

```bat
platforms\windows\run.bat --console
```

To start the local test SFTP server on `127.0.0.1:2222`:

```bat
platforms\windows\start_test_server.bat
```

## Windows Notes

- **Embedded Terminal:** Both the remote SSH terminal and the local Windows shell (PowerShell / cmd.exe via ConPTY / `pywinpty`) work inside the bottom **SSH Terminal** tab.
- **Desktop Terminal:** Opening an external SSH or local terminal uses Windows Terminal (`wt.exe`) when installed, falling back to PowerShell or `cmd.exe`. External SSH sessions use Windows' built-in OpenSSH client (`ssh.exe`).
- **File Explorer Integration:** Opening files/folders uses Windows Shell (`os.startfile` / `explorer.exe /select`), `Ctrl+L` detects open Windows File Explorer windows/tabs, and the local path bar includes a drive switcher (`C:\`, `D:\`, …).
- **FileZilla Import:** Automatically checks `%APPDATA%\FileZilla\sitemanager.xml`.
- **Notifications:** SLURM job-finished notifications use native Windows toast notifications via `QSystemTrayIcon`.
- **Taskbar Pinning:** NodeHop registers its own Windows AppUserModelID, relaunch command, and multi-resolution icon (`assets\icons\nodehop.ico`) on the main window so right-clicking the taskbar button and choosing **Pin to taskbar** pins NodeHop with its own icon (not Python's) and launches without a console window.
- **Direct Server-to-Server Copy:** Uses SSH agent forwarding via the Windows OpenSSH Authentication Agent service or Pageant.
