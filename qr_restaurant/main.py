from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from mysql.connector import IntegrityError
from pydantic import BaseModel, Field
from database import get_db_connection
import asyncio
import hashlib
import json
import secrets
import time

app = FastAPI()

app.mount("/static", StaticFiles(directory="static"), name="static")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# --- MODEL TANIMLARI ---
class Login(BaseModel):
    username: str
    password: str
    screen: Literal["admin", "kitchen", "pos"] = "admin"

class ChangePassword(BaseModel):
    old_password: str
    new_password: str = Field(min_length=8)

class StaffCreate(BaseModel):
    username: str = Field(min_length=3, max_length=50)
    password: str = Field(min_length=8)
    role: Literal["kitchen", "pos"]

class TableCreate(BaseModel):
    table_number: int

class ProductCreate(BaseModel):
    name: str
    price: float
    is_available: bool = True

class ProductUpdate(BaseModel):
    name: str
    price: float
    is_available: bool


# --- ŞİFRELER ---
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${salt.hex()}${digest.hex()}"

def verify_password(password: str, stored: str) -> bool:
    if not stored.startswith("scrypt$"):  # elle eklenmiş düz metin şifre
        return secrets.compare_digest(password.encode(), stored.encode())
    _, salt, digest = stored.split("$")
    return secrets.compare_digest(hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex(), digest)

UNKNOWN_USER_HASH = hash_password(secrets.token_hex(16))  # olmayan kullanıcıda da aynı süre harcansın

# Aynı cihazdan aynı hesaba art arda yanlış şifre denemeyi sınırlar.
MAX_FAILED_LOGINS = 5
LOCK_SECONDS = 5 * 60
failed_logins: dict[tuple[str, str], list[float]] = {}  # (ip, kullanıcı adı) -> deneme zamanları

def recent_failures(key: tuple[str, str]) -> list[float]:
    limit = time.monotonic() - LOCK_SECONDS
    for old in [k for k, times in list(failed_logins.items()) if times[-1] <= limit]:
        failed_logins.pop(old, None)
    return [t for t in failed_logins.get(key, []) if t > limit]


# --- OTURUMLAR ---
# Oturumlar bellekte tutulur; sunucu yeniden başlayınca yeniden giriş gerekir.
# Son işlemden 12 saat sonra biter.
SESSION_SECONDS = 12 * 60 * 60
sessions: dict[str, tuple[str, str, float]] = {}  # token -> (kullanıcı adı, rol, bitiş)

def create_session(username: str, role: str) -> str:
    now = time.monotonic()
    for old in [t for t, (_, _, expires) in list(sessions.items()) if expires <= now]:
        sessions.pop(old, None)
    token = secrets.token_urlsafe(32)
    sessions[token] = (username, role, now + SESSION_SECONDS)
    return token

def close_sessions(username: str):
    for token in [t for t, (name, _, _) in list(sessions.items()) if name == username]:
        sessions.pop(token, None)

def session_user(token: str, screen: str, extend: bool = False) -> str:
    """Oturum bu ekranı açabiliyorsa kullanıcı adını, yoksa boş metin döner. Yönetici her ekranı açabilir."""
    username, role, expires = sessions.get(token, ("", "", 0))
    if expires <= time.monotonic() or role not in (screen, "admin"):
        return ""
    if extend:
        sessions[token] = (username, role, time.monotonic() + SESSION_SECONDS)
    return username

def require_screen(screen: str):
    def check(authorization: str = Header(default="")) -> str:
        username = session_user(authorization.removeprefix("Bearer "), screen, extend=True)
        if not username:
            raise HTTPException(status_code=401, detail="Lütfen giriş yapın!")
        return username
    return check

require_admin = require_screen("admin")
require_pos = require_screen("pos")


# --- CANLI BAĞLANTI YÖNETİCİSİ ---
SESSION_ENDED = 4401  # ekran bu kodu görünce giriş formuna döner

class ConnectionManager:
    def __init__(self):
        self.active_tables: dict[int, list[WebSocket]] = {}
        # Mutfak ve kasa ekranları: bağlantı -> oturum anahtarı
        self.staff: dict[str, dict[WebSocket, str]] = {"kitchen": {}, "pos": {}}

    async def connect_customer(self, websocket: WebSocket, table_id: int):
        await websocket.accept()
        if table_id not in self.active_tables:
            self.active_tables[table_id] = []
        self.active_tables[table_id].append(websocket)

    async def connect_staff(self, websocket: WebSocket, screen: str) -> str:
        """İlk mesajda oturum anahtarını bekler. Geçersizse bağlantıyı kapatır ve boş metin döner."""
        await websocket.accept()
        try:
            first = json.loads(await asyncio.wait_for(websocket.receive_text(), 10))
            token = str(first.get("token", ""))
        except (asyncio.TimeoutError, ValueError, AttributeError):
            token = ""
        if not session_user(token, screen):
            await websocket.close(code=SESSION_ENDED)
            return ""
        self.staff[screen][websocket] = token
        return token

    def disconnect_customer(self, websocket: WebSocket, table_id: int):
        if table_id in self.active_tables and websocket in self.active_tables[table_id]:
            self.active_tables[table_id].remove(websocket)

    def disconnect_staff(self, websocket: WebSocket, screen: str):
        self.staff[screen].pop(websocket, None)

    async def broadcast_to_table(self, table_id: int, message: dict):
        if table_id in self.active_tables:
            for connection in list(self.active_tables[table_id]):
                try:
                    await connection.send_text(json.dumps(message))
                except Exception:
                    pass

    async def broadcast_to_staff(self, screen: str, message: dict):
        for connection, token in list(self.staff[screen].items()):
            try:
                if session_user(token, screen):
                    await connection.send_text(json.dumps(message))
                else:  # çıkış yapılmış, hesap silinmiş ya da süre dolmuş
                    self.disconnect_staff(connection, screen)
                    await connection.close(code=SESSION_ENDED)
            except Exception:
                pass

    async def broadcast_to_kitchen(self, message: dict):
        await self.broadcast_to_staff("kitchen", message)

    async def broadcast_to_pos(self, message: dict):
        await self.broadcast_to_staff("pos", message)

manager = ConnectionManager()


# --- REST API ENDPOINT'LERİ ---

@app.get("/api/products")
def get_products():
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute("SELECT * FROM products WHERE is_available = TRUE")
    products = cursor.fetchall()
    conn.close()
    return products

@app.get("/api/pos/daily-report", dependencies=[Depends(require_pos)])
def get_daily_report():
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    query = """
        SELECT o.id as order_id, o.table_id, o.total_amount, o.created_at, o.status
        FROM orders o
        WHERE DATE(o.created_at) = CURDATE() AND o.status = 'completed'
        ORDER BY o.id DESC
    """
    cursor.execute(query)
    completed_orders = cursor.fetchall()
    total_revenue = sum(o['total_amount'] for o in completed_orders)
    conn.close()
    return {
        "total_revenue": total_revenue,
        "total_orders_count": len(completed_orders),
        "orders": completed_orders
    }


# --- GİRİŞ ---

@app.post("/api/login")
def login(credentials: Login, request: Request):
    key = (request.client.host if request.client else "", credentials.username.lower())
    failures = recent_failures(key)
    if len(failures) >= MAX_FAILED_LOGINS:
        raise HTTPException(status_code=429, detail="Çok fazla hatalı deneme. 5 dakika sonra yeniden dene.")
    failed_logins[key] = failures + [time.monotonic()]  # doğru şifrede silinir

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute("SELECT * FROM admins WHERE username = %s", (credentials.username,))
    user = cursor.fetchone()
    valid = verify_password(credentials.password, user["password"] if user else UNKNOWN_USER_HASH)
    if user and valid and not user["password"].startswith("scrypt$"):
        # Düz metin şifreyi ilk girişte özetiyle değiştir
        cursor.execute("UPDATE admins SET password = %s WHERE id = %s", (hash_password(credentials.password), user["id"]))
        conn.commit()
    conn.close()

    if not user or not valid:
        raise HTTPException(status_code=401, detail="Kullanıcı adı veya şifre hatalı.")
    failed_logins.pop(key, None)

    role = user.get("role", "admin")  # sütun henüz yoksa bütün hesaplar yöneticidir
    if role not in (credentials.screen, "admin"):
        raise HTTPException(status_code=403, detail="Bu hesap bu ekranı açamaz.")
    return {"token": create_session(user["username"], role)}

@app.post("/api/logout")
def logout(authorization: str = Header(default="")):
    sessions.pop(authorization.removeprefix("Bearer "), None)
    return {"message": "Çıkış yapıldı!"}


# --- ADMIN API'LERİ ---

@app.post("/api/admin/change-password")
def change_password(data: ChangePassword, username: str = Depends(require_admin)):
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute("SELECT * FROM admins WHERE username = %s", (username,))
    user = cursor.fetchone()
    if not user or not verify_password(data.old_password, user["password"]):
        conn.close()
        raise HTTPException(status_code=400, detail="Mevcut şifreniz hatalı!")

    cursor.execute("UPDATE admins SET password = %s WHERE id = %s", (hash_password(data.new_password), user["id"]))
    conn.commit()
    conn.close()
    close_sessions(username)
    return {"message": "Şifre başarıyla değiştirildi!"}

# --- PERSONEL HESAPLARI ---

def ensure_role_column(conn):
    """Eski kurulumlarda admins tablosuna rol sütununu ekler; var olan hesaplar yönetici kalır."""
    cursor = conn.cursor()
    cursor.execute("SHOW COLUMNS FROM admins LIKE 'role'")
    if not cursor.fetchall():
        cursor.execute("ALTER TABLE admins ADD COLUMN role ENUM('admin', 'kitchen', 'pos') NOT NULL DEFAULT 'admin'")

@app.get("/api/admin/staff", dependencies=[Depends(require_admin)])
def get_staff():
    conn = get_db_connection()
    ensure_role_column(conn)
    cursor = conn.cursor(dictionary=True)
    cursor.execute("SELECT id, username, role FROM admins WHERE role <> 'admin' ORDER BY username")
    staff = cursor.fetchall()
    conn.close()
    return staff

@app.post("/api/admin/staff", dependencies=[Depends(require_admin)])
def create_staff(data: StaffCreate):
    conn = get_db_connection()
    ensure_role_column(conn)
    try:
        conn.cursor().execute(
            "INSERT INTO admins (username, password, role) VALUES (%s, %s, %s)",
            (data.username, hash_password(data.password), data.role)
        )
        conn.commit()
    except IntegrityError:
        raise HTTPException(status_code=400, detail="Bu kullanıcı adı zaten var!")
    finally:
        conn.close()
    return {"message": "Hesap eklendi!"}

@app.delete("/api/admin/staff/{staff_id}", dependencies=[Depends(require_admin)])
def delete_staff(staff_id: int):
    conn = get_db_connection()
    ensure_role_column(conn)
    cursor = conn.cursor(dictionary=True)
    cursor.execute("SELECT username FROM admins WHERE id = %s AND role <> 'admin'", (staff_id,))
    user = cursor.fetchone()
    if user:
        cursor.execute("DELETE FROM admins WHERE id = %s", (staff_id,))
        conn.commit()
        close_sessions(user["username"])
    conn.close()
    return {"message": "Hesap silindi!"}

# --- MASA YÖNETİMİ ---

@app.get("/api/admin/tables", dependencies=[Depends(require_admin)])
def get_tables():
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute("SELECT * FROM tables ORDER BY table_number ASC")
    tables = cursor.fetchall()
    conn.close()
    return tables

@app.post("/api/admin/tables", dependencies=[Depends(require_admin)])
def create_table(data: TableCreate):
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("INSERT INTO tables (table_number, status) VALUES (%s, 'empty')", (data.table_number,))
        conn.commit()
    except Exception:
        conn.close()
        raise HTTPException(status_code=400, detail="Bu masa numarası zaten mevcut!")
    conn.close()
    return {"message": "Masa başarıyla eklendi!"}

@app.delete("/api/admin/tables/{table_id}", dependencies=[Depends(require_admin)])
def delete_table(table_id: int):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM tables WHERE id = %s", (table_id,))
    conn.commit()
    conn.close()
    return {"message": "Masa silindi!"}

# --- ÜRÜN YÖNETİMİ ---

@app.get("/api/admin/products", dependencies=[Depends(require_admin)])
def get_all_products_admin():
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute("SELECT * FROM products")
    products = cursor.fetchall()
    conn.close()
    return products

@app.post("/api/admin/products", dependencies=[Depends(require_admin)])
def create_product(product: ProductCreate):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute(
        "INSERT INTO products (name, price, is_available) VALUES (%s, %s, %s)",
        (product.name, product.price, product.is_available)
    )
    conn.commit()
    conn.close()
    return {"message": "Ürün başarıyla eklendi!"}

@app.put("/api/admin/products/{product_id}", dependencies=[Depends(require_admin)])
def update_product(product_id: int, product: ProductUpdate):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute(
        "UPDATE products SET name = %s, price = %s, is_available = %s WHERE id = %s",
        (product.name, product.price, product.is_available, product_id)
    )
    conn.commit()
    conn.close()
    return {"message": "Ürün güncellendi!"}

@app.delete("/api/admin/products/{product_id}", dependencies=[Depends(require_admin)])
def delete_product(product_id: int):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM products WHERE id = %s", (product_id,))
    conn.commit()
    conn.close()
    return {"message": "Ürün silindi!"}


# --- WEBSOCKETS ---

def open_orders(*statuses: str) -> list[dict]:
    """Son 24 saatin açık siparişleri. Ekran yeniden açılınca kaybolmasınlar diye gönderilir."""
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute(
        f"""SELECT o.id, o.table_id, o.total_amount, o.status, o.estimated_time,
                   TIMESTAMPDIFF(SECOND, o.created_at, NOW()) AS age,
                   i.product_id, i.quantity, i.unit_price, p.name
            FROM orders o JOIN order_items i ON i.order_id = o.id JOIN products p ON p.id = i.product_id
            WHERE o.status IN ({', '.join(['%s'] * len(statuses))}) AND o.created_at >= NOW() - INTERVAL 1 DAY
            ORDER BY o.id, i.id""",
        statuses
    )
    orders: dict[int, dict] = {}
    for row in cursor.fetchall():
        order = orders.setdefault(row["id"], {
            "event": "new_order", "restored": True, "order_id": row["id"], "table_id": row["table_id"],
            "total_amount": float(row["total_amount"]), "status": row["status"],
            "estimated_time": row["estimated_time"], "age": row["age"], "items": []
        })
        order["items"].append({
            "product_id": row["product_id"], "name": row["name"],
            "price": float(row["unit_price"]), "quantity": row["quantity"]
        })
    conn.close()
    return list(orders.values())

@app.websocket("/ws/customer/{table_id}")
async def websocket_customer(websocket: WebSocket, table_id: int):
    await manager.connect_customer(websocket, table_id)
    try:
        while True:
            data = await websocket.receive_text()
            payload = json.loads(data)
            action = payload.get("action")

            if action == "new_order":
                items = payload.get("items", [])
                conn = get_db_connection()
                cursor = conn.cursor()
                
                total_amount = sum(item['price'] * item['quantity'] for item in items)
                cursor.execute("INSERT INTO orders (table_id, total_amount) VALUES (%s, %s)", (table_id, total_amount))
                order_id = cursor.lastrowid

                for item in items:
                    cursor.execute(
                        "INSERT INTO order_items (order_id, product_id, quantity, unit_price) VALUES (%s, %s, %s, %s)",
                        (order_id, item['product_id'], item['quantity'], item['price'])
                    )
                
                cursor.execute("UPDATE tables SET status = 'active' WHERE id = %s", (table_id,))
                conn.commit()
                conn.close()

                order_data = {
                    "event": "new_order",
                    "order_id": order_id,
                    "table_id": table_id,
                    "items": items,
                    "total_amount": total_amount
                }
                await manager.broadcast_to_kitchen(order_data)
                await manager.broadcast_to_pos(order_data)
                await manager.broadcast_to_table(table_id, {"event": "order_placed", "order_id": order_id, "items": items})

            elif action in ["call_waiter", "request_bill"]:
                msg = {"event": action, "table_id": table_id}
                await manager.broadcast_to_pos(msg)
                await manager.broadcast_to_table(table_id, {"event": f"{action}_sent"})

    except WebSocketDisconnect:
        manager.disconnect_customer(websocket, table_id)


@app.websocket("/ws/kitchen")
async def websocket_kitchen(websocket: WebSocket):
    try:
        token = await manager.connect_staff(websocket, "kitchen")
        if not token:
            return
        for order in open_orders("pending", "preparing"):
            await websocket.send_text(json.dumps(order))

        while True:
            data = await websocket.receive_text()
            if not session_user(token, "kitchen", extend=True):
                await websocket.close(code=SESSION_ENDED)
                break
            payload = json.loads(data)
            action = payload.get("action")

            if action == "set_estimated_time":
                order_id = payload.get("order_id")
                table_id = payload.get("table_id")
                minutes = payload.get("minutes")

                conn = get_db_connection()
                cursor = conn.cursor()
                cursor.execute("UPDATE orders SET estimated_time = %s, status = 'preparing' WHERE id = %s", (minutes, order_id))
                conn.commit()
                conn.close()

                await manager.broadcast_to_table(table_id, {
                    "event": "time_updated",
                    "order_id": order_id,
                    "estimated_time": minutes
                })

            elif action == "complete_order":
                order_id = payload.get("order_id")
                table_id = payload.get("table_id")

                conn = get_db_connection()
                cursor = conn.cursor()
                cursor.execute("UPDATE orders SET status = 'ready' WHERE id = %s", (order_id,))
                conn.commit()
                conn.close()

                await manager.broadcast_to_table(table_id, {"event": "order_ready", "order_id": order_id})
                await manager.broadcast_to_pos({"event": "order_ready", "table_id": table_id, "order_id": order_id})

            # SİPARİŞİ REDDETME / İPTAL ETME
            elif action == "reject_order":
                order_id = payload.get("order_id")
                table_id = payload.get("table_id")
                reason = payload.get("reason", "Mutfak tarafından iptal edildi.")

                conn = get_db_connection()
                cursor = conn.cursor()
                cursor.execute("UPDATE orders SET status = 'cancelled' WHERE id = %s", (order_id,))
                conn.commit()
                conn.close()

                # Müşteriye iptal bilgisini ilet
                await manager.broadcast_to_table(table_id, {
                    "event": "order_rejected",
                    "order_id": order_id,
                    "reason": reason
                })

                # Kasa paneline iptal bilgisini ilet
                await manager.broadcast_to_pos({
                    "event": "order_rejected",
                    "table_id": table_id,
                    "order_id": order_id
                })

    except WebSocketDisconnect:
        pass
    finally:
        manager.disconnect_staff(websocket, "kitchen")


@app.websocket("/ws/pos")
async def websocket_pos(websocket: WebSocket):
    try:
        token = await manager.connect_staff(websocket, "pos")
        if not token:
            return
        for order in open_orders("pending", "preparing", "ready"):
            await websocket.send_text(json.dumps(order))

        while True:
            data = await websocket.receive_text()
            if not session_user(token, "pos", extend=True):
                await websocket.close(code=SESSION_ENDED)
                break
            payload = json.loads(data)
            action = payload.get("action")

            if action == "close_table":
                table_id = payload.get("table_id")

                conn = get_db_connection()
                cursor = conn.cursor()
                cursor.execute("UPDATE tables SET status = 'empty' WHERE id = %s", (table_id,))
                cursor.execute("UPDATE orders SET status = 'completed' WHERE table_id = %s AND status NOT IN ('completed', 'cancelled')", (table_id,))
                conn.commit()
                conn.close()

                await manager.broadcast_to_table(table_id, {"event": "table_closed"})
    except WebSocketDisconnect:
        pass
    finally:
        manager.disconnect_staff(websocket, "pos")