# NodeHop: Remote Cluster & HPC Direct Access Guide

This guide explains how to use **NodeHop** to streamline file transfers to high-performance computing (HPC) clusters behind institution firewalls without slow screen-sharing tools.

---

## 1. The Challenge

* **Firewalls & Restricted Networks:** Universities and research centers protect computational clusters behind internal network segments inaccessible from the external Internet.
* **Legacy Workarounds (Screen Sharing):** Researchers typically connect to a desktop PC inside the lab via screen sharing, and then use that lab PC to reach the cluster.
* **Transfer Friction:** Transferring files through screen-sharing tools is slow, prone to timeouts with large datasets, and requires double storage and copying (Home -> Lab PC -> Cluster).

---

## 2. The NodeHop Solution (SSH Jump Host / ProxyJump)

NodeHop provides native **SSH Jump Host (ProxyJump / Bastion)** support:

```
[Home Computer] ──(SSH Tunnel)──> [Lab/Jump PC (Bastion)] ──(SFTP)──> [Target Cluster]
                                                │
                                  (Files stream purely in-memory;
                                   no disk space consumed on Jump PC)
```

Advantages:
1. Files do not consume storage on the intermediate computer.
2. Direct end-to-end memory streaming between your local system and the cluster.
3. Dual-pane interface with drag-and-drop, multi-selection, and queue management.
4. **Direct in-place editing:** Right-click any file and choose **Edit File (F4)** to edit on the cluster without manual downloading.
5. **Terminal path synchronization:** Click **🧭 Sync Terminal (Ctrl+G)** to immediately navigate NodeHop to the directory where your active SSH terminal shell is working!

---

## 3. Remote Connectivity Options

### Method A: Private Mesh VPN (Recommended)

A **mesh VPN** puts your computers on one private network, usually without opening any ports, even behind NAT. Use any one your institution allows.

1. **Set up the VPN on the Lab PC:**
   - Install it as its documentation describes and join your private network.
   - Note the VPN IP the Lab PC gets (e.g. `100.x.y.z`).

2. **Set up the same VPN on your Home PC:**
   - Join the same private network.
   - You can now reach the Lab PC directly using its VPN IP.

3. **Configure in NodeHop:**
   - Open **Site Manager** (`Ctrl + S`).
   - Create a new site:
     * **Target Host:** Cluster local IP or hostname (e.g. `10.0.0.100` or `cluster.local`).
     * **Target User:** Your cluster login and password/key.
   - Go to the **🔀 Jump Host** tab:
     * Check *"Connect through Intermediate Host (Jump Host / ProxyJump)"*.
     * **Jump Host IP:** The Lab PC VPN IP (`100.x.y.z`).
     * **Jump User / Password:** The Lab PC credentials.
   - Click **Connect**!

---

### Method B: Reverse SSH Tunnel

If you have a public VPS or cloud server:
```bash
ssh -R 2222:cluster_ip:22 user@vps_ip
```
In NodeHop, connect to `vps_ip:2222` to reach the cluster.

---

### Method C: Direct Connection (TRUBA / UHeM)

For supercomputing facilities with direct Internet or VPN access (e.g., TRUBA, UHeM):
1. Open **Site Manager** (`Ctrl + S`).
2. Select your profile.
3. Leave Jump Host unchecked and connect directly.

---

## 4. Local Testing

You can test all NodeHop capabilities locally without an external server:
1. Start the test server:
   ```bash
   ./start_test_server.sh
   ```
2. Launch NodeHop:
   ```bash
   ./run.sh
   ```
3. Open Site Manager (`Ctrl + S`) and choose **Local Test (Localhost / Test Server)**.
