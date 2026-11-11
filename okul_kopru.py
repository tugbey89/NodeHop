#!/usr/bin/env python3
"""
Filecan Okul PC Köprüsü (Bridge Agent)
=====================================
Bu script OKULDAKİ PC'de çalıştırılmak üzere tasarlanmıştır.
- Root yetkisi GEREKTİRMEZ.
- Harici hiçbir kütüphane (pip) gerektirmez, standart Python kütüphaneleriyle çalışır.
- AnyDesk üzerinden 'inbox' klasörüne atılan dosyaları otomatik olarak Cluster'a SCP ile yükler.
- İstenen dosyaları Cluster'dan 'outbox' klasörüne çeker.

Kullanım:
    python3 okul_kopru.py
"""

import os
import sys
import time
import subprocess
import shutil
from pathlib import Path

# Ayarlar (Okuldaki PC ve Cluster bilgileri)
CLUSTER_USER = os.getenv("CLUSTER_USER", "testuser")
CLUSTER_HOST = os.getenv("CLUSTER_HOST", "127.0.0.1")
CLUSTER_PORT = os.getenv("CLUSTER_PORT", "2222") # Standartta 22
REMOTE_TARGET_DIR = os.getenv("REMOTE_DIR", "/") # Cluster'da yüklenecek dizin

BASE_DIR = Path.home() / "filecan_bridge"
INBOX_DIR = BASE_DIR / "inbox"     # Evden AnyDesk ile buraya atılanlar cluster'a yüklenir
OUTBOX_DIR = BASE_DIR / "outbox"   # Cluster'dan çekilenler buraya gelir
PROCESSED_DIR = BASE_DIR / "uploaded"

for d in [INBOX_DIR, OUTBOX_DIR, PROCESSED_DIR]:
    d.mkdir(parents=True, exist_ok=True)

print("=" * 60)
print("🦅 Filecan Okul PC Köprü Scripti Başlatıldı")
print("=" * 60)
print(f"🎯 Hedef Cluster: {CLUSTER_USER}@{CLUSTER_HOST}:{CLUSTER_PORT}")
print(f"📥 Gelen Klasörü (Inbox) : {INBOX_DIR}")
print(f"📤 Giden Klasörü (Outbox): {OUTBOX_DIR}")
print(f"✔ Tamamlananlar         : {PROCESSED_DIR}")
print("-" * 60)
print("💡 Nasıl Kullanılır?")
print("1. Evden AnyDesk dosya transferi ile dosyayı 'inbox' klasörüne atın.")
print("2. Bu script dosyayı görür görmez Cluster'a otomatik aktaracaktır.")
print("3. Çıkmak için Ctrl+C tuşlarına basın.")
print("=" * 60)

def upload_to_cluster(local_file_path):
    filename = os.path.basename(local_file_path)
    print(f"\n[+] Yeni dosya tespit edildi: {filename}")
    print(f"    Cluster'a SCP ile gönderiliyor...")

    # scp komutunu çalıştır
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
            print(f"    ✔ BAŞARILI: {filename} cluster'a aktarıldı!")
            # Yüklenen dosyayı processed klasörüne taşı (inbox temiz kalsın)
            shutil.move(str(local_file_path), str(PROCESSED_DIR / filename))
        else:
            print(f"    ❌ HATA: SCP başarısız oldu:\n{res.stderr}")
    except Exception as e:
        print(f"    ❌ HATA: {e}")

def watch_inbox():
    try:
        while True:
            files = [f for f in INBOX_DIR.iterdir() if f.is_file() and not f.name.endswith(".part") and not f.name.startswith(".")]
            for f in files:
                # AnyDesk dosya kopyalamasını bitirene kadar boyutun sabitlenmesini bekle
                size1 = f.stat().st_size
                time.sleep(1)
                size2 = f.stat().st_size
                if size1 == size2 and size1 > 0:
                    upload_to_cluster(f)

            time.sleep(2)
    except KeyboardInterrupt:
        print("\nKöprü scripti durduruldu.")

if __name__ == "__main__":
    watch_inbox()
