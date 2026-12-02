# NodeHop — HPC & Multi-Hop SFTP Client

<div align="center">
  <img src="assets/logo.svg" alt="NodeHop logo" width="180" />
  <p><strong>Fast, modern dual-pane SFTP client &amp; HPC workspace with ProxyJump, server-to-server copy, embedded SSH terminal, and live SLURM monitoring.</strong></p>
</div>

---

**NodeHop** is a cross-platform desktop SFTP client built specifically for researchers, engineers, and computational scientists working with HPC clusters (TRUBA, UHeM, university computing labs, and cloud servers). It combines **multi-hop SSH Jump Host (ProxyJump)** tunneling, **server-to-server transfers**, **in-place code editing**, an **embedded SSH/local terminal**, **live SLURM job monitoring**, and a **guided interactive onboarding tour** in one clean interface.

---

## ✨ Features

### Connections & Multi-Server Workspace
* **Multi-Hop / SSH Jump Host (ProxyJump & Bastion):**
  - Reach internal lab and university clusters through a bastion or lab PC in a single click.
  - Transfers stream purely in memory — files never touch the intermediate computer's disk.
  - **Proxy command** (OpenSSH `ProxyCommand`, with `%h` / `%p` / `%r`) for SOCKS proxies, `ssh -W` chains or custom tunnels, alone or to reach the jump host.
* **Logon Types (per server and per jump host):**
  - **Password**, **SSH Key** (with OpenSSH `<key>-cert.pub` certificates; falls back to the agent and `~/.ssh/id_*`), **SSH Agent** (ssh-agent / Pageant only), **Ask for password** (asked once, kept in memory, never saved).
  - **Interactive (2FA / verification code)** for clusters with two-factor login: every question of the server (password, one-time code, Duo…) is asked in a window. A saved password answers the password question so only the code is typed.
  - Servers that accept the SSH key and *then* ask for a code (`publickey,keyboard-interactive`) are handled with SSH Key / Agent too.
  - Kerberos (GSSAPI) is not supported by the SSH library (Paramiko 4+); such clusters usually accept Interactive login, and the desktop SSH terminal uses your system `ssh` (and its Kerberos ticket).
* **`~/.ssh/config` Support:**
  - **Import ~/.ssh/config** in the Site Manager adds a site for every `Host` alias.
  - Per site, **Apply ~/.ssh/config** reads `HostName`, `User`, `Port`, `IdentityFile`, `CertificateFile`, `ProxyJump` (multi-hop too) and `ProxyCommand` at every connect, like the `ssh` command.
* **Multi-Server Connection Tabs (`Ctrl+Shift+T` / `Ctrl+W`):**
  - Open multiple clusters side by side, each in its own independent tab with separate local/remote panes, transfer queue, activity log, SSH terminal, SLURM monitor, and automatic reconnect watchdog.
* **Server-to-Server Copy (Mount a Second Computer on the Left):**
  - Click the **Plug** icon on the left pane to replace your local computer with a second remote server.
  - Copies files **directly server-to-server** using SSH agent forwarding when possible, or relays cleanly in memory otherwise.
* **Site Manager (`Ctrl+S`):**
  - Organize clusters into folder groups, configure per-site local and remote start directories, test connections before saving, and mark favorite clusters to auto-connect at startup (**File → Startup connections…**).
  - **Export & Import** site lists across machines, restore from automatic timestamped backups, and **auto-import** existing profiles from FileZilla (`sitemanager.xml`, including its Ask for password / Interactive / Key file logon types).

### File Browsing, Editing & Inspection
* **Dual-Pane Browser with Breadcrumbs & Auto-Refresh:**
  - Drag & drop files and folders between panes, onto parent breadcrumb segments, or directly from your desktop file manager — or copy/paste across panes with `Ctrl+C` / `Ctrl+V`.
  - Pinned **`..`** parent row stays accessible at the top even in directories with thousands of files, and both panes auto-refresh as files arrive or change.
* **Per-Server Bookmarks (`Ctrl+B`) & Instant Row Filter (`Ctrl+F`):**
  - Save frequently used folders with one click; remote bookmarks are stored separately per server, and `Ctrl+B` works from anywhere in the window (except inside the terminal).
  - Filter large directories live as you type (`Ctrl+F`, press `Esc` to clear).
* **In-Place File Editor (`F4` / `Ctrl+E`):**
  - Edit local or remote files without manual downloading and re-uploading.
  - Syntax highlighting for Python, Bash/Shell/SLURM, C/C++, Fortran, JSON, YAML, and Markdown, plus line numbers, search & replace (`Ctrl+F`), and direct `Ctrl+S` save.
* **Quick Look Preview (`Space`) & Live Logs (`tail -f`):**
  - Press **`Space`** for instant preview of images (PNG, JPG, SVG, BMP with zoom/fit) and tabular files (CSV, TSV with numeric sorting and search).
  - Right-click any remote `.log`, `.out`, or `.err` file to stream live output with auto-scroll and pause/resume.
* **Remote Archive & Extract:**
  - Compress selected remote files/folders into `.tar.gz` or `.zip` directly on the server, or extract archives in place with one click.
* **One-Click Terminal & File Manager Sync (`Ctrl+G` / `Ctrl+L`):**
  - **Remote (`Ctrl+G`):** Jump straight to your open SSH terminal's current working directory on the cluster (cycles across multiple open terminals), or open a desktop SSH terminal right in the current remote folder.
  - **Local (`Ctrl+L`):** Jump straight to the folder open in your desktop file manager (Nautilus, Dolphin, Finder, Explorer).

### Transfers, Embedded Terminal & HPC / SLURM Tools
* **Resumable Multi-Channel Transfer Queue:**
  - Non-blocking background queue with live progress bars, throughput (MB/s), and ETA.
  - Adaptive concurrency: large files (≥ 100 MB) transfer exclusively for peak speed; small files batch up to 10 in parallel. Interrupted transfers resume automatically from their byte offset.
  - Server-side operations (compress, extract, delete, copy) are tracked right alongside transfers.
* **Built-In Interactive Terminal:**
  - Embedded terminal right inside the bottom panel supporting your remote server, a mounted left-side server, **and** a local shell on your computer — all switchable in one tab, with right-click menu and independent color schemes (**View → Terminal colors**).
* **Live SLURM Job Monitor & Notifications:**
  - Real-time `squeue -u $USER` tracking, `scontrol` job inspection, right-click actions to jump directly to a job's working directory or open a terminal there, and persistent finished-job history.
  - In-window toast notifications when jobs start or finish — including **away reports** for jobs that finished while disconnected — all saved in the header **Notification History** bell.
  - Also monitors SLURM jobs on a mounted left-side server when active.
* **HPC Console (`Ctrl+T`) & Remote Disk Quota:**
  - Quick cluster snapshots for `squeue -u $USER`, `sinfo`, `nvidia-smi`, and `df -h`, plus a clickable real-time disk/quota indicator in the status bar.

### Personalization, Onboarding & Updates
* **Interactive 13-Step Onboarding Tutorial (`Help → Interactive Tutorial`, `F1`):**
  - First-run hands-on spotlight tour that highlights real UI controls, lets you try features live, and can be replayed anytime with `F1`.
* **Light / Dark Themes & Custom Accent Colors:**
  - Switch between Light and Dark modes anytime, choose from **10 accent colors** under **View → Accent color**, or keep **"Different every day"** so the interface and desktop/dock launcher icon automatically refresh each weekday.
* **One-Click Self-Update (`Help → Check for updates…`):**
  - Checks GitHub for newer releases and updates & restarts NodeHop in one click (safely skipping updates if you have uncommitted local edits).

---

## ⌨️ Keyboard Shortcuts

| Shortcut | Action |
| :--- | :--- |
| `Ctrl+S` | Open Site Manager |
| `Ctrl+Shift+T` / `Ctrl+W` | New connection tab / Close current tab |
| `Ctrl+B` | Open Bookmarks for the active pane (per-server on remote) |
| `Ctrl+F` | Toggle instant row filter bar |
| `Ctrl+Shift+L` | Edit path bar directly |
| `F4` / `Ctrl+E` | Edit selected file in place |
| `Space` | Quick Look preview (images & CSV/TSV tables) |
| `F2` / `Delete` | Rename / Delete selected items |
| `Ctrl+Shift+N` / `Ctrl+Alt+N` | Create new folder / Create new file |
| `Ctrl+G` | Remote: jump to open SSH terminal folder |
| `Ctrl+L` | Local: jump to desktop file manager folder |
| `Ctrl+T` | Open HPC & SLURM console |
| `Ctrl+H` / `F5` | Toggle hidden files / Refresh both panes |
| `F1` | Start or replay the Interactive Tutorial |

---

## 🚀 Quick Start

### 1. Launch NodeHop

**Linux:**
```bash
./platforms/linux/run.sh
```
Or install a desktop launcher once with `./platforms/linux/install_desktop.sh` and launch **NodeHop** from your application menu.

**Windows:**
Double-click `platforms\windows\run.bat` or run it from a terminal:
```bat
platforms\windows\run.bat
```
See [platforms/windows/README.md](platforms/windows/README.md) for Windows details (including taskbar pinning).

**macOS:**
```bash
./platforms/macos/run.command
```
See [platforms/README.md](platforms/README.md) for per-OS launcher notes.

---

### 2. Connect to a Cluster

1. Launch **NodeHop** (on first run, you can take the 2-minute interactive tour or press `F1` anytime).
2. Click **Site Manager** in the header (or press `Ctrl+S`).
3. Pick an existing/imported profile, or create a new one (enable **Jump Host** if your cluster sits behind a bastion or lab PC — see [docs/REMOTE_ACCESS_GUIDE.md](docs/REMOTE_ACCESS_GUIDE.md)).
4. Click **Connect**.

---

### 3. Local Testing

To try NodeHop locally without connecting to an external cluster:
```bash
./start_test_server.sh
```
Then open **Site Manager (`Ctrl+S`)** and connect to **"Local Test (Localhost / Test Server)"**.
