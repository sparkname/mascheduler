import sqlite3
import threading
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

app = FastAPI(title="Student Score API")
_lock = threading.Lock()
_conn = sqlite3.connect(":memory:", check_same_thread=False)
_conn.row_factory = sqlite3.Row
with _lock, _conn:
    _conn.execute("CREATE TABLE IF NOT EXISTS students (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, class_name TEXT)")
    _conn.execute("CREATE TABLE IF NOT EXISTS courses (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT)")
    _conn.execute("CREATE TABLE IF NOT EXISTS scores (id INTEGER PRIMARY KEY AUTOINCREMENT, student_id INTEGER, course_id INTEGER, score REAL, UNIQUE(student_id, course_id))")


class StudentIn(BaseModel):
    name: str
    class_name: str


class CourseIn(BaseModel):
    name: str


class ScoreIn(BaseModel):
    student_id: int
    course_id: int
    score: float | None = None


@app.post("/students", status_code=201)
def create_student(b: StudentIn):
    with _lock, _conn:
        cur = _conn.execute("INSERT INTO students (name, class_name) VALUES (?, ?)", (b.name, b.class_name))
        return {"id": cur.lastrowid, "name": b.name, "class_name": b.class_name}


@app.post("/courses", status_code=201)
def create_course(b: CourseIn):
    with _lock, _conn:
        cur = _conn.execute("INSERT INTO courses (name) VALUES (?)", (b.name,))
        return {"id": cur.lastrowid, "name": b.name}


@app.post("/scores")
def upsert_score(b: ScoreIn):
    if b.score is not None and not (0 <= b.score <= 100):
        raise HTTPException(status_code=422, detail="score out of range")
    with _lock, _conn:
        _conn.execute(
            "INSERT INTO scores (student_id, course_id, score) VALUES (?, ?, ?) "
            "ON CONFLICT(student_id, course_id) DO UPDATE SET score = excluded.score",
            (b.student_id, b.course_id, b.score),
        )
        return {"student_id": b.student_id, "course_id": b.course_id, "score": b.score}


@app.get("/courses/{course_id}/ranking")
def ranking(course_id: int):
    with _lock:
        rows = _conn.execute(
            "SELECT s.id AS student_id, s.name AS name, sc.score AS score "
            "FROM scores sc JOIN students s ON s.id = sc.student_id "
            "WHERE sc.course_id = ? ORDER BY sc.score IS NULL, sc.score DESC, s.id",
            (course_id,),
        ).fetchall()
    return [{"student_id": r["student_id"], "name": r["name"], "score": r["score"]} for r in rows]


@app.get("/classes/{class_name}/stats")
def class_stats(class_name: str):
    with _lock:
        vals = [r[0] for r in _conn.execute(
            "SELECT sc.score FROM scores sc JOIN students s ON s.id = sc.student_id WHERE s.class_name = ? AND sc.score IS NOT NULL",
            (class_name,),
        ).fetchall()]
    n = len(vals)
    avg = round(sum(vals) / n, 2) if n else 0.0
    pr = round(sum(1 for v in vals if v >= 60) / n, 2) if n else 0.0
    return {"avg_score": avg, "pass_rate": pr, "valid_count": n}


@app.get("/scores")
def list_scores(limit: int = 20, offset: int = 0):
    with _lock:
        total = _conn.execute("SELECT COUNT(*) FROM scores").fetchone()[0]
        rows = _conn.execute("SELECT student_id, course_id, score FROM scores ORDER BY id LIMIT ? OFFSET ?", (limit, offset)).fetchall()
    return {"total": total, "items": [{"student_id": r["student_id"], "course_id": r["course_id"], "score": r["score"]} for r in rows]}
