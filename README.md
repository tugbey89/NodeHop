# NodeHop — HPC & Multi-Hop SFTP Client

<div align="center">
  <img src="assets/logo.svg" alt="NodeHop logo" width="180" />
  <p><strong>Fast, modern dual-pane SFTP client &amp; HPC workspace with ProxyJump, server-to-server copy, embedded SSH terminal, and live SLURM monitoring.</strong></p>
  <p>Linux · Windows · macOS &nbsp;|&nbsp; Python 3.10+ &nbsp;|&nbsp; PyQt6</p>
  <p><a href="#-features">Features</a> · <a href="#-quick-start">Quick Start</a> · <a href="docs/REMOTE_ACCESS_GUIDE.md">Remote Access Guide</a></p>
</div>

---

**NodeHop** is a cross-platform desktop SFTP client built specifically for researchers, engineers, and computational scientists working with HPC clusters (TRUBA, UHeM, university computing labs, and cloud servers). It combines **multi-hop SSH Jump Host (ProxyJump)** tunneling, **2FA / interactive login**, **server-to-server transfers**, **in-place code editing**, an **embedded SSH/local terminal**, **live SLURM job monitoring**, and a **guided interactive onboarding tour** in one clean interface.

<div align="center">
  <img src="docs/screenshot.png" alt="NodeHop main window: local files on the left, a server on the right" width="860" />
</div>

---

## ✨ Features

### Connections & Multi-Server Workspace
* **Multi-Hop / SSH Jump Host (ProxyJump & Bastion):**
  - Reach internal lab and university clusters through a bastion or lab PC in a single click.
  - Transfers stream purely in memory — files never touch the intermediate computer's disk.
  - **Proxy command** (OpenSSH `ProxyCommand`, with `%h` / `%p` / `%r`) for SOCKS proxies, `ssh -W` chains or custom tunnels, alone or to reach the jump host.
* **Logon Types (per server and per jump host):**
  - **Password**, **SSH Key** (with OpenSSH `<key>-cert.pub` certificates; falls back to the agent and `~/.ssh/id_*`), **SSH Agent** (keys in your SSH agent only), **Ask for password** (asked once, kept in memory, never saved).
  - **Interactive (2FA / verification code)** for clusters with two-factor login: every question of the server (password, one-time code…) is asked in a window. A saved password answers the password question so only the code is typed.
  - Servers that accept the SSH key and *then* ask for a code (`publickey,keyboard-interactive`) are handled with SSH Key / Agent too.
  - Kerberos (GSSAPI) is not supported by the SSH library NodeHop uses; such clusters usually accept Interactive login, and the desktop SSH terminal uses your system `ssh` (and its Kerberos ticket).
* **`~/.ssh/config` Support:**
  - **Import ~/.ssh/config** in the Site Manager adds a site for every `Host` alias.
  - Per site, **Apply ~/.ssh/config** reads `HostName`, `User`, `Port`, `IdentityFile`, `CertificateFile`, `ProxyJump` (multi-hop too) and `ProxyCommand` at every connect, like the `ssh` command.
* **Host Key Verification:**
  - Keys in `~/.ssh/known_hosts` are honored; the key of a new server is stored on first connection.
  - Clusters with several login nodes behind one name can have several keys. When a known server shows a key that is not stored yet, NodeHop shows the fingerprints and asks before trusting it.
* **Multi-Server Connection Tabs (`Ctrl+Shift+T` / `Ctrl+W`):**
  - Open multiple clusters side by side, each in its own independent tab with separate local/remote panes, transfer queue, activity log, SSH terminal, SLURM monitor, and automatic reconnect watchdog.
* **Server-to-Server Copy (Mount a Second Computer on the Left):**
  - Click the **Plug** icon on the left pane to replace your local computer with a second remote server.
  - Copies files **directly server-to-server** using SSH agent forwarding when possible, or relays cleanly in memory otherwise.
* **Site Manager (`Ctrl+S`):**
  - Organize clusters into folder groups, configure per-site local and remote start directories, test connections before saving, and mark favorite clusters to auto-connect at startup (**File → Startup connections…**).
  - **Export & Import** site lists across machines (passwords are left out unless you include them), and restore from automatic timestamped backups.

### File Browsing, Editing & Inspection
* **Dual-Pane Browser with Breadcrumbs & Auto-Refresh:**
  - Drag & drop files and folders between panes, onto parent breadcrumb segments, or directly from your desktop file manager — or copy/paste across panes with `Ctrl+C` / `Ctrl+V`.
  - Drag items onto a folder in the same pane to move them there.
  - Pinned **`..`** parent row stays accessible at the top even in directories with thousands of files, and both panes auto-refresh as files arrive or change.
  - Coming back out of a subfolder shows the list where you left it, with that subfolder selected. A selected folder shows in the footer how many folders and files it holds, without opening it.
  - **Folder sizes on request:** right-click → **Calculate folder size** (or **Calculate sizes of all folders here**) fills the Size column (with `du` on the server, or by reading the folder on this computer), in the background and stoppable. Subfolders up to three levels down are measured in the same run, so their sizes are already there when you open them. The same run finds the newest change anywhere inside each folder; the Modified column then shows it and sorts by it (a folder's own date does not change when a file inside it grows or something changes in a subfolder). Hover the date to see both. Nothing is measured unless you ask, so large cluster file systems are not scanned on every visit. A size shows `~` once the folder has changed since it was measured, and `≥` when some subfolders could not be read.
  - Columns fit their contents and Name takes the room left. Drag a column edge to size it yourself; the widths are kept, also after a restart. Double-click an edge to fit that column again, or right-click the column titles → **Fit columns to contents** for all of them.
* **Per-Server Bookmarks (`Ctrl+B`) & Search in Subfolders (`Ctrl+F`):**
  - Save frequently used folders with one click; remote bookmarks are stored separately per server, and `Ctrl+B` works from anywhere in the window (except inside the terminal).
  - `Ctrl+F` searches by name in the open folder and all its subfolders, or only in the folder you selected in the list. The open folder is narrowed as you type; results from subfolders follow with their location next to the name. On a server `find` does the work there (or the folders are read over SFTP when it has no GNU find). Right-click a result → **Show in its folder**. Hidden files are searched only when they are shown, links to folders are not followed, and the first 5000 matches are listed. `Esc` closes the search.
* **In-Place File Editor (`F4` / `Ctrl+E`):**
  - Edit local or remote files without manual downloading and re-uploading.
  - Syntax highlighting for Python, Bash/Shell/SLURM, C/C++, Fortran, JSON, YAML, and Markdown, plus line numbers, search & replace (`Ctrl+F`), and direct `Ctrl+S` save.
* **Quick Look Preview (`Space`) & Live Logs (`tail -f`):**
  - Press **`Space`** for instant preview of images (PNG, JPG, GIF, WebP, SVG, BMP, ICO with zoom/fit), tabular files (CSV, TSV, tabular DAT with numeric sorting and search) and text files.
  - Text files of any size: the whole file, or **Head / Tail** with a typed line count (like `head -n 100` / `tail -n 100`), read straight from the file (local or remote) without loading all of it. Large files open in Head; **Edit** (`F4`) opens the editor for files up to 20 MB.
  - Right-click any remote `.log`, `.out`, or `.err` file to stream live output with auto-scroll and pause/resume.
* **Open in Latix Lite:** with Latix Lite installed, right-click a structure or trajectory (POSCAR, CONTCAR, XDATCAR, CIF, XYZ, LAMMPS dump…), here or on a server → **Open in Latix Lite**. A file without an extension (`mos2_relaxed`) is recognised by its content. A file on a server is copied to this computer first (above 100 MB only after a question); nothing is written back. Open it again after the calculation went on and the same view is refreshed.
* **Follow live in Latix Lite:** the same menu, for a calculation that is running: NodeHop looks at the file every few seconds over the open connection and Latix Lite shows each new state by itself (of a growing trajectory only the new part is copied). It ends when you press **Stop** or close the structure in Latix Lite, or close the tab.
* **Files from other programs:** `nodehop --send FILE...` (also `run.sh --send FILE...`) hands files to the NodeHop that is open. It asks for the server, the folder and the name; nothing is uploaded before you press **Send**, and an existing file is replaced only after a question.
* **Compare in Latix Lite:** select 2 to 12 structure files, or the folders of several calculations (each stands for its CONTCAR, or its POSCAR while that is empty), right-click → **Compare … structures in Latix Lite**. They open side by side, turn together, and a table shows how the cells and atom positions differ from the one you choose as reference.
* **Analyse in Latix:** with Latix installed, right-click an OUTCAR or a vasprun.xml, here or on a server → **Analyse in Latix**. Latix opens the window that fits the run: MD Analysis, band structure, or energies and forces. From a server the small files beside it (INCAR, KPOINTS, POSCAR, OSZICAR …) are copied with it; nothing is written back.
* **Folders for other programs:** `nodehop --show PLACE` opens the folder of a file and selects it: `/path/file` on this computer, or `Site name:/path/file` (with `--server user@host:port`) on a server. Latix Lite uses it for **File > Open the File's Folder**. A server that is not connected is connected only after a question.
* **Analysis of Calculations (plot the values in output files):**
  - Right-click a file → **Analyze (plot values)**, a folder → **Analyze folder**, or a SLURM job → **Analyze Job Folder**: energy, forces, temperature, pressure, stress, cell, magnetic moment and electronic convergence are found, listed with their last value and plotted. Click the ones you want to see together; point at the plot to read a step.
  - Reads `OUTCAR`, `OSZICAR`, `vasprun.xml`, `XDATCAR` (mean square displacement), `pw.x` output, `log.lammps` and `thermo.out`, on this computer and on servers. On a server the file is searched there and only the values travel, so outputs of several GB are no problem.
  - A short summary (steps, last energy, largest force, whether a relaxation has converged), **Live** for running jobs, and **Save CSV…** / **Save picture…** (PNG, SVG).
* **Remote Archive & Extract:**
  - Compress selected remote files/folders into `.tar.gz` or `.zip` directly on the server, or extract archives in place with one click.
* **One-Click Terminal & File Manager Sync (`Ctrl+G` / `Ctrl+L`):**
  - **Remote (`Ctrl+G`):** Jump straight to your open SSH terminal's current working directory on the cluster (cycles across multiple open terminals), or open a desktop SSH terminal right in the current remote folder.
  - **Local (`Ctrl+L`):** Jump straight to the folder open in your desktop file manager.

### Transfers, Embedded Terminal & HPC / SLURM Tools
* **Resumable Multi-Channel Transfer Queue:**
  - Non-blocking background queue with live progress bars, throughput (MB/s), and ETA.
  - Adaptive concurrency: large files (≥ 100 MB) transfer exclusively for peak speed; small files batch up to 10 in parallel. Interrupted transfers resume automatically from their byte offset.
  - Downloads and uploads ask before replacing existing files or folders: **Overwrite**, **Skip existing** (when only some exist), or **Cancel**.
  - Server-side operations (compress, extract, delete, copy, move) are tracked right alongside transfers.
* **Built-In Interactive Terminal:**
  - Embedded terminal right inside the bottom panel supporting your remote server, a mounted left-side server, **and** a local shell on your computer — all switchable in one tab, with right-click menu, independent color schemes (**View → Terminal colors**) and an adjustable text size (**View → Terminal text size**, or `Ctrl++` / `Ctrl+-` / `Ctrl+0` and `Ctrl`+mouse wheel inside the terminal).
* **Live SLURM Job Monitor & Notifications:**
  - Real-time `squeue -u $USER` tracking, `scontrol` job inspection, right-click actions to jump directly to a job's working directory or open a terminal there, and persistent finished-job history.
  - Click a column title to sort the jobs (again for descending, a third time for `squeue`'s own order): Job ID and Nodes by number, Time as a duration. Running jobs stay above finished ones, and the sort holds across refreshes.
  - Desktop and in-window notifications when jobs start or finish — including **away reports** for jobs that finished while disconnected — all saved in the header **Notification History** bell.
  - Also monitors SLURM jobs on a mounted left-side server when active.
  - Column layout for wide windows, one button that steps through **⇤ Left**, **↔ Spread** (equal gaps, flush at both edges) and **⇥ Right** (spaced as on the left, against the right edge); all three are also on a right-click on the column titles.
* **Running Processes & Scripts:**
  - The **Processes** tab lists your own running processes on this computer, the mounted left-side server, and the remote server: by default only scripts (Python, Bash, R, Julia, Perl, Node…), with CPU, memory, running time and the full command.
  - Jump to a process's working folder, open a terminal there, or see its open files (handy for finding its log); get notified when a script that ran for over a minute ends.
* **HPC Console (`Ctrl+T`) & Remote Disk Quota:**
  - Quick cluster snapshots for `squeue -u $USER`, `sinfo`, `nvidia-smi`, and `df -h`, plus a clickable real-time disk/quota indicator in the status bar.

### Personalization, Onboarding & Updates
* **Interactive 13-Step Onboarding Tutorial (`Help → Interactive Tutorial`, `F1`):**
  - First-run hands-on spotlight tour that highlights real UI controls, lets you try features live, and can be replayed anytime with `F1`.
* **Light / Dark Themes & Custom Accent Colors:**
  - Switch between Light and Dark modes anytime, choose from **10 accent colors** under **View → Accent color**, or keep **"Different every day"** so the interface and desktop/dock launcher icon automatically refresh each weekday.
* **One-Click Self-Update (`Help → Check for updates…`):**
  - Checks GitHub for new commits (also at startup, unless turned off) and updates & restarts NodeHop in one click. Needs Git and a cloned copy; nothing is changed if you have uncommitted local edits or your own commits.

---

## ⌨️ Keyboard Shortcuts

| Shortcut | Action |
| :--- | :--- |
| `Ctrl+S` | Open Site Manager |
| `Ctrl+Shift+T` / `Ctrl+W` | New connection tab / Close current tab |
| `Ctrl+Shift+D` / `Ctrl+Q` | Disconnect / Quit |
| `Ctrl+C` / `Ctrl+V` | Copy / Paste files within or across panes |
| `Backspace` / `Alt+Up` | Go to the parent folder |
| `Ctrl+B` | Open Bookmarks for the active pane (per-server on remote) |
| `Ctrl+F` | Search in this folder and all subfolders |
| `Ctrl+Shift+L` | Edit path bar directly |
| `F4` / `Ctrl+E` | Edit selected file in place |
| `Space` | Quick Look preview (images, CSV/TSV/DAT tables, head / tail of large files) |
| `F2` / `Delete` | Rename / Delete selected items |
| `Ctrl+Shift+N` / `Ctrl+Alt+N` | Create new folder / Create new file |
| `Ctrl+G` | Remote: jump to open SSH terminal folder |
| `Ctrl+L` | Local: jump to desktop file manager folder |
| `Ctrl+T` | Open HPC & SLURM console |
| `Ctrl++` / `Ctrl+-` / `Ctrl+0` | Terminal: larger / smaller / default text size (also `Ctrl`+mouse wheel) |
| `Ctrl+H` / `F5` | Toggle hidden files / Refresh both panes |
| `F1` | Start or replay the Interactive Tutorial |

---

## 🚀 Quick Start

### 1. Get NodeHop

**Ready-made packages** (no Python needed): download the file for your system from the [latest release](https://github.com/tugbey89/NodeHop/releases/latest):

| System | File | Start |
| :--- | :--- | :--- |
| Linux (x86-64) | `NodeHop-…-linux-x86_64.AppImage` | `chmod +x` the file, then run it |
| Windows (x86-64) | `NodeHop-…-windows-x86_64.zip` | unzip, run `NodeHop.exe` |
| macOS (Apple silicon) | `NodeHop-…-macos-arm64.zip` | unzip, open `NodeHop.app` |
| macOS (Intel) | `NodeHop-…-macos-x86_64.zip` | unzip, open `NodeHop.app` |

The packages are not signed, so Windows and macOS warn at the first start (Windows: **More info → Run anyway**; macOS: try to open the app once, then **System Settings → Privacy & Security → Open Anyway**). A package does not update itself; download the newer one from the releases page. `SHA256SUMS.txt` holds the checksums.

**From source** (updates itself from GitHub): you need **Python 3.10+** and **Git**.

```bash
git clone https://github.com/tugbey89/NodeHop.git
cd NodeHop
```

The launcher below creates a `.venv` and installs everything in [requirements.txt](requirements.txt) into it on first run.

---

### 2. Launch NodeHop

**Linux:**
```bash
./platforms/linux/run.sh
```
Or install a desktop launcher once with `./platforms/linux/install_desktop.sh` and launch **NodeHop** from your application menu.

**Windows** (experimental):
Double-click `platforms\windows\run.bat` or run it from a terminal:
```bat
platforms\windows\run.bat
```
See [platforms/windows/README.md](platforms/windows/README.md) for Windows details (including taskbar pinning).

**macOS** (experimental, not yet verified on a real Mac):
```bash
./platforms/macos/run.command
```
See [platforms/macos/README.md](platforms/macos/README.md) for macOS details.

See [platforms/README.md](platforms/README.md) for per-OS launcher notes.

---

### 3. Connect to a Cluster

1. Launch **NodeHop** (on first run, you can take the 2-minute interactive tour or press `F1` anytime).
2. Click **Site Manager** in the header (or press `Ctrl+S`).
3. Pick an existing/imported profile, or create a new one (enable **Jump Host** if your cluster sits behind a bastion or lab PC — see [docs/REMOTE_ACCESS_GUIDE.md](docs/REMOTE_ACCESS_GUIDE.md)).
4. Click **Connect**.

---

### 4. Local Testing

To try NodeHop without an external cluster, launch it once (so the dependencies are installed), then start the test server in another terminal:

| System | Command |
| :--- | :--- |
| Linux | `./start_test_server.sh` |
| Windows | `platforms\windows\start_test_server.bat` |
| macOS | `./platforms/macos/start_test_server.command` |

Then open **Site Manager (`Ctrl+S`)** and connect to **"Local Test (Localhost / Test Server)"**.

---

## 🔒 Settings & Saved Passwords

Settings and saved sites are kept in `~/.config/nodehop/` on every system. Saved passwords and key passphrases go to the **password vault of your operating system** (Secret Service such as GNOME Keyring or KWallet on Linux, Credential Manager on Windows, Keychain on macOS); `sites.json` and its automatic backups hold only references to them. Passwords saved by older versions are moved there, backups included, the first time NodeHop starts.

* **No vault, or it refuses a password:** passwords stay unencrypted in `sites.json`, and NodeHop tells you and lets you choose: try again, keep them, or don't save passwords.
* **Locked vault:** nothing is lost; unlock it and press **Try again**.
* **Another computer:** copying `sites.json` does not bring the passwords along. Use **Export…** with *Include passwords* (a plain text file, delete it after importing).
* **Desktop terminal:** with `sshpass` installed, NodeHop hands a saved password over through a one-time pipe; it is not written to a file.
* To keep nothing saved at all, use **SSH Agent**, **Ask for password**, or **Interactive** without a saved password.

Updating an existing installation: run `pip install -r requirements.txt` in its `.venv` once (or `uv pip install -r requirements.txt`) to get the `keyring` package.

---

## 📄 License

NodeHop is free software under the [GNU General Public License, version 3 or later](LICENSE), and comes without any warranty. The licenses of the included and required components are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
