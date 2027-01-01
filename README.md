# Restaurant QR

QR kod ile restoran sipariş yönetimi uygulaması. Müşteri masadaki QR kodu okutur, menüyü telefonundan açar ve sipariş verir; sipariş anında mutfak ve kasa ekranına düşer.

**Proje sayfası ve canlı deneme:** [talhakrho.com.tr/projeler/restoran-qr](https://talhakrho.com.tr/projeler/restoran-qr/)

## Ne yapar?

Dört ekran aynı sunucu üzerinden gerçek zamanlı çalışır:

| Ekran | Adres |
| --- | --- |
| Müşteri | `http://localhost:8000/static/customer.html?table=1` |
| Mutfak | `http://localhost:8000/static/kitchen.html` |
| Kasa / Garson | `http://localhost:8000/static/pos.html` |
| Yönetim | `http://localhost:8000/static/admin.html` |

- **Müşteri:** Menüyü açar, sipariş verir, garson çağırır, hesap ister, sipariş durumunu canlı görür.
- **Mutfak:** Siparişi alır, tahmini süre girer, siparişi tamamlar veya reddeder.
- **Kasa / Garson:** Siparişleri, masaları ve günlük raporu görür.
- **Yönetim:** Masa ekler/siler, ürün ekler/günceller/siler, mutfak ve kasa hesabı açar, şifre değiştirir.

`generate_qr.py`, her masa için müşteri adresine giden QR kodunu `static/qr_codes/` klasörüne PNG olarak üretir.

## Teknolojiler

- Python 3, FastAPI, Uvicorn
- WebSocket (canlı sipariş akışı)
- MySQL (`mysql-connector-python`)
- `qrcode` + Pillow (QR kod üretimi)
- HTML, CSS, JavaScript (müşteri, mutfak, kasa ve yönetim arayüzleri)
- `websockets` (Uvicorn'un WebSocket desteği için gerekir)

## Kurulum

1. **MySQL'i başlat ve veritabanını kur.** XAMPP kullanıyorsan Apache ve MySQL'i aç. Ardından kök dizindeki `schema.sql` dosyasını içe aktar:

```bash
mysql -u root -p < schema.sql
```

   Alternatif: phpMyAdmin'de **İçe Aktar** sekmesinden `schema.sql` dosyasını yükle. Dosya `qr_restaurant` veritabanını ve şu tabloları oluşturur: `admins`, `tables`, `products`, `orders`, `order_items`.

2. **Veritabanı bilgilerini gir.** `qr_restaurant/database.py` içindeki `user`, `password` ve `database` değerlerini kendi MySQL bilgilerine göre düzenle.

   İlk yönetici hesabını phpMyAdmin'de ya da MySQL'de kendin ekle:

```sql
INSERT INTO qr_restaurant.admins (username, password) VALUES ('kullanici_adin', 'sifren');
```

   Şifre ilk girişte veritabanında özetiyle (hash) değiştirilir. Mutfak ve kasa hesaplarını sonra yönetim ekranındaki **Personel** sekmesinden ekle.

3. **Paketleri kur:**

```bash
cd restaurant_qr/qr_restaurant

python -m venv .venv
# Windows:
.venv\Scripts\activate
# Linux / macOS:
source .venv/bin/activate

pip install fastapi uvicorn websockets mysql-connector-python qrcode pillow
```

4. **Sunucuyu başlat:**

```bash
python -m uvicorn main:app --host 0.0.0.0 --port 8000 --reload
```

5. **Tarayıcıdan aç:** Yukarıdaki tablodaki adreslerden birini kullan. Aynı Wi-Fi ağındaki telefonla bağlanmak için `localhost` yerine bilgisayarın yerel IP adresini yaz.

### QR kodları üretme

```bash
python generate_qr.py
```

- Masa sayısını değiştirmek için `generate_qr.py` içindeki `TOTAL_TABLES` değerini düzenle.
- QR kodların yönlendireceği adresi değiştirmek için `RESTAURANT_BASE_URL` ortam değişkenini ayarla (varsayılan: `http://localhost:8000/static/customer.html`).

## Daha ayrıntılı Windows notları

Kök dizindeki `Server Açma.txt` dosyasına bak.

## Notlar

- Bu bir demo/okul projesidir.
- Yönetim, mutfak ve kasa ekranları giriş ister; müşteri ekranı istemez. Yönetici hesabı her ekranı, personel hesabı yalnızca kendi ekranını açar.
- Oturum son işlemden 12 saat sonra biter; sunucu yeniden başlayınca da yeniden giriş yapılır. 5 hatalı denemeden sonra giriş 5 dakika kilitlenir.
- CORS tüm kaynaklara açıktır; yalnızca yerel ağda kullanılmalıdır.
