import sqlite3
import threading
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

app = FastAPI(title="Blog API")
_lock = threading.Lock()
_conn = sqlite3.connect(":memory:", check_same_thread=False)
_conn.row_factory = sqlite3.Row
with _lock, _conn:
    _conn.execute("CREATE TABLE IF NOT EXISTS posts (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, content TEXT, status TEXT DEFAULT 'draft', comment_count INTEGER DEFAULT 0)")
    _conn.execute("CREATE TABLE IF NOT EXISTS comments (id INTEGER PRIMARY KEY AUTOINCREMENT, post_id INTEGER, author TEXT, content TEXT, parent_id INTEGER)")


class PostIn(BaseModel):
    title: str
    content: str


class CommentIn(BaseModel):
    author: str
    content: str
    parent_id: int | None = None


def _post(r):
    return {"id": r["id"], "title": r["title"], "content": r["content"], "status": r["status"], "comment_count": r["comment_count"]}


def _sync_count(post_id: int):
    cnt = _conn.execute("SELECT COUNT(*) FROM comments WHERE post_id = ?", (post_id,)).fetchone()[0]
    _conn.execute("UPDATE posts SET comment_count = ? WHERE id = ?", (cnt, post_id))


@app.post("/posts", status_code=201)
def create_post(b: PostIn):
    with _lock, _conn:
        cur = _conn.execute("INSERT INTO posts (title, content, status, comment_count) VALUES (?, ?, 'draft', 0)", (b.title, b.content))
        return _post(_conn.execute("SELECT * FROM posts WHERE id = ?", (cur.lastrowid,)).fetchone())


@app.post("/posts/{post_id}/publish")
def publish_post(post_id: int):
    with _lock, _conn:
        if _conn.execute("SELECT id FROM posts WHERE id = ?", (post_id,)).fetchone() is None:
            raise HTTPException(status_code=404, detail="post not found")
        _conn.execute("UPDATE posts SET status = 'published' WHERE id = ?", (post_id,))
        return _post(_conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone())


@app.get("/posts/{post_id}")
def get_post(post_id: int):
    with _lock:
        r = _conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
    if r is None or r["status"] != "published":
        raise HTTPException(status_code=404, detail="post not found")
    return _post(r)


@app.post("/posts/{post_id}/comments", status_code=201)
def add_comment(post_id: int, b: CommentIn):
    with _lock, _conn:
        if _conn.execute("SELECT id FROM posts WHERE id = ?", (post_id,)).fetchone() is None:
            raise HTTPException(status_code=404, detail="post not found")
        if b.parent_id is not None:
            p = _conn.execute("SELECT post_id FROM comments WHERE id = ?", (b.parent_id,)).fetchone()
            if p is None or p["post_id"] != post_id:
                raise HTTPException(status_code=400, detail="invalid parent_id")
        cur = _conn.execute("INSERT INTO comments (post_id, author, content, parent_id) VALUES (?, ?, ?, ?)", (post_id, b.author, b.content, b.parent_id))
        _sync_count(post_id)
        return {"id": cur.lastrowid, "post_id": post_id, "parent_id": b.parent_id, "content": b.content}


@app.get("/posts/{post_id}/comments")
def list_comments(post_id: int):
    with _lock:
        rows = _conn.execute("SELECT id, post_id, parent_id, content FROM comments WHERE post_id = ? ORDER BY id", (post_id,)).fetchall()
    return [dict(r) for r in rows]


@app.delete("/comments/{comment_id}")
def delete_comment(comment_id: int):
    with _lock, _conn:
        row = _conn.execute("SELECT id, post_id FROM comments WHERE id = ?", (comment_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="comment not found")
        to_del = [comment_id]
        frontier = [comment_id]
        while frontier:
            nxt = []
            for pid in frontier:
                children = [r[0] for r in _conn.execute("SELECT id FROM comments WHERE parent_id = ?", (pid,)).fetchall()]
                to_del.extend(children)
                nxt.extend(children)
            frontier = nxt
        for cid in to_del:
            _conn.execute("DELETE FROM comments WHERE id = ?", (cid,))
        _sync_count(row["post_id"])
        return {"deleted": len(to_del)}
