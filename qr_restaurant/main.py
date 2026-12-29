from fastapi import Depends, FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from database import get_db_connection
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
class AdminLogin(BaseModel):
    username: str
    password: str

class ChangePassword(BaseModel):
    old_password: str
    new_password: str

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


# --- YÖNETİCİ OTURUMLARI ---
# Oturumlar bellekte tutulur; sunucu yeniden başlayınca yeniden giriş gerekir.
SESSION_SECONDS = 12 * 60 * 60
admin_sessions: dict[str, tuple[str, float]] = {}  # token -> (kullanıcı adı, bitiş)

def create_session(username: str) -> str:
    now = time.monotonic()
    for old in [t for t, (_, expires) in list(admin_sessions.items()) if expires <= now]:
        admin_sessions.pop(old, None)
    token = secrets.token_urlsafe(32)
    admin_sessions[token] = (username, now + SESSION_SECONDS)
    return token

def require_admin(authorization: str = Header(default="")) -> str:
    """Geçerli oturumun kullanıcı adını döner, yoksa 401 verir."""
    username, expires = admin_sessions.get(authorization.removeprefix("Bearer "), ("", 0))
    if not username or expires <= time.monotonic():
        raise HTTPException(status_code=401, detail="Lütfen giriş yapın!")
    return username


# --- CANLI BAĞLANTI YÖNETİCİSİ ---
class ConnectionManager:
    def __init__(self):
        self.active_tables: dict[int, list[WebSocket]] = {}
        self.kitchen_connections: list[WebSocket] = []
        self.pos_connections: list[WebSocket] = []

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

    async def broadcast_to_kitchen(self, message: dict):
        for connection in list(self.kitchen_connections):
            try:
                await connection.send_text(json.dumps(message))
            except Exception:
                pass

    async def broadcast_to_pos(self, message: dict):
        for connection in list(self.pos_connections):
            try:
                await connection.send_text(json.dumps(message))
            except Exception:
                pass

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

@app.get("/api/pos/daily-report")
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
def admin_login(credentials: AdminLogin):
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    
    # Doğrudan veritabanındaki güncel şifre kontrol edilir
    cursor.execute("SELECT * FROM admins WHERE username = %s AND password = %s", (credentials.username, credentials.password))
    user = cursor.fetchone()
    conn.close()
    
    if user:
        return {"status": "success", "message": "Giriş başarılı!", "token": create_session(user["username"])}
    
    # Veritabanında eşleşme yoksa kesinlikle engelle
    raise HTTPException(status_code=401, detail="Hatalı kullanıcı adı veya şifre!")

@app.post("/api/admin/logout")
def admin_logout(authorization: str = Header(default="")):
    admin_sessions.pop(authorization.removeprefix("Bearer "), None)
    return {"message": "Çıkış yapıldı!"}

@app.post("/api/admin/change-password")
def change_password(data: ChangePassword, username: str = Depends(require_admin)):
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    
    # 1. Oturum sahibini veritabanında ara
    cursor.execute("SELECT * FROM admins WHERE username = %s", (username,))
    user = cursor.fetchone()
    
    # 2. Şifre doğrulama ve güncelleme
    if not user or user['password'] != data.old_password:
        conn.close()
        raise HTTPException(status_code=400, detail="Mevcut şifreniz hatalı!")

    cursor.execute("UPDATE admins SET password = %s WHERE username = %s", (data.new_password, username))
    conn.commit()
    conn.close()

    # 3. Bu kullanıcının açık oturumlarını kapat
    for token in [t for t, (name, _) in list(admin_sessions.items()) if name == username]:
        admin_sessions.pop(token, None)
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
    await manager.connect_kitchen(websocket)
    try:
        while True:
            data = await websocket.receive_text()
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
    await manager.connect_pos(websocket)
    try:
        while True:
            data = await websocket.receive_text()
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