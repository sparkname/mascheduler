import sqlite3
import threading
import time
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

app = FastAPI(title="Book Lending Service")
_lock = threading.Lock()
_conn = sqlite3.connect(":memory:", check_same_thread=False)
_conn.row_factory = sqlite3.Row


def _init():
    with _lock, _conn:
        _conn.execute("CREATE TABLE IF NOT EXISTS books (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, author TEXT, isbn TEXT UNIQUE, total_copies INTEGER, available_copies INTEGER)")
        _conn.execute("CREATE TABLE IF NOT EXISTS loans (id INTEGER PRIMARY KEY AUTOINCREMENT, book_id INTEGER, user_id TEXT, status TEXT, due_ts REAL)")


_init()


class BookIn(BaseModel):
    title: str
    author: str = ""
    isbn: str
    total_copies: int


class BorrowIn(BaseModel):
    book_id: int
    user_id: str
    days: float = 14


class ReturnIn(BaseModel):
    loan_id: int


def _book_dict(row) -> dict:
    return {"id": row["id"], "title": row["title"], "author": row["author"], "isbn": row["isbn"], "total_copies": row["total_copies"], "available_copies": row["available_copies"]}


def _loan_dict(row) -> dict:
    status = row["status"]
    if status == "borrowed" and time.time() > row["due_ts"]:
        status = "overdue"
    return {"id": row["id"], "loan_id": row["id"], "book_id": row["book_id"], "user_id": row["user_id"], "status": status, "due_ts": row["due_ts"]}


@app.post("/books", status_code=201)
def create_book(body: BookIn):
    with _lock, _conn:
        try:
            cur = _conn.execute("INSERT INTO books (title, author, isbn, total_copies, available_copies) VALUES (?, ?, ?, ?, ?)", (body.title, body.author, body.isbn, body.total_copies, body.total_copies))
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail="duplicate isbn") from exc
        row = _conn.execute("SELECT * FROM books WHERE id = ?", (cur.lastrowid,)).fetchone()
        return _book_dict(row)


@app.get("/books")
def list_books():
    with _lock:
        return [_book_dict(r) for r in _conn.execute("SELECT * FROM books ORDER BY id").fetchall()]


@app.get("/books/{book_id}")
def get_book(book_id: int):
    with _lock:
        row = _conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="book not found")
    return _book_dict(row)


@app.post("/borrow")
def borrow(body: BorrowIn):
    with _lock, _conn:
        b = _conn.execute("SELECT * FROM books WHERE id = ?", (body.book_id,)).fetchone()
        if b is None:
            raise HTTPException(status_code=404, detail="book not found")
        if b["available_copies"] <= 0:
            raise HTTPException(status_code=409, detail="no available copies")
        _conn.execute("UPDATE books SET available_copies = available_copies - 1 WHERE id = ?", (body.book_id,))
        due_ts = time.time() + body.days * 86400
        cur = _conn.execute("INSERT INTO loans (book_id, user_id, status, due_ts) VALUES (?, ?, 'borrowed', ?)", (body.book_id, body.user_id, due_ts))
        row = _conn.execute("SELECT * FROM loans WHERE id = ?", (cur.lastrowid,)).fetchone()
        return _loan_dict(row)


@app.post("/return")
def return_book(body: ReturnIn):
    with _lock, _conn:
        l = _conn.execute("SELECT * FROM loans WHERE id = ?", (body.loan_id,)).fetchone()
        if l is None:
            raise HTTPException(status_code=404, detail="loan not found")
        if l["status"] == "returned":
            raise HTTPException(status_code=400, detail="already returned")
        _conn.execute("UPDATE loans SET status = 'returned' WHERE id = ?", (body.loan_id,))
        _conn.execute("UPDATE books SET available_copies = available_copies + 1 WHERE id = ?", (l["book_id"],))
        row = _conn.execute("SELECT * FROM loans WHERE id = ?", (body.loan_id,)).fetchone()
        return _loan_dict(row)


@app.get("/loans")
def list_loans(user_id: str | None = None):
    with _lock:
        if user_id is not None:
            rows = _conn.execute("SELECT * FROM loans WHERE user_id = ? ORDER BY id", (user_id,)).fetchall()
        else:
            rows = _conn.execute("SELECT * FROM loans ORDER BY id").fetchall()
    return [_loan_dict(r) for r in rows]
