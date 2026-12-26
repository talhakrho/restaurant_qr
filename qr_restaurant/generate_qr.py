import qrcode
import os

# QR Kodların kaydedileceği klasör
OUTPUT_DIR = "static/qr_codes"

# Klasör yoksa oluştur
if not os.path.exists(OUTPUT_DIR):
    os.makedirs(OUTPUT_DIR)

# Yerel ağ/sunucu IP adresiniz veya alan adınız
# Yerel test için localhost, gerçek yayında domain (örn: https://restoraniniz.com)
BASE_URL = os.environ.get(
    "RESTAURANT_BASE_URL",
    "http://localhost:8000/static/customer.html",
)

# QR kod üretilecek masa sayısı
TOTAL_TABLES = 10

def generate_table_qrs():
    print("QR Kodlar oluşturuluyor...\n")
    
    for table_num in range(1, TOTAL_TABLES + 1):
        # Masaya özel yönlendirme linki
        qr_url = f"{BASE_URL}?table={table_num}"
        
        # QR Kod yapılandırması
        qr = qrcode.QRCode(
            version=1,
            error_correction=qrcode.constants.ERROR_CORRECT_H, # Yüksek hata düzeltme (Logo eklemeye uygun)
            box_size=10,
            border=4,
        )
        qr.add_data(qr_url)
        qr.make(fit=True)

        # Görseli oluştur
        img = qr.make_image(fill_color="black", back_color="white")
        
        # Dosya adı ve kaydetme
        file_path = os.path.join(OUTPUT_DIR, f"masa_{table_num}.png")
        img.save(file_path)
        
        print(f"✅ Masa {table_num} için QR oluşturuldu -> {file_path} ({qr_url})")

    print(f"\n🎉 Toplam {TOTAL_TABLES} adet QR kod '{OUTPUT_DIR}' klasörüne başarıyla kaydedildi!")

if __name__ == "__main__":
    generate_table_qrs()