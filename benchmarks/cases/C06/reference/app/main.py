import sqlite3
import threading
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

app = FastAPI(title="Multi-tenant RBAC")
_lock = threading.Lock()
_conn = sqlite3.connect(":memory:", check_same_thread=False)
_conn.row_factory = sqlite3.Row
with _lock, _conn:
    _conn.execute("CREATE TABLE IF NOT EXISTS tenants (id TEXT PRIMARY KEY)")
    _conn.execute("CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT)")
    _conn.execute("CREATE TABLE IF NOT EXISTS roles (name TEXT PRIMARY KEY)")
    _conn.execute("CREATE TABLE IF NOT EXISTS permissions (name TEXT PRIMARY KEY)")
    _conn.execute("CREATE TABLE IF NOT EXISTS resources (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id TEXT, name TEXT, content TEXT)")
    _conn.executemany("INSERT OR IGNORE INTO roles (name) VALUES (?)", [("admin",), ("viewer",)])


class ResIn(BaseModel):
    name: str
    content: str = ""


class ResUpdate(BaseModel):
    name: str


class UserIn(BaseModel):
    username: str


@app.post("/resources")
def create_res(b: ResIn, x_tenant_id: str = Header(...), x_user_role: str = Header(default="viewer")):
    if x_user_role != "admin":
        raise HTTPException(status_code=403, detail="admin required")
    with _lock, _conn:
        cur = _conn.execute("INSERT INTO resources (tenant_id, name, content) VALUES (?, ?, ?)", (x_tenant_id, b.name, b.content))
        _conn.execute("INSERT OR IGNORE INTO tenants (id) VALUES (?)", (x_tenant_id,))
        return {"id": cur.lastrowid, "name": b.name, "content": b.content, "tenant_id": x_tenant_id}


@app.get("/resources")
def list_res(x_tenant_id: str = Header(...)):
    with _lock:
        rows = _conn.execute("SELECT * FROM resources WHERE tenant_id = ? ORDER BY id", (x_tenant_id,)).fetchall()
    return [dict(r) for r in rows]


@app.get("/resources/{resource_id}")
def get_res(resource_id: int, x_tenant_id: str = Header(...)):
    with _lock:
        r = _conn.execute("SELECT * FROM resources WHERE id = ? AND tenant_id = ?", (resource_id, x_tenant_id)).fetchone()
    if r is None:
        raise HTTPException(status_code=404, detail="not found")
    return dict(r)


@app.put("/resources/{resource_id}")
def update_res(resource_id: int, b: ResUpdate, x_tenant_id: str = Header(...)):
    with _lock, _conn:
        r = _conn.execute("SELECT * FROM resources WHERE id = ? AND tenant_id = ?", (resource_id, x_tenant_id)).fetchone()
        if r is None:
            raise HTTPException(status_code=404, detail="not found")
        _conn.execute("UPDATE resources SET name = ? WHERE id = ?", (b.name, resource_id))
        return {"id": resource_id, "name": b.name, "content": r["content"], "tenant_id": x_tenant_id}


@app.post("/admin/users")
def admin_create_user(b: UserIn, x_user_role: str = Header(default="viewer")):
    if x_user_role != "admin":
        raise HTTPException(status_code=403, detail="admin role required")
    with _lock, _conn:
        cur = _conn.execute("INSERT INTO users (username) VALUES (?)", (b.username,))
        return {"id": cur.lastrowid, "username": b.username}
