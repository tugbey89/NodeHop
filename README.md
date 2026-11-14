# 🌐 NodeHop - HPC & Multi-Hop SFTP File Transfer Client

<div align="center">
  <img src="assets/logo.svg" alt="NodeHop logo" width="200" />
  <p><strong>Seamless multi-hop file transfer across networks, firewalls, and HPC clusters.</strong></p>
</div>

---

**NodeHop** is a modern, dual-pane SFTP client engineered specifically for researchers, engineers, and scientists working with HPC clusters (TRUBA, UHeM, university computing labs, cloud servers). It features built-in **SSH Jump Host (ProxyJump / Node-Hop)** support, in-place file editing without downloading, and one-click active terminal synchronization.

---

## ✨ Features

* **Multi-Hop / SSH Jump Host (ProxyJump / Bastion):**
  - Connect directly to internal lab and university clusters through an intermediate bastion or lab PC in a single click.
  - Files do not touch the intermediate computer's disk; transfers stream purely in-memory between your local machine and the destination cluster.
* **Dual-Pane Browser (FileZilla Style):**
  - Local computer on the left, remote cluster on the right.
  - Multi-selection, drag-and-drop, path bar, and keyboard shortcuts.
* **Direct In-Place File Editing with Syntax Highlighting (Remote & Local):**
  - Right-click any file and select **Edit (F4)** or press **Space** to view and edit files without manual downloading.
  - Multi-language syntax highlighting for Python, Bash/Shell/SLURM, C/C++, Fortran, JSON, YAML, and Markdown.
  - Line numbers, search and replace (`Ctrl+F`), dirty-state tracking, and direct Ctrl+S remote/local saving.
* **Live Streaming Output / Logs (`tail -f`):**
  - Right-click any remote log or output file (`.log`, `.out`, `.err`) to open a live streaming tail viewer with auto-scroll and pause/resume.
* **Quick Look / Space Preview:**
  - Press **Space** on any file: instant preview for images (PNG, JPG, SVG, BMP) with zoom/fit, or tabular data (CSV, TSV) with interactive sorting and search.
* **Directory Comparison & Two-Way Sync (`Ctrl + D`):**
  - Visual directory diff tool comparing local and remote directories, color-coded differences, and selective upload/download synchronization.
* **Embedded Interactive SSH Terminal:**
  - Dedicated interactive shell session tab right inside NodeHop's bottom panel.
* **SLURM Job Monitor Tab:**
  - Real-time tracking of your active jobs (`squeue -u $USER`), execution time, nodes, job details, cancellation (`scancel`), and desktop notification on job completion.
* **Remote Archive & Extract:**
  - Compress selected remote files/folders to `.tar.gz` or `.zip` directly on the server, or extract archives in place with one click.
* **Folder Bookmarks & Favorites (`Ctrl + B`):**
  - Save frequently accessed local and remote paths for 1-click navigation.
* **Instant Row Filter Bar (`Ctrl + F`):**
  - Quickly filter large file listings as you type, keeping the parent directory row pinned on top.
* **Remote Disk Quota & Usage:**
  - Real-time disk and quota utilization indicator on the status bar.
* **Active Terminal & File Manager Synchronization:**
  - Remote: **`Ctrl + G`** jumps to your open SSH terminal's working directory on the cluster (cycles if multiple are open).
  - Local: **`Ctrl + L`** jumps to the directory open in your desktop file manager (Nautilus/Dolphin).
* **Resumable Transfers & Adaptive Concurrency:**
  - Large files ($\ge$ 100 MB) transfer exclusively for maximum throughput; small files batch up to 10 in parallel.
  - Automatic offset-based resume for interrupted transfers.
* **Automatic FileZilla Site Import:**
  - Automatically detects and imports existing sites and credentials from FileZilla's `sitemanager.xml`.
* **HPC & SLURM Tools Console (`Ctrl + T`):**
  - Monitor cluster workload with built-in commands:
    - `squeue -u $USER` (My active jobs)
    - `sinfo` (Cluster partitions & node states)
    - `nvidia-smi` (GPU utilization & memory)
    - `df -h` (Disk space & quotas)
* **Multi-Channel Background Transfer Queue:**
  - Non-blocking asynchronous transfers with real-time speed (MB/s), progress bars, and ETA calculations.
* **Modern Themes:**
  - Clean Light and Dark theme modes with instant switching.

---

## 🚀 Quick Start

### 1. Launch NodeHop

Launch from the terminal on Linux:
```bash
./platforms/linux/run.sh
```
Or install the launcher once with `./platforms/linux/install_desktop.sh` and open **NodeHop** from your desktop application launcher.

Windows (`platforms\windows\run.bat`) and macOS (`platforms/macos/run.command`) launchers are in [platforms/](platforms/README.md); they are not tested yet.

---

### 2. Connecting to Clusters (UHeM, TRUBA, Lab Clusters)

1. Open NodeHop.
2. Click **🗂 Sites** on the top toolbar (or press `Ctrl + S`).
3. Select an existing or imported profile, or create a new profile with Jump Host enabled.
4. Click **🚀 Connect**!

---

### 3. Local Testing

To test NodeHop without external servers:
```bash
./start_test_server.sh
```
Then open Site Manager in NodeHop and select **"Local Test (Localhost / Test Server)"**.
