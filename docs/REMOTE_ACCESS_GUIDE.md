# Filecan: Okul Cluster'ı ve Uzak Sunuculara Doğrudan Erişim Rehberi

Bu rehber, okulunuzdaki hesaplama kümesine (HPC Cluster) doğrudan dışarıdan erişilemediği durumlarda **Filecan** kullanarak dosya transferlerini nasıl tek adıma indireceğinizi ve AnyDesk bağımlılığını nasıl ortadan kaldıracağınızı anlatır.

---

## 1. Mevcut Sorun Nedir?

* **Güvenlik Duvarı:** Üniversiteler ve kurumlar, hesaplama kümelerini (Cluster) güvenlik gerekçesiyle dış internete kapatır ya da sadece kampüs içi IP bloklarına izin verir.
* **Mevcut Geçici Çözüm (AnyDesk):** Laboratuvardaki bir bilgisayara AnyDesk kurulur, evden o bilgisayara bağlanılır ve o bilgisayar üzerinden cluster terminaline girilir.
* **Dosya Transferi Sıkıntısı:** AnyDesk dosya transfer aracı çok yavaştır, büyük klasörlerde kopmalar yaşanır ve en kötüsü dosyayı önce laboratuvardaki PC'ye indirip oradan tekrar cluster'a göndermek (çift transfer) gerekir.

---

## 2. Filecan Nasıl Çözer? (SSH Jump Host / ProxyJump)

Filecan'ın içinde **Jump Host (ProxyJump / Bastion)** mimarisi dahili olarak bulunur.

```
[Evdeki Bilgisayarınız] ──(SSH Tüneli)──> [Okuldaki PC (Jump Host)] ──(SFTP)──> [Hedef Cluster]
                                                  │
                                     (Dosya buraya kaydedilmez!
                                      Doğrudan hafızadan akar.)
```

Bu sayede:
1. Dosyalar okuldaki ara bilgisayarın diskini doldurmaz.
2. Çift transferle uğraşmazsınız; eviniz ile cluster arasında doğrudan akış sağlanır.
3. Tıpkı FileZilla'daki gibi sol tarafta yerel dosyalarınız, sağ tarafta cluster dosyalarınız listelenir.

---

## 3. Okuldaki Bilgisayara Evden Ulaşma Yolları

Okuldaki bilgisayar kampüs ağı arkasında (NAT / güvenlik duvarı) olduğu için doğrudan evden okuldaki PC'nin yerel IP'sine bağlanamazsınız. Bunu çözmek için en pratik yöntemler:

### Yöntem A: Tailscale Kullanmak (Şiddetle Tavsiye Edilir - 2 Dakika)

**Tailscale**, tıpkı AnyDesk gibi hiçbir port açmaya veya ağ yöneticisinden izin almaya gerek kalmadan güvenlik duvarını aşar. Farkı şudur: Ekrana bağlanmak yerine bilgisayarlarınız arasında güvenli, şifreli bir özel ağ (WireGuard) kurar.

1. **Okuldaki PC'ye Tailscale Kurun:**
   - [tailscale.com](https://tailscale.com) adresinden ücretsiz indirin (Linux, Windows, macOS hepsi desteklenir).
   - Linux için tek komut:
     ```bash
     curl -fsSL https://tailscale.com/install.sh | sh
     sudo tailscale up
     ```
   - Google veya GitHub hesabınızla giriş yapın.
   - Okuldaki bilgisayara bir sanal IP atanacaktır (Örnek: `100.x.y.z`).

2. **Kendi Ev Bilgisayarınıza Tailscale Kurun:**
   - Aynı hesapla ev bilgisayarınızda da oturum açın.
   - Artık okuldaki PC'ye evinizden `100.x.y.z` IP'si ile doğrudan SSH yapabilirsiniz!

3. **Filecan Üzerinde Ayarlama:**
   - **Site Yöneticisi**'ni açın (`Ctrl + S`).
   - Yeni bir site ekleyin:
     * **Hedef Sunucu:** Okul kümesinin yerel IP'si (örn: `10.0.0.100` veya cluster hostname)
     * **Hedef Kullanıcı:** Cluster kullanıcı adınız ve şifreniz.
   - **🔀 Jump Host (Ara Bilgisayar)** sekmesine geçin:
     * *"Bu hedefe Ara Bilgisayar (Jump Host) üzerinden bağlan"* kutusunu işaretleyin.
     * **Ara PC Sunucu / IP:** Okuldaki PC'nin Tailscale IP'si (`100.x.y.z`)
     * **Ara PC Kullanıcı / Şifre:** Okuldaki bilgisayarın kullanıcı adı ve şifresi.
   - **Bağlan**'a tıklayın!
   - Artık AnyDesk ekranını açmadan, doğrudan evinizden cluster'a dosya atıp çekebilirsiniz.

---

### Yöntem B: Reverse SSH Tüneli (Eğer bir sunucunuz varsa)

Eğer kendinize ait bir bulut sunucunuz (AWS, DigitalOcean, Oracle Free Tier vb.) varsa:
Okuldaki bilgisayardan şu komutu çalıştırarak tünel açabilirsiniz:
```bash
ssh -R 2222:cluster_ip:22 user@sunucu_ip
```
Filecan'dan doğrudan `sunucu_ip:2222` adresine bağlanarak cluster'a ulaşabilirsiniz.

---

### Yöntem C: Doğrudan Bağlantı (TRUBA / TRUNA ve UHeM)

TÜBİTAK ULAKBİM TRUBA veya İTÜ UHeM gibi süper bilgisayarlar genellikle yetkili kullanıcıların IP'lerine veya doğrudan internete açıktır:
1. **Site Yöneticisi**'ni açın (`Ctrl + S`).
2. Hazır şablonlardan **TRUBA / TRUNA (Doğrudan)** veya **UHeM (Doğrudan)** seçin.
3. Kullanıcı adınızı ve SSH anahtarınızı (`~/.ssh/id_ed25519` vb.) belirtin.
4. Jump Host seçeneğini **kapalı** bırakarak doğrudan bağlanın.

---

## 4. Kendi Bilgisayarınızda Hemen Test Etme

Hiçbir uzak sunucuya bağlanmadan önce Filecan'ın tüm özelliklerini kendi bilgisayarınızda test etmek için yerleşik test sunucumuz mevcuttur:

1. Terminalde test sunucusunu başlatın:
   ```bash
   ./start_test_server.sh
   ```
2. Başka bir terminalde Filecan'ı açın:
   ```bash
   ./run.sh
   ```
3. Site Yöneticisinde (`Ctrl + S`) hazır gelen **"Yerel Test (Localhost / Test Server)"** profilini seçip **Bağlan**'a tıklayın.
4. Dosya yükleme, indirme, silme, SLURM simülasyonları (`squeue`, `nvidia-smi` vb.) araçlarını deneyebilirsiniz.
