# 🌐 NodeHop - HPC & Multi-Hop SFTP File Transfer Client

<div align="center">
  <img src="assets/tactical_jump_logo.jpg" alt="NodeHop Logo" width="160" style="border-radius: 32px;" />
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
* **Direct In-Place File Editing (Remote & Local):**
  - Right-click any file and select **Edit File (F4)** to view and edit files without manual downloading.
  - Built-in editor with syntax-friendly monospace font, line numbers, search and replace (Ctrl+F), and dirty-state tracking.
  - Saves directly to the remote server or local disk with Ctrl+S.
* **Active Terminal Path Synchronization (`Ctrl + G`):**
  - If you have an active SSH terminal open to the cluster (or local terminal), click **🧭 Sync Terminal** to instantly navigate NodeHop to the directory where your terminal is currently located.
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

Launch directly from the terminal:
```bash
./run.sh
```
Or install the launcher once with `./install_desktop.sh` and open **NodeHop** from your desktop application launcher.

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
