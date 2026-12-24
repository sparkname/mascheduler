import json
import sqlite3
import threading
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

app = FastAPI(title="Todo REST API")
_lock = threading.Lock()
_conn = sqlite3.connect(":memory:", check_same_thread=False)
_conn.row_factory = sqlite3.Row
with _lock, _conn:
    _conn.execute("CREATE TABLE IF NOT EXISTS todos (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, tags TEXT, due_ts REAL, status TEXT, deleted INTEGER DEFAULT 0)")


class TodoIn(BaseModel):
    title: str
    tags: list[str] = []
    due_ts: float | None = None


class BatchIn(BaseModel):
    ids: list[int]
    status: str


def _row(r) -> dict:
    return {"id": r["id"], "title": r["title"], "tags": json.loads(r["tags"]), "due_ts": r["due_ts"], "status": r["status"], "deleted": bool(r["deleted"])}


@app.post("/todos", status_code=201)
def create_todo(b: TodoIn):
    with _lock, _conn:
        cur = _conn.execute("INSERT INTO todos (title, tags, due_ts, status, deleted) VALUES (?, ?, ?, 'todo', 0)", (b.title, json.dumps(b.tags), b.due_ts))
        r = _conn.execute("SELECT * FROM todos WHERE id = ?", (cur.lastrowid,)).fetchone()
        return _row(r)


@app.get("/todos")
def list_todos(tag: str | None = None, sort_by_due: str | None = None, include_deleted: bool = False):
    with _lock:
        rows = [_row(r) for r in _conn.execute("SELECT * FROM todos ORDER BY id").fetchall()]
    out = []
    for t in rows:
        if t["deleted"] and not include_deleted:
            continue
        if tag is not None and tag not in t["tags"]:
            continue
        out.append(t)
    if sort_by_due in ("asc", "desc"):
        out.sort(key=lambda t: (t["due_ts"] is None, (t["due_ts"] if t["due_ts"] is not None else 0.0) if sort_by_due == "asc" else -(t["due_ts"] if t["due_ts"] is not None else 0.0)))
    return out


@app.post("/todos/batch_status")
def batch_status(b: BatchIn):
    if b.status not in ("todo", "doing", "done"):
        raise HTTPException(status_code=400, detail="invalid status")
    n = 0
    with _lock, _conn:
        for i in b.ids:
            cur = _conn.execute("UPDATE todos SET status = ? WHERE id = ? AND deleted = 0", (b.status, i))
            n += cur.rowcount
    return {"updated": n}


@app.get("/todos/{todo_id}")
def get_todo(todo_id: int):
    with _lock:
        r = _conn.execute("SELECT * FROM todos WHERE id = ?", (todo_id,)).fetchone()
    if r is None or r["deleted"]:
        raise HTTPException(status_code=404, detail="not found")
    return _row(r)


@app.delete("/todos/{todo_id}")
def soft_delete(todo_id: int):
    with _lock, _conn:
        cur = _conn.execute("UPDATE todos SET deleted = 1 WHERE id = ? AND deleted = 0", (todo_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="not found")
        return {"id": todo_id, "deleted": True}
