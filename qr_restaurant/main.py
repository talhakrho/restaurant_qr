from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from database import get_db_connection
from urllib.parse import urlsplit
import hashlib
import hmac
import json
import secrets
import time

app = FastAPI()

app.mount("/static", StaticFiles(directory="static"), name="static")

# Ekranlar aynı sunucudan açıldığı için CORS izni verilmez: oturum çerezini başka siteler kullanamasın.

@app.get("/", include_in_schema=False)
def home():
    return RedirectResponse("/static/staff.html")

# --- MODEL TANIMLARI ---
class AdminLogin(BaseModel):
    username: str
    password: str
    screen: str = ""  # hangi ekranın girişinden geliyor

class ChangePassword(BaseModel):
    old_password: str
    new_password: str

class StaffCreate(BaseModel):
    username: str
    password: str
    role: str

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


# --- PERSONEL OTURUMLARI (yönetim, mutfak, kasa) ---
# Oturumlar bellekte tutulur; sunucu yeniden başlayınca yeniden giriş gerekir.
SESSION_SECONDS = 12 * 60 * 60
admin_sessions: dict[str, tuple[str, str, float]] = {}  # token -> (kullanıcı adı, rol, bitiş)
STAFF_ROLES = {"kitchen", "pos"}  # her ekranı yalnızca kendi rolündeki hesap açar

SESSION_COOKIE = "oturum"

def create_session(username: str, role: str) -> str:
    now = time.monotonic()
    for old in [t for t, (_, _, expires) in list(admin_sessions.items()) if expires <= now]:
        admin_sessions.pop(old, None)
    token = secrets.token_urlsafe(32)
    admin_sessions[token] = (username, role, now + SESSION_SECONDS)
    return token

def session_user(token: str) -> str:
    """Oturum geçerliyse kullanıcı adını, değilse boş metni döner."""
    username, _, expires = admin_sessions.get(token, ("", "", 0))
    return username if expires > time.monotonic() else ""

def session_role(token: str) -> str:
    return admin_sessions[token][1] if session_user(token) else ""

def close_sessions(username: str):
    for token in [t for t, (name, _, _) in list(admin_sessions.items()) if name == username]:
        admin_sessions.pop(token, None)

def require_admin(authorization: str = Header(default="")) -> str:
    """Yönetici oturumunun kullanıcı adını döner."""
    token = authorization.removeprefix("Bearer ")
    if not session_user(token):
        raise HTTPException(status_code=401, detail="Lütfen giriş yapın!")
    if session_role(token) != "admin":
        raise HTTPException(status_code=403, detail="Bu işlem için yönetici hesabı gerekir.")
    return session_user(token)

def cookie_name(role: str) -> str:
    """Her ekranın çerezi ayrı: aynı tarayıcıda üçü birden açık kalabilir."""
    return f"{SESSION_COOKIE}_{role}"

def screen_user(cookies, role: str) -> str:
    """Bu ekranın çerezindeki oturum geçerliyse kullanıcı adı."""
    token = cookies.get(cookie_name(role), "")
    return session_user(token) if session_role(token) == role else ""

def require_role(*roles: str):
    """Mutfak ve kasa ekranları için: o ekranın hesabıyla açılmış oturum gerekir."""
    def check(request: Request) -> str:
        for role in roles:
            if username := screen_user(request.cookies, role):
                return username
        raise HTTPException(status_code=401, detail="Lütfen giriş yapın!")
    return check

def ensure_role_column(cursor):
    """Eski kurulumlarda admins tablosuna rol sütununu bir kez ekler."""
    cursor.execute("SHOW COLUMNS FROM admins LIKE 'role'")
    if not cursor.fetchall():
        cursor.execute("ALTER TABLE admins ADD COLUMN role VARCHAR(10) NOT NULL DEFAULT 'admin'")


# --- ŞİFRELER VE GİRİŞ DENEMELERİ ---
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${salt.hex()}${digest.hex()}"

def check_password(password: str, stored: str) -> bool:
    if stored.startswith("scrypt$"):
        _, salt, digest = stored.split("$")
        found = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1)
        return hmac.compare_digest(found.hex(), digest)
    # Eski kayıtlar düz metin: ilk başarılı girişte şifrelenir.
    return hmac.compare_digest(password.encode(), stored.encode())

MAX_FAILS = 5
FAIL_SECONDS = 5 * 60
failed_logins: dict[str, list[float]] = {}  # istemci adresi -> başarısız deneme zamanları


# --- CANLI BAĞLANTI YÖNETİCİSİ ---
class ConnectionManager:
    def __init__(self):
        self.active_tables: dict[int, list[WebSocket]] = {}
        self.kitchen_connections: list[WebSocket] = []
        self.pos_connections: list[WebSocket] = []
        self.tokens: dict[WebSocket, str] = {}  # personel bağlantısı -> oturum anahtarı

    async def connect_customer(self, websocket: WebSocket, table_id: int):
        await websocket.accept()
        if table_id not in self.active_tables:
            self.active_tables[table_id] = []
        self.active_tables[table_id].append(websocket)

    async def connect_kitchen(self, websocket: WebSocket):
        await websocket.accept()
        self.kitchen_connections.append(websocket)

    async def connect_pos(self, websocket: WebSocket):
        await websocket.accept()
        self.pos_connections.append(websocket)

    def disconnect_customer(self, websocket: WebSocket, table_id: int):
        if table_id in self.active_tables and websocket in self.active_tables[table_id]:
            self.active_tables[table_id].remove(websocket)

    def disconnect_kitchen(self, websocket: WebSocket):
        if websocket in self.kitchen_connections:
            self.kitchen_connections.remove(websocket)

    def disconnect_pos(self, websocket: WebSocket):
        if websocket in self.pos_connections:
            self.pos_connections.remove(websocket)

    async def broadcast_to_table(self, table_id: int, message: dict):
        if table_id in self.active_tables:
            for connection in list(self.active_tables[table_id]):
                try:
                    await connection.send_text(json.dumps(message))
                except Exception:
                    pass

    async def broadcast_to_staff(self, connections: list[WebSocket], message: dict):
        for connection in list(connections):
            try:
                if session_user(self.tokens.get(connection, "")):
                    await connection.send_text(json.dumps(message))
                else:  # çıkış yapılmış ya da süre dolmuş
                    connections.remove(connection)
                    await connection.close(code=4401)
            except Exception:
                pass

    async def broadcast_to_kitchen(self, message: dict):
        await self.broadcast_to_staff(self.kitchen_connections, message)

    async def broadcast_to_pos(self, message: dict):
        await self.broadcast_to_staff(self.pos_connections, message)

manager = ConnectionManager()


async def staff_token(websocket: WebSocket, role: str) -> str:
    """Yetkisi olmayan ya da başka siteden gelen bağlantıyı 4401 ile kapatır."""
    token = websocket.cookies.get(cookie_name(role), "")
    origin = websocket.headers.get("origin")
    if session_role(token) == role and (not origin or urlsplit(origin).netloc == websocket.headers.get("host")):
        manager.tokens[websocket] = token
        return token
    await websocket.accept()
    await websocket.close(code=4401)
    return ""


def menu_items(cursor, wanted) -> list[dict]:
    """Müşteriden yalnızca ürün numarası ve adet alınır; ad ve fiyat menüden okunur."""
    items = []
    for row in wanted if isinstance(wanted, list) else []:
        try:
            product_id, quantity = int(row["product_id"]), int(row["quantity"])
        except (KeyError, TypeError, ValueError):
            continue
        if not 1 <= quantity <= 50:
            continue
        cursor.execute("SELECT name, price FROM products WHERE id = %s AND is_available = TRUE", (product_id,))
        product = cursor.fetchone()
        if product:
            items.append({"product_id": product_id, "name": product[0], "price": float(product[1]), "quantity": quantity})
    return items


# --- REST API ENDPOINT'LERİ ---

@app.get("/api/products")
def get_products():
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute("SELECT * FROM products WHERE is_available = TRUE")
    products = cursor.fetchall()
    conn.close()
    return products

@app.get("/api/staff/orders", dependencies=[Depends(require_role("kitchen", "pos"))])
def get_open_orders():
    """Henüz ödenmemiş siparişler: ekran yenilenince geri yüklenir."""
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute("""
        SELECT o.id AS order_id, o.table_id, o.total_amount, o.status, o.estimated_time,
               UNIX_TIMESTAMP(o.created_at) AS created, p.name, i.quantity, i.unit_price AS price
        FROM orders o
        JOIN order_items i ON i.order_id = o.id
        JOIN products p ON p.id = i.product_id
        WHERE o.status IN ('pending', 'preparing', 'ready')
        ORDER BY o.id, i.id
    """)
    orders = {}
    for row in cursor.fetchall():
        order = orders.setdefault(row["order_id"], {
            "order_id": row["order_id"], "table_id": row["table_id"], "status": row["status"],
            "total_amount": float(row["total_amount"]), "estimated_time": row["estimated_time"],
            "created": int(row["created"]), "items": [],
        })
        order["items"].append({"name": row["name"], "quantity": row["quantity"], "price": float(row["price"])})
    conn.close()
    return list(orders.values())

@app.get("/api/pos/daily-report", dependencies=[Depends(require_role("pos"))])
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


# --- ADMIN API'LERİ ---

@app.post("/api/admin/login")
def admin_login(credentials: AdminLogin, request: Request, response: Response):
    client = request.client.host if request.client else ""
    now = time.monotonic()
    fails = [at for at in failed_logins.get(client, []) if now - at < FAIL_SECONDS]
    if len(fails) >= MAX_FAILS:
        raise HTTPException(status_code=429, detail="Çok fazla hatalı deneme. Birkaç dakika sonra tekrar dene.")

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    ensure_role_column(cursor)
    cursor.execute("SELECT * FROM admins WHERE username = %s", (credentials.username,))
    user = cursor.fetchone()

    if not user or not check_password(credentials.password, user["password"]):
        conn.close()
        failed_logins[client] = fails + [now]
        raise HTTPException(status_code=401, detail="Hatalı kullanıcı adı veya şifre!")

    if not user["password"].startswith("scrypt$"):
        cursor.execute("UPDATE admins SET password = %s WHERE username = %s", (hash_password(credentials.password), user["username"]))
        conn.commit()
    conn.close()
    failed_logins.pop(client, None)

    # Oturum açılmadan reddedilir: başka ekranda açık kalan oturum bozulmasın.
    if credentials.screen and user["role"] != credentials.screen:
        raise HTTPException(status_code=403, detail="Bu hesap bu ekrana giremiyor.")
    token = create_session(user["username"], user["role"])
    response.set_cookie(cookie_name(user["role"]), token, max_age=SESSION_SECONDS, httponly=True, samesite="strict",
                        secure=request.url.scheme == "https")
    return {"status": "success", "message": "Giriş başarılı!", "token": token, "role": user["role"]}

@app.post("/api/admin/logout")
def admin_logout(request: Request, response: Response, screen: str = "", authorization: str = Header(default="")):
    """screen verilirse yalnızca o ekranın, verilmezse hepsinin oturumu kapanır."""
    admin_sessions.pop(authorization.removeprefix("Bearer "), None)
    for role in (screen,) if screen else ("admin", *STAFF_ROLES):
        admin_sessions.pop(request.cookies.get(cookie_name(role), ""), None)
        response.delete_cookie(cookie_name(role))
    return {"message": "Çıkış yapıldı!"}

@app.get("/api/staff/me")
def staff_me(request: Request):
    """Bu tarayıcıda hangi ekranların oturumu açık."""
    return {"screens": [role for role in ("kitchen", "pos", "admin") if screen_user(request.cookies, role)]}

# --- PERSONEL HESAPLARI (yalnızca yönetici) ---

@app.get("/api/admin/staff", dependencies=[Depends(require_admin)])
def get_staff():
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    ensure_role_column(cursor)
    cursor.execute("SELECT id, username, role FROM admins WHERE role <> 'admin' ORDER BY username")
    staff = cursor.fetchall()
    conn.close()
    return staff

@app.post("/api/admin/staff", dependencies=[Depends(require_admin)])
def create_staff(data: StaffCreate):
    username = data.username.strip()
    if not 3 <= len(username) <= 50 or len(data.password) < 6 or data.role not in STAFF_ROLES:
        raise HTTPException(status_code=400, detail="Kullanıcı adı en az 3, şifre en az 6 karakter olmalı.")
    conn = get_db_connection()
    cursor = conn.cursor()
    ensure_role_column(cursor)
    try:
        cursor.execute("INSERT INTO admins (username, password, role) VALUES (%s, %s, %s)",
                       (username, hash_password(data.password), data.role))
        conn.commit()
    except Exception:
        conn.close()
        raise HTTPException(status_code=400, detail="Bu kullanıcı adı zaten var!")
    conn.close()
    return {"message": "Personel eklendi!"}

@app.delete("/api/admin/staff/{staff_id}", dependencies=[Depends(require_admin)])
def delete_staff(staff_id: int):
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    ensure_role_column(cursor)
    cursor.execute("SELECT username FROM admins WHERE id = %s AND role <> 'admin'", (staff_id,))
    user = cursor.fetchone()
    if user:
        cursor.execute("DELETE FROM admins WHERE id = %s", (staff_id,))
        conn.commit()
        close_sessions(user["username"])
    conn.close()
    return {"message": "Personel silindi!"}

@app.post("/api/admin/change-password")
def change_password(data: ChangePassword, username: str = Depends(require_admin)):
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    
    # 1. Oturum sahibini veritabanında ara
    cursor.execute("SELECT * FROM admins WHERE username = %s", (username,))
    user = cursor.fetchone()
    
    # 2. Şifre doğrulama ve güncelleme
    if not user or not check_password(data.old_password, user['password']):
        conn.close()
        raise HTTPException(status_code=400, detail="Mevcut şifreniz hatalı!")

    cursor.execute("UPDATE admins SET password = %s WHERE username = %s", (hash_password(data.new_password), username))
    conn.commit()
    conn.close()

    # 3. Bu kullanıcının açık oturumlarını kapat
    close_sessions(username)
    return {"message": "Şifre başarıyla değiştirildi!"}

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

@app.websocket("/ws/customer/{table_id}")
async def websocket_customer(websocket: WebSocket, table_id: int):
    await manager.connect_customer(websocket, table_id)
    try:
        while True:
            data = await websocket.receive_text()
            payload = json.loads(data)
            action = payload.get("action")

            if action == "new_order":
                conn = get_db_connection()
                cursor = conn.cursor()
                items = menu_items(cursor, payload.get("items", []))
                if not items:
                    conn.close()
                    continue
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
    token = await staff_token(websocket, "kitchen")
    if not token:
        return
    await manager.connect_kitchen(websocket)
    try:
        while True:
            data = await websocket.receive_text()
            if not session_user(token):
                manager.disconnect_kitchen(websocket)
                await websocket.close(code=4401)
                return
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
        manager.disconnect_kitchen(websocket)


@app.websocket("/ws/pos")
async def websocket_pos(websocket: WebSocket):
    token = await staff_token(websocket, "pos")
    if not token:
        return
    await manager.connect_pos(websocket)
    try:
        while True:
            data = await websocket.receive_text()
            if not session_user(token):
                manager.disconnect_pos(websocket)
                await websocket.close(code=4401)
                return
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
        manager.disconnect_pos(websocket)