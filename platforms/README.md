# Platform launchers

NodeHop's code (`main.py`, `nodehop/`, `assets/`) is shared by every operating system and
stays at the repo root. Each folder here holds only what is specific to one OS: how to start
the app, install a launcher, and notes on what still needs work there.

| Folder     | Status        | Start with                          |
|------------|---------------|-------------------------------------|
| `linux/`   | Working       | `platforms/linux/run.sh`            |
| `windows/` | Experimental  | `platforms\windows\run.bat`         |
| `macos/`   | Experimental  | `platforms/macos/run.command`       |

All three create the same `.venv` at the repo root on first run and install
`requirements.txt` into it.
