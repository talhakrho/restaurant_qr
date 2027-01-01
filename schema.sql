-- Restaurant QR veritabanı şeması
-- Uygulamanın kullandığı tablolar ve kolonlar.
--
-- Kullanım:
--   mysql -u root -p < schema.sql
-- ya da phpMyAdmin: "qr_restaurant" veritabanını seçip İçe Aktar.

CREATE DATABASE IF NOT EXISTS qr_restaurant
  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

USE qr_restaurant;

-- Hesaplar. role: "admin" her ekranı, "kitchen" mutfağı, "pos" kasayı açar.
-- Şifre düz metin eklenebilir; ilk girişte özetiyle (hash) değiştirilir.
-- Eski kurulumda role sütunu yoksa yönetim paneli ilk açılışta kendisi ekler.
CREATE TABLE IF NOT EXISTS admins (
  id INT AUTO_INCREMENT PRIMARY KEY,
  username VARCHAR(50) NOT NULL UNIQUE,
  password VARCHAR(255) NOT NULL,
  role ENUM('admin', 'kitchen', 'pos') NOT NULL DEFAULT 'admin'
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Masalar: status "empty" ya da "active"
CREATE TABLE IF NOT EXISTS `tables` (
  id INT AUTO_INCREMENT PRIMARY KEY,
  table_number INT NOT NULL UNIQUE,
  status ENUM('empty', 'active') NOT NULL DEFAULT 'empty'
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Menüdeki ürünler
CREATE TABLE IF NOT EXISTS products (
  id INT AUTO_INCREMENT PRIMARY KEY,
  name VARCHAR(100) NOT NULL,
  price DECIMAL(10, 2) NOT NULL,
  is_available TINYINT(1) NOT NULL DEFAULT 1
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Siparişler
-- Eski bir kurulumda status sütununda "ready" ve "cancelled" yoksa bir kez çalıştır:
--   ALTER TABLE orders MODIFY status
--     ENUM('pending', 'preparing', 'ready', 'delivered', 'completed', 'cancelled')
--     NOT NULL DEFAULT 'pending';
-- status akışı: pending -> preparing -> ready -> completed
-- Reddedilen sipariş: cancelled
CREATE TABLE IF NOT EXISTS orders (
  id INT AUTO_INCREMENT PRIMARY KEY,
  table_id INT NOT NULL,
  total_amount DECIMAL(10, 2) NOT NULL DEFAULT 0.00,
  status ENUM('pending', 'preparing', 'ready', 'completed', 'cancelled') NOT NULL DEFAULT 'pending',
  estimated_time INT NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT fk_orders_table FOREIGN KEY (table_id) REFERENCES `tables` (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Sipariş kalemleri (siparişteki her ürün için bir satır)
CREATE TABLE IF NOT EXISTS order_items (
  id INT AUTO_INCREMENT PRIMARY KEY,
  order_id INT NOT NULL,
  product_id INT NOT NULL,
  quantity INT NOT NULL,
  unit_price DECIMAL(10, 2) NOT NULL,
  CONSTRAINT fk_order_items_order FOREIGN KEY (order_id) REFERENCES orders (id) ON DELETE CASCADE,
  CONSTRAINT fk_order_items_product FOREIGN KEY (product_id) REFERENCES products (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
