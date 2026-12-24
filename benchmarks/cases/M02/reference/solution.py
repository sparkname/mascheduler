import sqlite3
import threading


class OrderService:
    def __init__(self, db_path: str = ":memory:"):
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock, self._conn:
            self._conn.execute("CREATE TABLE IF NOT EXISTS products (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, price REAL, stock INTEGER)")
            self._conn.execute("CREATE TABLE IF NOT EXISTS orders (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, product_id INTEGER, qty INTEGER, amount REAL, status TEXT)")

    def create_product(self, name: str, price: float, stock: int) -> int:
        if price < 0 or stock < 0:
            raise ValueError("price and stock must be non-negative")
        with self._lock, self._conn:
            cur = self._conn.execute("INSERT INTO products (name, price, stock) VALUES (?, ?, ?)", (name, float(price), int(stock)))
            return int(cur.lastrowid)

    def place_order(self, user_id: str, product_id: int, qty: int) -> int:
        if qty <= 0:
            raise ValueError("qty must be positive")
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                p = self._conn.execute("SELECT price, stock FROM products WHERE id = ?", (product_id,)).fetchone()
                if p is None or p["stock"] < qty:
                    raise ValueError("product missing or insufficient stock")
                self._conn.execute("UPDATE products SET stock = stock - ? WHERE id = ?", (qty, product_id))
                cur = self._conn.execute(
                    "INSERT INTO orders (user_id, product_id, qty, amount, status) VALUES (?, ?, ?, ?, 'placed')",
                    (user_id, product_id, qty, round(p["price"] * qty, 2)),
                )
                self._conn.commit()
                return int(cur.lastrowid)
            except Exception:
                self._conn.rollback()
                raise

    def cancel_order(self, order_id: int) -> bool:
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                o = self._conn.execute("SELECT product_id, qty, status FROM orders WHERE id = ?", (order_id,)).fetchone()
                if o is None or o["status"] != "placed":
                    self._conn.commit()
                    return False
                self._conn.execute("UPDATE products SET stock = stock + ? WHERE id = ?", (o["qty"], o["product_id"]))
                self._conn.execute("UPDATE orders SET status = 'cancelled' WHERE id = ?", (order_id,))
                self._conn.commit()
                return True
            except Exception:
                self._conn.rollback()
                raise

    def get_stock(self, product_id: int) -> int:
        with self._lock:
            p = self._conn.execute("SELECT stock FROM products WHERE id = ?", (product_id,)).fetchone()
        if p is None:
            raise ValueError("product not found")
        return int(p["stock"])

    def get_order(self, order_id: int) -> dict:
        with self._lock:
            o = self._conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if o is None:
            raise ValueError("order not found")
        return {"id": o["id"], "order_id": o["id"], "user_id": o["user_id"], "amount": float(o["amount"]), "status": o["status"]}
