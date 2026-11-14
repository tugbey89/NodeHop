#!/usr/bin/env python3
"""
NodeHop Lab/School PC Bridge Agent
===================================
Designed to run on an intermediate lab/school computer behind a firewall.
- Requires NO root permissions.
- Requires NO external pip packages (uses standard Python library).
- Watches the 'inbox' directory and automatically SCPs incoming files to the cluster.
- Enables two-way synchronization via intermediate hosts.

Usage:
    python3 okul_kopru.py
"""

import os
import sys
import time
import subprocess
import shutil
from pathlib import Path

# Settings (Lab PC and Cluster configuration)
CLUSTER_USER = os.getenv("CLUSTER_USER", "testuser")
CLUSTER_HOST = os.getenv("CLUSTER_HOST", "127.0.0.1")
CLUSTER_PORT = os.getenv("CLUSTER_PORT", "2222") # Default 22
REMOTE_TARGET_DIR = os.getenv("REMOTE_DIR", "/") # Target directory on cluster

BASE_DIR = Path.home() / "nodehop_bridge"
INBOX_DIR = BASE_DIR / "inbox"     # Files placed here will be uploaded to cluster
OUTBOX_DIR = BASE_DIR / "outbox"   # Files pulled from cluster arrive here
PROCESSED_DIR = BASE_DIR / "uploaded"

for d in [INBOX_DIR, OUTBOX_DIR, PROCESSED_DIR]:
    d.mkdir(parents=True, exist_ok=True)

print("=" * 60)
print("🦅 NodeHop Lab PC Bridge Agent Started")
print("=" * 60)
print(f"🎯 Target Cluster: {CLUSTER_USER}@{CLUSTER_HOST}:{CLUSTER_PORT}")
print(f"📥 Inbox Directory : {INBOX_DIR}")
print(f"📤 Outbox Directory: {OUTBOX_DIR}")
print(f"✔ Uploaded Archive : {PROCESSED_DIR}")
print("-" * 60)
print("💡 How to use:")
print("1. Transfer files to the 'inbox' folder using AnyDesk or shared folder.")
print("2. The script will automatically upload newly settled files to the Cluster.")
print("3. Press Ctrl+C to stop.")
print("=" * 60)

def upload_to_cluster(local_file_path):
    filename = os.path.basename(local_file_path)
    print(f"\n[+] New file detected: {filename}")
    print(f"    Uploading to cluster via SCP...")

    cmd = [
        "scp",
        "-P", str(CLUSTER_PORT),
        "-o", "StrictHostKeyChecking=no",
        "-o", "UserKnownHostsFile=/dev/null",
        str(local_file_path),
        f"{CLUSTER_USER}@{CLUSTER_HOST}:{REMOTE_TARGET_DIR}"
    ]

    try:
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode == 0:
            print(f"    ✔ SUCCESS: {filename} transferred to cluster!")
            # Move uploaded file to processed archive
            shutil.move(str(local_file_path), str(PROCESSED_DIR / filename))
        else:
            print(f"    ❌ ERROR: SCP failed:\n{res.stderr}")
    except Exception as e:
        print(f"    ❌ ERROR: {e}")

def watch_inbox():
    try:
        while True:
            files = [f for f in INBOX_DIR.iterdir() if f.is_file() and not f.name.endswith(".part") and not f.name.startswith(".")]
            for f in files:
                # Wait until file size is stable (finished copying)
                try:
                    size1 = f.stat().st_size
                    time.sleep(1)
                    size2 = f.stat().st_size
                except OSError:
                    continue
                if size1 == size2:
                    upload_to_cluster(f)

            time.sleep(2)
    except KeyboardInterrupt:
        print("\nBridge agent terminated.")

if __name__ == "__main__":
    watch_inbox()
