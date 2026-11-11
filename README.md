# 🌐 NodeHop - HPC & Multi-Hop SFTP Dosya Transfer İstemcisi

<div align="center">
  <img src="assets/tactical_jump_logo.jpg" alt="NodeHop Logo" width="160" style="border-radius: 32px;" />
  <p><strong>Ağlar, güvenlik duvarları ve düğümler arasında kesintisiz sıçrama (Multi-Hop SFTP).</strong></p>
</div>

---

**NodeHop**, özellikle üniversite, araştırma enstitüleri ve HPC kümeleriyle (TRUBA, UHeM, yerel küme sunucuları) çalışan araştırmacılar için geliştirilmiş; çift panelli (FileZilla konforunda) ve dahili **SSH Jump Host (ProxyJump / Node-Hop)** mimarisine sahip modern bir SFTP dosya transfer istemcisidir.

---

## ✨ Neden NodeHop?

* **Düğümler Arası Sıçrama (Multi-Hop / Jump Host):**
  - Dış dünyaya kapalı olan okul ve laboratuvar cluster'larına, ara bir bilgisayar (Bastion / Jump Host) üzerinden **tek tıkla doğrudan** bağlanır.
  - Dosyalar ara bilgisayarda yer kaplamaz; doğrudan bellek üzerinden eviniz ile hedef küme arasında akar.
* **FileZilla Konforunda Çift Panel:**
  - Sol panelde yerel bilgisayarınız, sağ panelde uzak küme dizinleri.
  - Sürükle-bırak, çift tıklama ve çoklu seçim desteği.
* **Otomatik FileZilla Entegrasyonu:**
  - Bilgisayarınızdaki mevcut FileZilla kayıtlarını (`sitemanager.xml`) otomatik algılar ve tüm sunucu/şifre ayarlarınızı NodeHop'a aktarır.
* **HPC & SLURM Konsolu (`Ctrl + T`):**
  - Kümedeki işlerinizi takip etmek için yerleşik terminal araçları:
    - `squeue -u $USER` (Aktif işleriniz)
    - `sinfo` (Küme ve bölüm durumları)
    - `nvidia-smi` (GPU bellek ve kullanım durumları)
    - `df -h` (Disk kotaları)
* **Arka Plan Transfer Kuyruğu:**
  - Büyük veri setleri aktarılırken donmayan çok kanallı transfer motoru, hız göstergesi (MB/s) ve kalan süre hesaplama.
* **Modern Açık / Koyu Tema Desteği:**
  - Göz yormayan açık (Light) ve koyu (Dark) tema seçenekleri.

---

## 🚀 Hızlı Başlangıç

### 1. Başlatma

Terminalde tek komutla çalıştırabilirsiniz:
```bash
cd /path/to/NodeHop
./run.sh
```
Ayrıca Ubuntu / GNOME uygulama menünüzden **NodeHop** simgesine tıklayarak da açabilirsiniz.

---

### 2. UHeM veya TRUBA'ya Bağlanma

1. NodeHop'u açın.
2. Sol üstteki **🗂 Siteler** butonuna basın (veya `Ctrl + S`).
3. FileZilla'dan otomatik aktarılan **`UHeM_your_username`** veya **`Truba_your_username`** profilini seçin.
4. **🚀 Bağlan** butonuna tıklayın!

---

### 3. Kendi Bilgisayarınızda Test Etme

Harici bir sunucuya bağlanmadan önce yerel test sunucusunu çalıştırarak deneyebilirsiniz:
```bash
./start_test_server.sh
```
Ardından NodeHop Site Yöneticisinden **"Yerel Test (Localhost)"** profiliyle anında bağlanabilirsiniz.
