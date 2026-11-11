# 🦅 Filecan - HPC & SFTP Dosya Transfer İstemcisi

**Filecan**, özellikle üniversite ve araştırma kümelerine (TRUBA, UHeM, yerel HPC kümeleri) çalışan araştırmacılar için tasarlanmış modern, çift panelli (FileZilla tarzı) ve dahili **SSH Jump Host (ProxyJump)** destekli bir SFTP dosya transfer uygulamasıdır.

---

## ✨ Öne Çıkan Özellikler

- **FileZilla Benzeri Çift Panelli Arayüz:**
  - Sol panelde yerel bilgisayarınızın dosyaları.
  - Sağ panelde uzak sunucunun / cluster'ın dosyaları.
  - Sürükle-bırak, çift tıklama veya sağ tık ile hızlı dosya yükleme/indirme.
- **Dahili Jump Host (ProxyJump / Bastion) Desteği:**
  - Dışarıya kapalı olan okul cluster'larına, laboratuvardaki ara bir PC (veya Tailscale IP'si) üzerinden **tek tıkla doğrudan** bağlanabilme.
  - Dosyalar ara bilgisayarda depolanmaz, doğrudan hafızadan ev bilgisayarınız ile cluster arasında akar.
- **Kuyruk ve Arka Plan Transfer Yöneticisi:**
  - Büyük dosyalar (veri setleri, checkpoint'ler) aktarılırken arayüz kesinlikle donmaz.
  - Hız göstergesi (MB/s), kalan süre (ETA), ilerleme çubuğu ve iptal etme desteği.
- **HPC & SLURM Araçları (Ctrl + T):**
  - Uzak cluster'daki işlerinizi kontrol etmek için dahili SLURM konsolu:
    - `squeue -u $USER` (Aktif işleriniz)
    - `sinfo` (Küme ve kuyruk durumları)
    - `nvidia-smi` (GPU bellek ve kullanım durumları)
    - `df -h` (Disk kotaları)
    - Özel komut veya `sbatch` çalıştırma
- **Profil / Site Yöneticisi (Ctrl + S):**
  - TRUBA / TRUNA, UHeM ve özel bağlantı profillerinizi kaydedin.
  - Parola veya SSH Anahtarı (`id_ed25519`, `id_rsa` vb.) ile kimlik doğrulama.
  - "Bağlantıyı Test Et" butonu ile bağlantı durumunu anında doğrulama.
- **Modern Koyu Arayüz:**
  - Gözü yormayan modern karanlık tema.

---

## 🚀 Hızlı Başlangıç

### 1. Filecan'ı Başlatma

Uygulama dizininde şu komutu çalıştırmanız yeterlidir (Gerekli tüm kütüphaneler otomatik olarak `.venv` içine yüklenir):

```bash
cd /path/to/NodeHop
./run.sh
```

Ayrıca sistem menünüzden ("Uygulamalar") **Filecan** simgesine tıklayarak da başlatabilirsiniz.

---

### 2. Kendi Bilgisayarınızda Hemen Test Etme

Herhangi bir harici sunucuya ihtiyaç duymadan Filecan'ı test etmek için yerleşik bir SFTP test sunucusu sağlanmıştır:

1. Test sunucusunu başlatın:
   ```bash
   ./start_test_server.sh
   ```
2. Filecan'ı açın (`./run.sh`).
3. Sol üstteki **🗂 Siteler** butonuna basın (veya `Ctrl + S`).
4. **"Yerel Test (Localhost / Test Server)"** profilini seçip **Bağlan**'a tıklayın.
5. Sağ panelde sanal cluster dosyalarının listelendiğini göreceksiniz. Dosya yükleyip indirebilir, `Ctrl + T` ile SLURM araçlarını test edebilirsiniz!

---

## 📖 Okul Cluster'ı ve AnyDesk Çıkmazını Çözme

Ayrıntılı rehber için [docs/REMOTE_ACCESS_GUIDE.md](docs/REMOTE_ACCESS_GUIDE.md) dosyasına göz atabilirsiniz.
Özetle:
1. Okuldaki laboratuvar bilgisayarına ve kendi bilgisayarınıza ücretsiz **Tailscale** kurun.
2. Tailscale'in okuldaki PC'ye verdiği sanal IP'yi (örn. `100.x.x.x`) Filecan'da **Jump Host** olarak tanımlayın.
3. Hedef sunucu olarak da okul içi kümenizin IP'sini girin.
4. Artık AnyDesk ekranına mahkum kalmadan evinizden doğrudan FileZilla rahatlığında dosya transferi yapabilirsiniz!
