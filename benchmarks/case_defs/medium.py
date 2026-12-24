"""Sealed case specs M01-M10 (medium CRUD & business logic tasks, §9.3)."""
from __future__ import annotations

from textwrap import dedent

MEDIUM_CASES: list[dict] = [
    # ------------------------------------------------------------------ M01
    {
        "id": "M01",
        "title": "图书借阅管理接口",
        "level": "medium",
        "kind": "fastapi",
        "requirement": "设计并实现 FastAPI 图书与借阅 CRUD，含库存副本数控制、借书/还书状态流转与逾期标记",
        "preferred_role_hints": ["api", "database", "python"],
        "contract": (
            "交付入口固定为 app/main.py（必须暴露 FastAPI 应用对象 app，所有测试通过 from app.main import app 与 TestClient(app) 调用；"
            "持久化使用 SQLite，内存库须配 check_same_thread=False 与 StaticPool，或使用临时文件 SQLite，禁止连接 MySQL）。"
            "必须严格实现以下 REST 路径与契约（路径名与字段名一字不差）：\n"
            "1. POST /books：JSON {\"title\": str, \"author\": str, \"isbn\": str, \"total_copies\": int}；成功返回 200 或 201，"
            "响应 JSON 至少含整数 `id` 与 `available_copies`（初始等于 total_copies）；支持 GET /books（返回图书 list）与 GET /books/{book_id}（不存在 404）。\n"
            "2. POST /borrow：JSON {\"book_id\": int, \"user_id\": str, \"days\": float = 14}（days 支持负数便于测试逾期，到期时间 due_ts = time.time() + days*86400）；"
            "成功返回 200，响应 JSON 含 `loan_id`（int）与 `id`（int，等于 loan_id）以及 `status`（值为 \"borrowed\"）；"
            "可借副本不足时返回 HTTP 409（不创建借阅记录、副本数不变），book_id 不存在返回 404；成功借出后 available_copies 减 1。\n"
            "3. POST /return：JSON {\"loan_id\": int}；成功返回 200 并将该书 available_copies 加 1，借阅状态置为 \"returned\"，响应 JSON 含 `status` 字段；"
            "重复还书返回 HTTP 400，loan_id 不存在返回 404。\n"
            "4. GET /loans：返回借阅记录 JSON 数组（支持可选查询参数 user_id 过滤）。每条记录至少含 `id`, `book_id`, `user_id`, `status`, `due_ts`；"
            "未归还且当前时间已超过 due_ts 的借阅记录，查询时 status 必须为 \"overdue\"（已归还记录保持 \"returned\"）。"
            "建表使用 books 与 loans 表；另生成 README.md 说明启动与接口。"
        ),
        "test_code": dedent(
            '''
            import itertools
            import time
            import pytest
            from fastapi.testclient import TestClient
            from app.main import app

            IDS = itertools.count(1000)


            @pytest.fixture(scope="module")
            def client():
                with TestClient(app) as c:
                    yield c


            def make_book(client, copies=2):
                tag = next(IDS)
                r = client.post("/books", json={"title": f"Book{tag}", "author": "A", "isbn": f"ISBN-{tag}", "total_copies": copies})
                assert r.status_code in (200, 201), r.text
                data = r.json()
                assert "id" in data and data["available_copies"] == copies
                return data["id"]


            def test_copy_decrement_and_out_of_stock_409(client):
                bid = make_book(client, copies=1)
                r1 = client.post("/borrow", json={"book_id": bid, "user_id": "alice", "days": 5})
                assert r1.status_code == 200, r1.text
                assert r1.json()["status"] == "borrowed"
                assert client.get(f"/books/{bid}").json()["available_copies"] == 0
                r2 = client.post("/borrow", json={"book_id": bid, "user_id": "bob"})
                assert r2.status_code == 409
                assert client.get(f"/books/{bid}").json()["available_copies"] == 0


            def test_return_restores_stock_and_double_return_400(client):
                bid = make_book(client, copies=1)
                lid = client.post("/borrow", json={"book_id": bid, "user_id": "u1"}).json()["loan_id"]
                rr = client.post("/return", json={"loan_id": lid})
                assert rr.status_code == 200 and rr.json()["status"] == "returned"
                assert client.get(f"/books/{bid}").json()["available_copies"] == 1
                assert client.post("/return", json={"loan_id": lid}).status_code == 400
                assert client.post("/return", json={"loan_id": 99999999}).status_code == 404


            def test_overdue_marking(client):
                bid = make_book(client, copies=3)
                lid = client.post("/borrow", json={"book_id": bid, "user_id": "late_user", "days": -1}).json()["loan_id"]
                rows = client.get("/loans", params={"user_id": "late_user"}).json()
                rec = next(x for x in rows if x["id"] == lid)
                assert rec["status"] == "overdue"
                assert client.post("/return", json={"loan_id": lid}).status_code == 200
                rec2 = next(x for x in client.get("/loans", params={"user_id": "late_user"}).json() if x["id"] == lid)
                assert rec2["status"] == "returned"


            def test_missing_book_404(client):
                assert client.post("/borrow", json={"book_id": 98765432, "user_id": "x"}).status_code == 404
            '''
        ).strip(),
        "reference": {
            "app/__init__.py": "",
            "app/main.py": dedent(
                '''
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
                '''
            ).strip(),
            "README.md": "# 图书借阅系统\n\n## 启动\n`uvicorn app.main:app --host 0.0.0.0 --port 8000`\n\n## 接口\nPOST /books, GET /books, POST /borrow, POST /return, GET /loans\n",
        },
        "acceptance": [
            {"type": "entry_file", "path": "app/main.py", "min_bytes": 300},
            {
                "type": "openapi_paths",
                "name": "OpenAPI 声明图书与借阅核心路径",
                "routes": [["POST", "/books"], ["GET", "/books"], ["POST", "/borrow"], ["POST", "/return"], ["GET", "/loans"]],
            },
            {"type": "schema_tokens", "name": "books 与 loans 数据表定义", "tokens": ["books", "loans", "available_copies"]},
        ],
    },
    # ------------------------------------------------------------------ M02
    {
        "id": "M02",
        "title": "商品订单与库存扣减",
        "level": "medium",
        "kind": "module",
        "requirement": "实现商品、订单两张表的下单逻辑，下单原子扣减库存，支持取消订单回补库存与超卖防护",
        "preferred_role_hints": ["python", "database", "coding"],
        "contract": (
            "交付 solution.py，顶层定义类 OrderService(db_path: str = ':memory:')（内部使用标准库 sqlite3，db_path=':memory:' 时跨线程访问须 "
            "check_same_thread=False 并加 threading.Lock 保护事务）。方法签名与规则：\n"
            "- create_product(name: str, price: float, stock: int) -> int：创建商品返回整数 product_id；price<0 或 stock<0 抛 ValueError。\n"
            "- place_order(user_id: str, product_id: int, qty: int) -> int：校验 qty>0、商品存在且当前库存 >= qty，原子扣减库存并创建订单返回整数 order_id，"
            "订单小计金额 amount = round(price * qty, 2)，初始 status='placed'；库存不足、商品不存在或 qty<=0 时抛 ValueError，且库存保持不变（不产生订单）。\n"
            "- cancel_order(order_id: int) -> bool：订单存在且 status=='placed' 时回补库存并将状态改为 'cancelled' 返回 True；订单不存在或已取消返回 False 且不再回补。\n"
            "- get_stock(product_id: int) -> int：返回当前库存；商品不存在抛 ValueError。\n"
            "- get_order(order_id: int) -> dict：返回含 `order_id`/`id`、`amount`（float 小计）、`status`（'placed' 或 'cancelled'）、`user_id` 的 dict，不存在抛 ValueError。\n"
            "必须防超卖：高并发下成交订单总件数绝不超过初始库存。"
        ),
        "test_code": dedent(
            '''
            from concurrent.futures import ThreadPoolExecutor
            from solution import OrderService


            def test_atomic_stock_and_subtotal():
                s = OrderService(":memory:")
                pid = s.create_product("键盘", 99.99, 5)
                oid = s.place_order("u1", pid, 2)
                assert s.get_stock(pid) == 3
                info = s.get_order(oid)
                assert abs(info["amount"] - 199.98) < 1e-6 and info["status"] == "placed"


            def test_insufficient_stock_raises_without_change():
                s = OrderService(":memory:")
                pid = s.create_product("鼠标", 50.0, 2)
                s.place_order("u1", pid, 2)
                try:
                    s.place_order("u2", pid, 1)
                    raise AssertionError("expected ValueError for oversell")
                except ValueError:
                    pass
                assert s.get_stock(pid) == 0


            def test_cancel_restores_stock_once():
                s = OrderService(":memory:")
                pid = s.create_product("显示器", 1000.0, 4)
                oid = s.place_order("u1", pid, 2)
                assert s.cancel_order(oid) is True
                assert s.get_stock(pid) == 4
                assert s.get_order(oid)["status"] == "cancelled"
                assert s.cancel_order(oid) is False
                assert s.get_stock(pid) == 4
                assert s.cancel_order(999999) is False


            def test_concurrent_no_oversell():
                s = OrderService(":memory:")
                pid = s.create_product("抢购品", 10.0, 25)

                def buy(i):
                    try:
                        s.place_order(f"u{i}", pid, 1)
                        return True
                    except ValueError:
                        return False

                with ThreadPoolExecutor(max_workers=16) as ex:
                    outcomes = list(ex.map(buy, range(100)))
                assert sum(1 for x in outcomes if x) == 25
                assert s.get_stock(pid) == 0
            '''
        ).strip(),
        "reference": {
            "solution.py": dedent(
                '''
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
                '''
            ).strip(),
            "README.md": "# 订单库存模块\n\n## 快速开始\nOrderService 提供下单、取消与库存查询。\n\n## 事务说明\nBEGIN IMMEDIATE 保证原子扣减。\n",
        },
        "acceptance": [
            {"type": "entry_file", "path": "solution.py", "min_bytes": 250},
            {"type": "schema_tokens", "name": "商品与订单表及字段定义", "tokens": ["products", "orders", "stock"]},
        ],
    },
    # ------------------------------------------------------------------ M03
    {
        "id": "M03",
        "title": "学生成绩管理与统计 API",
        "level": "medium",
        "kind": "fastapi",
        "requirement": "实现学生/课程/成绩模型，提供录入成绩、按课程排名、按班级计算均分与及格率的 REST 接口",
        "preferred_role_hints": ["api", "database", "python"],
        "contract": (
            "交付 app/main.py 暴露 app（FastAPI + SQLite，内存库须 StaticPool + check_same_thread=False 或临时文件 SQLite）。严格实现以下路径与契约：\n"
            "1. POST /students：JSON {\"name\": str, \"class_name\": str} -> 200/201，响应含整数 `id`。\n"
            "2. POST /courses：JSON {\"name\": str} -> 200/201，响应含整数 `id`。\n"
            "3. POST /scores：JSON {\"student_id\": int, \"course_id\": int, \"score\": float | None}（score=None 表示缺考；非 None 为 0~100 分数，"
            "超出 0~100 返回 422 或 400）-> 200/201。同一 (student_id, course_id) 重复录入时更新覆盖分数。\n"
            "4. GET /courses/{course_id}/ranking -> 200：返回 JSON 数组，每项含 `student_id` (int)、`name` (str)、`score` (float | None)，"
            "按 score 从高到低排序，缺考 score=None 排在最后。\n"
            "5. GET /classes/{class_name}/stats -> 200：返回 JSON 对象含 `avg_score`（float：该班所有非 None 成绩均分，round 2 位小数，无非空成绩为 0.0）与 "
            "`pass_rate`（float：非 None 成绩中 >=60 分者所占比例 0~1 之间，round 2 位小数）以及 `valid_count`（int 非 None 成绩条数）。注意缺考不计入均分与及格率分母。\n"
            "6. GET /scores：支持查询参数 `limit`（int，默认 20）与 `offset`（int，默认 0）-> 200 返回 {\"total\": int, \"items\": list}，"
            "total 为成绩记录总条数，items 为跳过 offset 后最多 limit 条的切片。"
        ),
        "test_code": dedent(
            '''
            import itertools
            import pytest
            from fastapi.testclient import TestClient
            from app.main import app

            SEQ = itertools.count(50000)


            @pytest.fixture(scope="module")
            def client():
                with TestClient(app) as c:
                    yield c


            def setup_class_students(client):
                tag = next(SEQ)
                cls = f"class_{tag}"
                sids = []
                for i in range(4):
                    r = client.post("/students", json={"name": f"s{i}_{tag}", "class_name": cls})
                    assert r.status_code in (200, 201)
                    sids.append(r.json()["id"])
                c1 = client.post("/courses", json={"name": f"math_{tag}"}).json()["id"]
                c2 = client.post("/courses", json={"name": f"eng_{tag}"}).json()["id"]
                other_sids = [client.post("/students", json={"name": f"o{i}_{tag}", "class_name": f"other_{tag}"}).json()["id"] for i in range(3)]
                # 本班分数 80, 90, None(缺考), 50 -> 均分 (80+90+50)/3 = 73.33，及格率 2/3 = 0.67
                vals = [(sids[0], c1, 80), (sids[1], c1, 90), (sids[2], c1, None), (sids[3], c1, 50),
                        (other_sids[0], c2, 70), (other_sids[1], c2, 60), (other_sids[2], c2, 40)]
                for sid, cid, sc in vals:
                    rr = client.post("/scores", json={"student_id": sid, "course_id": cid, "score": sc})
                    assert rr.status_code in (200, 201), rr.text
                return cls, sids, c1, c2


            def test_class_stats_ignore_absent_and_rounding(client):
                cls, _sids, _c1, _c2 = setup_class_students(client)
                r = client.get(f"/classes/{cls}/stats")
                assert r.status_code == 200
                d = r.json()
                assert abs(d["avg_score"] - 73.33) < 1e-6
                assert abs(d["pass_rate"] - 0.67) < 1e-6
                assert d["valid_count"] == 3


            def test_ranking_desc_with_absent_last(client):
                _cls, sids, c1, _c2 = setup_class_students(client)
                rows = client.get(f"/courses/{c1}/ranking").json()
                assert isinstance(rows, list) and len(rows) >= 4
                mine = [x for x in rows if x["student_id"] in sids]
                assert mine[0]["score"] == 90 and mine[-1]["score"] is None
                scores = [x["score"] for x in mine]
                non_null = [s for s in scores if s is not None]
                assert non_null == sorted(non_null, reverse=True)


            def test_score_upsert_and_pagination_total(client):
                cls, sids, c1, _c2 = setup_class_students(client)
                client.post("/scores", json={"student_id": sids[3], "course_id": c1, "score": 60})
                before = client.get("/scores", params={"limit": 100, "offset": 0}).json()["total"]
                page1 = client.get("/scores", params={"limit": 2, "offset": 0}).json()
                assert page1["total"] == before and len(page1["items"]) == 2
                last_page = client.get("/scores", params={"limit": 2, "offset": before - 1}).json()
                assert len(last_page["items"]) == 1
            '''
        ).strip(),
        "reference": {
            "app/__init__.py": "",
            "app/main.py": dedent(
                '''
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
                '''
            ).strip(),
            "README.md": "# 成绩统计 API\n\n## 启动\nuvicorn app.main:app\n\n## 接口\n/students /courses /scores 等接口。\n",
        },
        "acceptance": [
            {"type": "entry_file", "path": "app/main.py", "min_bytes": 300},
            {
                "type": "openapi_paths",
                "name": "OpenAPI 声明学生成绩统计路径",
                "routes": [["POST", "/students"], ["POST", "/courses"], ["POST", "/scores"], ["GET", "/scores"]],
            },
            {"type": "schema_tokens", "tokens": ["students", "courses", "scores", "avg_score", "pass_rate"]},
        ],
    },
    # ------------------------------------------------------------------ M04
    {
        "id": "M04",
        "title": "待办事项 REST 服务",
        "level": "medium",
        "kind": "fastapi",
        "requirement": "带标签筛选、截止时间排序、状态批量更新与软删除的 Todo FastAPI 服务，含 OpenAPI 文档与 README",
        "preferred_role_hints": ["api", "python", "database"],
        "contract": (
            "交付 app/main.py 暴露 app（FastAPI + SQLite），并在 README.md 中写明启动命令（必须出现 `uvicorn` 字样）与包含 `/todos` 的接口列表章节（README >= 250 字符）。"
            "严格实现以下接口与 JSON 契约：\n"
            "1. POST /todos：JSON {\"title\": str, \"tags\": list[str] = [], \"due_ts\": float | None = None} -> 200/201，响应含 `id` (int)、`title`、`tags` (list)、`due_ts`、`status`（默认 \"todo\"）、`deleted`（默认 false，布尔）。\n"
            "2. GET /todos：支持查询参数 `tag`（str，可选，只返回 tags 中包含该字符串标签的未软删项）、`sort_by_due`（str，可选 'asc' 或 'desc'：按 due_ts 升/降序，due_ts 为 None 的项无论升降序都排在最后）与 `include_deleted`（bool 默认 False）。"
            "默认不返回软删除项；返回 JSON 数组（每个元素同上结构）。\n"
            "3. POST /todos/batch_status：JSON {\"ids\": list[int], \"status\": str}（status 取 'todo'/'doing'/'done'）-> 200 返回 {\"updated\": int}（实际更新到的未删除任务数）并持久化 status。\n"
            "4. GET /todos/{todo_id} -> 200 返回单个 todo（含上述字段），不存在返回 404。\n"
            "5. DELETE /todos/{todo_id} -> 200 软删除（标记 deleted=true 或等价存储，不要物理删行导致统计混乱；随后默认 GET /todos 不含该条），不存在返回 404。\n"
            "注意：路由声明顺序确保 `/todos/batch_status` 不被 `/todos/{todo_id}` 的字符串路由误捕获。"
        ),
        "test_code": dedent(
            '''
            import itertools
            import pytest
            from fastapi.testclient import TestClient
            from app.main import app

            SEQ = itertools.count(700)


            @pytest.fixture(scope="module")
            def client():
                with TestClient(app) as c:
                    yield c


            def mk(client, title, tags, due):
                r = client.post("/todos", json={"title": f"{title}_{next(SEQ)}", "tags": tags, "due_ts": due})
                assert r.status_code in (200, 201), r.text
                return r.json()["id"]


            def test_tag_filter_and_due_sort(client):
                a = mk(client, "a", ["work_tag_x", "u"], 300.0)
                b = mk(client, "b", ["home_tag_x"], 100.0)
                c = mk(client, "c", ["work_tag_x"], None)
                d = mk(client, "d", ["work_tag_x"], 200.0)
                by_tag = client.get("/todos", params={"tag": "work_tag_x"}).json()
                ids = {t["id"] for t in by_tag}
                assert {a, c, d} <= ids and b not in ids
                asc = client.get("/todos", params={"tag": "work_tag_x", "sort_by_due": "asc"}).json()
                assert [t["id"] for t in asc if t["id"] in {a, c, d}] == [d, a, c]
                desc = client.get("/todos", params={"tag": "work_tag_x", "sort_by_due": "desc"}).json()
                assert [t["id"] for t in desc if t["id"] in {a, c, d}] == [a, d, c]


            def test_batch_status_and_soft_delete(client):
                x = mk(client, "x", ["batch"], 10)
                y = mk(client, "y", ["batch"], 20)
                r = client.post("/todos/batch_status", json={"ids": [x, y, 999999], "status": "done"})
                assert r.status_code == 200 and r.json()["updated"] == 2
                assert client.get(f"/todos/{x}").json()["status"] == "done"
                dr = client.delete(f"/todos/{x}")
                assert dr.status_code == 200
                listed = [t["id"] for t in client.get("/todos").json()]
                assert x not in listed and y in listed
                assert client.get(f"/todos/{x}").status_code == 404
            '''
        ).strip(),
        "reference": {
            "app/__init__.py": "",
            "app/main.py": dedent(
                '''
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
                '''
            ).strip(),
            "README.md": dedent(
                '''
                # Todo REST 服务

                ## 快速启动
                安装依赖后运行：`uvicorn app.main:app --reload --port 8000`，OpenAPI 文档位于 /docs。

                ## 接口列表
                - POST /todos：创建待办
                - GET /todos：标签筛选与截止时间排序
                - POST /todos/batch_status：批量更新状态
                - GET /todos/{todo_id}：详情
                - DELETE /todos/{todo_id}：软删除
                '''
            ).strip(),
        },
        "acceptance": [
            {"type": "entry_file", "path": "app/main.py", "min_bytes": 300},
            {
                "type": "openapi_paths",
                "name": "OpenAPI 声明 Todo 核心路由",
                "routes": [["POST", "/todos"], ["GET", "/todos"], ["POST", "/todos/batch_status"], ["DELETE", "/todos/{todo_id}"]],
            },
            {
                "type": "readme",
                "name": "README 包含启动命令与 /todos 接口说明",
                "min_chars": 200,
                "must_contain": ["uvicorn", "/todos"],
            },
        ],
    },
    # ------------------------------------------------------------------ M05
    {
        "id": "M05",
        "title": "博客文章与评论系统",
        "level": "medium",
        "kind": "fastapi",
        "requirement": "实现文章发布、草稿/发布状态、评论楼中楼回复与文章评论计数同步更新",
        "preferred_role_hints": ["api", "database", "python"],
        "contract": (
            "交付 app/main.py 暴露 app（FastAPI + SQLite）。严格实现以下接口与契约：\n"
            "1. POST /posts：JSON {\"title\": str, \"content\": str} -> 200/201 返回 {\"id\": int, \"status\": \"draft\", \"comment_count\": 0, ...}。\n"
            "2. POST /posts/{post_id}/publish -> 200：将文章状态改为 \"published\"（不存在 404），返回更新后文章 dict。\n"
            "3. GET /posts/{post_id}：公开详情——若文章 status 不是 \"published\"（草稿）必须返回 404（草稿不可公开访问）；已发布返回 200，"
            "响应含 `id`, `title`, `content`, `status`, `comment_count` (int)。\n"
            "4. POST /posts/{post_id}/comments：JSON {\"author\": str, \"content\": str, \"parent_id\": int | None = None} -> 200/201 返回含整数 `id` 与 `parent_id` 的 dict；"
            "post_id 不存在返回 404；若 parent_id 非 None 但该父评论不属于该文章（或不存在）返回 HTTP 400。评论创建成功后文章 comment_count +1。\n"
            "5. GET /posts/{post_id}/comments -> 200 返回该文章全部现存评论数组（含 id, parent_id, content）。\n"
            "6. DELETE /comments/{comment_id} -> 200：删除该评论并级联删除其所有子回复（后代回复一并删除），随后该文章 comment_count 必须精确等于 GET 评论列表的当前长度；"
            "comment_id 不存在返回 404。"
        ),
        "test_code": dedent(
            '''
            import itertools
            import pytest
            from fastapi.testclient import TestClient
            from app.main import app

            SEQ = itertools.count(8800)


            @pytest.fixture(scope="module")
            def client():
                with TestClient(app) as c:
                    yield c


            def make_post(client):
                r = client.post("/posts", json={"title": f"t{next(SEQ)}", "content": "body"})
                assert r.status_code in (200, 201), r.text
                return r.json()["id"]


            def test_draft_inaccessible_until_published(client):
                pid = make_post(client)
                assert client.get(f"/posts/{pid}").status_code == 404
                pub = client.post(f"/posts/{pid}/publish")
                assert pub.status_code == 200
                r = client.get(f"/posts/{pid}")
                assert r.status_code == 200 and r.json()["status"] == "published"


            def test_comment_count_sync_and_nested_delete(client):
                pid = make_post(client)
                client.post(f"/posts/{pid}/publish")
                c1 = client.post(f"/posts/{pid}/comments", json={"author": "u1", "content": "top1"}).json()["id"]
                c2 = client.post(f"/posts/{pid}/comments", json={"author": "u2", "content": "reply1", "parent_id": c1}).json()["id"]
                c3 = client.post(f"/posts/{pid}/comments", json={"author": "u3", "content": "reply2", "parent_id": c2}).json()["id"]
                other = client.post(f"/posts/{pid}/comments", json={"author": "u4", "content": "top2"}).json()["id"]
                cnt = client.get(f"/posts/{pid}").json()["comment_count"]
                assert cnt == 4
                assert client.delete(f"/comments/{c1}").status_code == 200
                assert client.get(f"/posts/{pid}").json()["comment_count"] == 1
                remaining = [x["id"] for x in client.get(f"/posts/{pid}/comments").json()]
                assert remaining == [other]
                assert client.delete(f"/comments/{other}").status_code == 200
                assert client.get(f"/posts/{pid}").json()["comment_count"] == 0


            def test_invalid_parent_rejected(client):
                p1 = make_post(client)
                p2 = make_post(client)
                ca = client.post(f"/posts/{p1}/comments", json={"author": "a", "content": "x"}).json()["id"]
                bad = client.post(f"/posts/{p2}/comments", json={"author": "b", "content": "y", "parent_id": ca})
                assert bad.status_code == 400
            '''
        ).strip(),
        "reference": {
            "app/__init__.py": "",
            "app/main.py": dedent(
                '''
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
                '''
            ).strip(),
            "README.md": "# 博客评论系统\n\n## 启动\nuvicorn app.main:app\n\n## 接口\n/posts, /comments 等接口。\n",
        },
        "acceptance": [
            {"type": "entry_file", "path": "app/main.py", "min_bytes": 300},
            {
                "type": "openapi_paths",
                "name": "OpenAPI 声明文章与评论路由",
                "routes": [["POST", "/posts"], ["POST", "/posts/{post_id}/publish"], ["POST", "/posts/{post_id}/comments"], ["GET", "/posts/{post_id}/comments"], ["DELETE", "/comments/{comment_id}"]],
            },
            {"type": "schema_tokens", "tokens": ["posts", "comments", "comment_count", "parent_id"]},
        ],
    },
    # ------------------------------------------------------------------ M06
    {
        "id": "M06",
        "title": "优惠券发放与核销",
        "level": "medium",
        "kind": "module",
        "requirement": "实现优惠券模板（满减/折扣、有效期、发行量）领取与下单核销逻辑，防一人超领与过期使用",
        "preferred_role_hints": ["python", "coding", "algorithm"],
        "contract": (
            "交付 solution.py，顶层定义类 CouponService()（无参构造）。方法签名：\n"
            "- create_template(kind: str, value: float, min_amount: float = 0.0, valid_days: float = 7, total_count: int = 100, per_user_limit: int = 1, start_ts: float | None = None) -> int："
            "创建模板返回 template_id。kind 只能是 'full_reduce'（满减：优惠 value 元）或 'discount'（折扣：value 为折扣率如 0.8 表示 8 折，优惠金额 = order_amount * (1 - value)）。\n"
            "- claim(user_id: str, template_id: int, now: float | None = None) -> int：领取一张券返回 coupon_id。以下情况抛 ValueError：模板不存在；"
            "累计领取数已达 total_count（超库存）；该用户累计领取数已达 per_user_limit（超人均限领）。now 为 None 时用 time.time()。\n"
            "- redeem(user_id: str, coupon_id: int, order_amount: float, now: float | None = None) -> float：核销返回实际优惠金额（float，保留 2 位小数）。"
            "以下情况抛 ValueError 且券状态不变：券不存在或不属于该 user_id；券已被核销过（不可重复核销）；当前时间 now 晚于领取时间 + valid_days*86400（过期不可用）；"
            "order_amount 小于 min_amount（不满足满减/折扣门槛）。满减优惠额为 min(value, order_amount)，折扣优惠额为 round(order_amount*(1-value), 2)，均非负。"
        ),
        "test_code": dedent(
            '''
            from solution import CouponService


            def test_full_reduce_threshold_and_once():
                s = CouponService()
                tid = s.create_template("full_reduce", 20.0, min_amount=100.0, total_count=10, per_user_limit=2)
                cid = s.claim("alice", tid, now=1000.0)
                for bad_amount in (99.99, 50.0):
                    try:
                        s.redeem("alice", cid, bad_amount, now=1001.0)
                        raise AssertionError("below threshold must fail")
                    except ValueError:
                        pass
                assert s.redeem("alice", cid, 120.0, now=1002.0) == 20.0
                try:
                    s.redeem("alice", cid, 120.0, now=1003.0)
                    raise AssertionError("second redeem must fail")
                except ValueError:
                    pass


            def test_discount_rate_and_wrong_owner():
                s = CouponService()
                tid = s.create_template("discount", 0.8, min_amount=50.0, total_count=5, per_user_limit=1)
                cid = s.claim("u1", tid, now=0.0)
                try:
                    s.redeem("u2", cid, 200.0, now=1.0)
                    raise AssertionError("wrong user must fail")
                except ValueError:
                    pass
                assert abs(s.redeem("u1", cid, 200.0, now=2.0) - 40.0) < 1e-6


            def test_stock_and_per_user_limits():
                s = CouponService()
                tid = s.create_template("full_reduce", 5.0, total_count=3, per_user_limit=2)
                s.claim("a", tid)
                s.claim("a", tid)
                try:
                    s.claim("a", tid)
                    raise AssertionError("over per_user_limit")
                except ValueError:
                    pass
                s.claim("b", tid)
                try:
                    s.claim("c", tid)
                    raise AssertionError("over total_count")
                except ValueError:
                    pass


            def test_expiry_rejected():
                s = CouponService()
                tid = s.create_template("full_reduce", 10.0, valid_days=7, total_count=5, per_user_limit=1)
                cid = s.claim("u", tid, now=100.0)
                try:
                    s.redeem("u", cid, 50.0, now=100.0 + 8 * 86400)
                    raise AssertionError("expired coupon must fail")
                except ValueError:
                    pass
            '''
        ).strip(),
        "reference": {
            "solution.py": dedent(
                '''
                import time


                class CouponService:
                    def __init__(self):
                        self._templates: dict[int, dict] = {}
                        self._coupons: dict[int, dict] = {}
                        self._next_tid = 1
                        self._next_cid = 1

                    def create_template(self, kind: str, value: float, min_amount: float = 0.0, valid_days: float = 7, total_count: int = 100, per_user_limit: int = 1, start_ts: float | None = None) -> int:
                        if kind not in ("full_reduce", "discount"):
                            raise ValueError("kind must be full_reduce or discount")
                        tid = self._next_tid
                        self._next_tid += 1
                        self._templates[tid] = {
                            "kind": kind, "value": float(value), "min_amount": float(min_amount),
                            "valid_days": float(valid_days), "total_count": int(total_count),
                            "per_user_limit": int(per_user_limit), "start_ts": start_ts, "claimed": 0,
                        }
                        return tid

                    def claim(self, user_id: str, template_id: int, now: float | None = None) -> int:
                        t = self._templates.get(template_id)
                        if t is None:
                            raise ValueError("template not found")
                        ts = time.time() if now is None else float(now)
                        if t["start_ts"] is not None and ts < t["start_ts"]:
                            raise ValueError("claim not started")
                        if t["claimed"] >= t["total_count"]:
                            raise ValueError("template out of stock")
                        user_cnt = sum(1 for c in self._coupons.values() if c["template_id"] == template_id and c["user_id"] == user_id)
                        if user_cnt >= t["per_user_limit"]:
                            raise ValueError("per-user limit exceeded")
                        cid = self._next_cid
                        self._next_cid += 1
                        self._coupons[cid] = {"user_id": user_id, "template_id": template_id, "claim_ts": ts, "used": False}
                        t["claimed"] += 1
                        return cid

                    def redeem(self, user_id: str, coupon_id: int, order_amount: float, now: float | None = None) -> float:
                        c = self._coupons.get(coupon_id)
                        if c is None or c["user_id"] != user_id:
                            raise ValueError("coupon not found for user")
                        if c["used"]:
                            raise ValueError("coupon already used")
                        ts = time.time() if now is None else float(now)
                        t = self._templates[c["template_id"]]
                        if ts > c["claim_ts"] + t["valid_days"] * 86400:
                            raise ValueError("coupon expired")
                        if order_amount < t["min_amount"]:
                            raise ValueError("order below minimum amount")
                        if t["kind"] == "full_reduce":
                            disc = min(t["value"], order_amount)
                        else:
                            disc = order_amount * (1.0 - t["value"])
                        c["used"] = True
                        return round(max(0.0, disc), 2)
                '''
            ).strip(),
            "README.md": "# 优惠券核销\n\n## 快速开始\nCouponService 支持模板、领券与核销。\n",
        },
        "acceptance": [
            {"type": "entry_file", "path": "solution.py", "min_bytes": 250},
            {"type": "schema_tokens", "tokens": ["CouponService", "create_template", "claim", "redeem"]},
        ],
    },
    # ------------------------------------------------------------------ M07
    {
        "id": "M07",
        "title": "会议室预约冲突检测",
        "level": "medium",
        "kind": "module",
        "requirement": "实现会议室、预约时段管理接口，拒绝同一会议室时间段重叠的预约，支持全天空闲时段查询",
        "preferred_role_hints": ["python", "coding", "algorithm"],
        "contract": (
            "交付 solution.py，顶层定义类 MeetingRoomService()（无参构造）。方法签名：\n"
            "- add_room(room_id: str) -> None：注册会议室（重复添加幂等不报错）。\n"
            "- book(room_id: str, user_id: str, start_ts: float, end_ts: float) -> int：成功返回整数 booking_id。"
            "规则：start_ts 必须严格小于 end_ts 否则抛 ValueError；room_id 未注册抛 ValueError；"
            "与同一会议室已有未取消预约采用半开区间 [start_ts, end_ts) 判定重叠（即前一场 end_ts 等于后一场 start_ts 边界相接不算冲突），"
            "重叠时抛 ValueError 且不写入；不同会议室之间互不影响，跨天时段正常支持。\n"
            "- cancel(booking_id: int) -> bool：取消已存在且未取消的预约返回 True，不存在或已取消返回 False。\n"
            "- free_slots(room_id: str, day_start_ts: float, day_end_ts: float) -> list[tuple[int, int]]：返回该会议室在 [day_start_ts, day_end_ts] 内扣除所有有效预约后的空闲时段列表，"
            "按起始时间升序返回非空整数元组列表 [(s1,e1),(s2,e2),...]（各空闲段互不重叠且与预约段无缝衔接）；room_id 不存在抛 ValueError。"
        ),
        "test_code": dedent(
            '''
            from solution import MeetingRoomService

            BASE = 1767225600  # fixed epoch base


            def test_adjacent_boundary_allowed_overlap_rejected():
                s = MeetingRoomService()
                s.add_room("R1")
                b1 = s.book("R1", "u1", BASE, BASE + 3600)
                # 相接不算冲突
                b2 = s.book("R1", "u2", BASE + 3600, BASE + 7200)
                assert isinstance(b1, int) and isinstance(b2, int)
                # 真重叠拒绝
                for st, en in [(BASE + 1800, BASE + 5400), (BASE - 10, BASE + 1), (BASE, BASE + 3600)]:
                    try:
                        s.book("R1", "u3", st, en)
                        raise AssertionError("overlap must raise ValueError")
                    except ValueError:
                        pass
                # 不同会议室不受影响
                s.add_room("R2")
                s.book("R2", "u3", BASE, BASE + 3600)


            def test_free_slots_and_cancel_rebook():
                s = MeetingRoomService()
                s.add_room("M")
                b1 = s.book("M", "a", BASE + 3600, BASE + 7200)
                s.book("M", "b", BASE + 10800, BASE + 14400)
                slots = s.free_slots("M", BASE, BASE + 86400)
                assert slots == [
                    (BASE, BASE + 3600),
                    (BASE + 7200, BASE + 10800),
                    (BASE + 14400, BASE + 86400),
                ]
                assert s.cancel(b1) is True
                assert s.cancel(b1) is False
                s.book("M", "c", BASE + 3600, BASE + 7200)


            def test_invalid_time_and_missing_room():
                s = MeetingRoomService()
                s.add_room("A")
                for st, en in [(100, 100), (200, 100)]:
                    try:
                        s.book("A", "u", st, en)
                        raise AssertionError("expected ValueError")
                    except ValueError:
                        pass
            '''
        ).strip(),
        "reference": {
            "solution.py": dedent(
                '''
                class MeetingRoomService:
                    def __init__(self):
                        self._rooms: set[str] = set()
                        self._bookings: dict[int, dict] = {}
                        self._next = 1

                    def add_room(self, room_id: str) -> None:
                        self._rooms.add(room_id)

                    def book(self, room_id: str, user_id: str, start_ts: float, end_ts: float) -> int:
                        if room_id not in self._rooms:
                            raise ValueError("room not found")
                        if start_ts >= end_ts:
                            raise ValueError("start_ts must be < end_ts")
                        for b in self._bookings.values():
                            if b["room_id"] == room_id and not b["cancelled"]:
                                if start_ts < b["end_ts"] and b["start_ts"] < end_ts:
                                    raise ValueError("time overlap")
                        bid = self._next
                        self._next += 1
                        self._bookings[bid] = {"room_id": room_id, "user_id": user_id, "start_ts": start_ts, "end_ts": end_ts, "cancelled": False}
                        return bid

                    def cancel(self, booking_id: int) -> bool:
                        b = self._bookings.get(booking_id)
                        if b is None or b["cancelled"]:
                            return False
                        b["cancelled"] = True
                        return True

                    def free_slots(self, room_id: str, day_start_ts: float, day_end_ts: float) -> list[tuple[int, int]]:
                        if room_id not in self._rooms:
                            raise ValueError("room not found")
                        busy = sorted(
                            [(max(day_start_ts, b["start_ts"]), min(day_end_ts, b["end_ts"])) for b in self._bookings.values() if b["room_id"] == room_id and not b["cancelled"] and b["end_ts"] > day_start_ts and b["start_ts"] < day_end_ts],
                            key=lambda x: x[0],
                        )
                        merged: list[list[float]] = []
                        for s, e in busy:
                            if merged and s <= merged[-1][1]:
                                merged[-1][1] = max(merged[-1][1], e)
                            else:
                                merged.append([s, e])
                        free = []
                        cur = day_start_ts
                        for s, e in merged:
                            if s > cur:
                                free.append((int(cur), int(s)))
                            cur = max(cur, e)
                        if cur < day_end_ts:
                            free.append((int(cur), int(day_end_ts)))
                        return free
                '''
            ).strip(),
            "README.md": "# 会议室预约\n\n## 快速开始\nMeetingRoomService 提供预约冲突检测与空闲查询。\n",
        },
        "acceptance": [
            {"type": "entry_file", "path": "solution.py", "min_bytes": 200},
            {"type": "schema_tokens", "tokens": ["book", "cancel", "free_slots"]},
        ],
    },
    # ------------------------------------------------------------------ M08
    {
        "id": "M08",
        "title": "停车场计费引擎",
        "level": "medium",
        "kind": "module",
        "requirement": "实现车辆入场、出场登记与分时段阶梯计费（首小时/后续/封顶/跨夜优惠规则可配置）",
        "preferred_role_hints": ["python", "coding", "algorithm"],
        "contract": (
            "交付 solution.py，顶层定义类 ParkingBillingEngine，构造函数精确签名：\n"
            "ParkingBillingEngine(free_minutes: int = 15, first_hour_rate: float = 10.0, hourly_rate: float = 5.0, daily_cap: float = 50.0, night_start_hour: int = 22, night_end_hour: int = 6, night_discount: float = 1.0)\n"
            "方法签名：enter_plate(self, plate: str, ts: float) -> None、exit_plate(self, plate: str, ts: float) -> float。\n"
            "计费公式（严格按此计算，保证确定性）：\n"
            "1. 停留时长 duration_min = (ts_exit - ts_enter) / 60；若 ts_exit < ts_enter 抛 ValueError；\n"
            "2. 若 duration_min <= free_minutes，原始费用 raw = 0.0；否则首小时（前 60 分钟）收费 first_hour_rate，超出 60 分钟的部分按向上取整小时计费（math.ceil((duration_min - 60)/60) * hourly_rate），raw = first_hour_rate + extra_hours * hourly_rate；\n"
            "3. 24 小时封顶：若停留 <= 24 小时且 raw > daily_cap，则 raw = daily_cap；\n"
            "4. 夜间折扣：取入场时刻 UTC 小时 h = (int(ts_enter) // 3600) % 24，若 night_start_hour <= night_end_hour 时 h 落在 [night_start_hour, night_end_hour)，或跨午夜（night_start_hour > night_end_hour）时 h >= night_start_hour 或 h < night_end_hour，则最终费用 = round(raw * night_discount, 2)；否则为 round(raw, 2)；\n"
            "5. 规则：未入场或已出场的车牌调用 exit_plate 抛 ValueError；重复入场（未出场）抛 ValueError；成功出场后清除在场记录。"
        ),
        "test_code": dedent(
            '''
            import pytest
            from solution import ParkingBillingEngine

            BASE = 1735689600  # 2025-01-01 00:00:00 UTC


            def test_free_period_and_tiered_rates():
                e = ParkingBillingEngine(free_minutes=15, first_hour_rate=10.0, hourly_rate=5.0, daily_cap=50.0)
                e.enter_plate("A", BASE + 13 * 3600)
                assert e.exit_plate("A", BASE + 13 * 3600 + 15 * 60) == 0.0
                e.enter_plate("B", BASE + 13 * 3600)
                assert e.exit_plate("B", BASE + 13 * 3600 + 30 * 60) == 10.0
                e.enter_plate("C", BASE + 13 * 3600)
                assert e.exit_plate("C", BASE + 13 * 3600 + 90 * 60) == 15.0
                e.enter_plate("D", BASE + 13 * 3600)
                assert e.exit_plate("D", BASE + 13 * 3600 + 61 * 60) == 15.0


            def test_daily_cap():
                e = ParkingBillingEngine(free_minutes=0, first_hour_rate=20.0, hourly_rate=10.0, daily_cap=45.0)
                e.enter_plate("CAP", BASE + 3600 * 5)
                assert e.exit_plate("CAP", BASE + 3600 * 10) == 45.0


            def test_unregistered_and_repeat_exit():
                e = ParkingBillingEngine()
                with pytest.raises(ValueError):
                    e.exit_plate("NOPE", BASE + 100)
                e.enter_plate("P1", BASE)
                e.exit_plate("P1", BASE + 1200)
                with pytest.raises(ValueError):
                    e.exit_plate("P1", BASE + 1300)


            def test_night_discount_config():
                e = ParkingBillingEngine(free_minutes=0, first_hour_rate=10.0, hourly_rate=5.0, daily_cap=100.0, night_discount=0.5)
                ts_enter = BASE + 23 * 3600  # UTC hour 23, inside [22, 6)
                e.enter_plate("NIGHT", ts_enter)
                assert e.exit_plate("NIGHT", ts_enter + 30 * 60) == 5.0
            '''
        ).strip(),
        "reference": {
            "solution.py": dedent(
                '''
                import math


                class ParkingBillingEngine:
                    def __init__(self, free_minutes: int = 15, first_hour_rate: float = 10.0, hourly_rate: float = 5.0, daily_cap: float = 50.0, night_start_hour: int = 22, night_end_hour: int = 6, night_discount: float = 1.0):
                        self.free_minutes = free_minutes
                        self.first_hour_rate = float(first_hour_rate)
                        self.hourly_rate = float(hourly_rate)
                        self.daily_cap = float(daily_cap)
                        self.night_start_hour = night_start_hour
                        self.night_end_hour = night_end_hour
                        self.night_discount = float(night_discount)
                        self._active: dict[str, float] = {}

                    def enter_plate(self, plate: str, ts: float) -> None:
                        if plate in self._active:
                            raise ValueError("vehicle already inside")
                        self._active[plate] = float(ts)

                    def _is_night(self, ts: float) -> bool:
                        h = (int(ts) // 3600) % 24
                        s, e = self.night_start_hour, self.night_end_hour
                        if s <= e:
                            return s <= h < e
                        return h >= s or h < e

                    def exit_plate(self, plate: str, ts: float) -> float:
                        if plate not in self._active:
                            raise ValueError("vehicle not in parking")
                        t0 = self._active[plate]
                        if ts < t0:
                            raise ValueError("exit before enter")
                        del self._active[plate]
                        dur_min = (ts - t0) / 60.0
                        if dur_min <= self.free_minutes:
                            raw = 0.0
                        else:
                            extra_hours = max(0, math.ceil((dur_min - 60.0) / 60.0 - 1e-12))
                            raw = self.first_hour_rate + extra_hours * self.hourly_rate
                        if ts - t0 <= 24 * 3600 and raw > self.daily_cap:
                            raw = self.daily_cap
                        if self._is_night(t0):
                            raw = raw * self.night_discount
                        return round(raw, 2)
                '''
            ).strip(),
            "README.md": "# 停车场计费引擎\n\n## 快速开始\nParkingBillingEngine 提供 enter_plate/exit_plate。\n",
        },
        "acceptance": [
            {"type": "entry_file", "path": "solution.py", "min_bytes": 200},
            {"type": "schema_tokens", "tokens": ["enter_plate", "exit_plate", "daily_cap"]},
        ],
    },
    # ------------------------------------------------------------------ M09
    {
        "id": "M09",
        "title": "员工考勤统计系统",
        "level": "medium",
        "kind": "module",
        "requirement": "实现打卡记录导入、迟到/早退判定（弹性分钟阈值）、月度出勤天数与加班时长汇总",
        "preferred_role_hints": ["python", "coding", "algorithm"],
        "contract": (
            "交付 solution.py，顶层定义类 AttendanceService(work_start: str = '09:00', work_end: str = '18:00', flex_minutes: int = 15)。"
            "为消除时区歧义，本模块所有时间统一按 UTC 计算（datetime.fromtimestamp(ts, tz=timezone.utc)）。方法：\n"
            "- add_record(emp_id: str, ts: float) -> None：记录一次打卡时间戳。\n"
            "- summarize_month(emp_id: str, year_month: str) -> dict：year_month 形如 '2026-05'，返回 dict 含以下 5 个键（类型一致）：\n"
            "  `work_days` (int)、`late_count` (int)、`early_leave_count` (int)、`missing_days` (int)、`overtime_hours` (float，保留 2 位小数)。\n"
            "归属日期与判定规则：\n"
            "1. 归属上班日期：某次打卡的 UTC 小时 < 6（00:00~05:59 跨零点时段）归属前一自然日（UTC date - 1 天），其余归属当天 UTC date；只统计归属日期落在 year_month 内的记录。\n"
            "2. 同一员工同一归属日期的多次打卡按时间排序，最早为 first、最晚为 last：当天只有 1 次打卡记为缺卡 missing_days+1（不计入 work_days，不判迟到早退）；"
            "当天 >=2 次打卡计入 work_days+1。\n"
            "3. 迟到（>=2 次打卡时）：first 的 UTC 时间晚于 (work_start + flex_minutes 分钟) 则 late_count+1；等于边界不算迟到。\n"
            "4. 早退（>=2 次打卡时）：last 的 UTC 时间早于 work_end 则 early_leave_count+1。\n"
            "5. 加班时长（>=2 次打卡时）：last 距当天 work_end 的正向小时数累加（若 last 早于 work_end 则为 0），最终累加后 round(..., 2)。"
        ),
        "test_code": dedent(
            '''
            from datetime import datetime, timezone
            from solution import AttendanceService


            def ts(y, m, d, h, mi=0):
                return datetime(y, m, d, h, mi, tzinfo=timezone.utc).timestamp()


            def test_normal_and_late_and_early():
                s = AttendanceService("09:00", "18:00", 15)
                # 正常日：08:50, 18:00
                s.add_record("E1", ts(2026, 5, 4, 8, 50))
                s.add_record("E1", ts(2026, 5, 4, 18, 0))
                # 迟到日：09:16 (>09:15 弹性)，18:30 (加班 0.5h)
                s.add_record("E1", ts(2026, 5, 5, 9, 16))
                s.add_record("E1", ts(2026, 5, 5, 18, 30))
                # 早退日：09:15 (边界等于弹性不算迟到)，17:00 (早退)
                s.add_record("E1", ts(2026, 5, 6, 9, 15))
                s.add_record("E1", ts(2026, 5, 6, 17, 0))
                r = s.summarize_month("E1", "2026-05")
                assert r["work_days"] == 3
                assert r["late_count"] == 1
                assert r["early_leave_count"] == 1
                assert r["missing_days"] == 0
                assert r["overtime_hours"] == 0.5


            def test_cross_midnight_belongs_previous_day_and_missing():
                s = AttendanceService("09:00", "18:00", 15)
                # 5月6日 01:30 打卡归属 5月5日（与 5月5日 09:00 拼成 2 次打卡）
                s.add_record("E2", ts(2026, 5, 6, 1, 30))
                s.add_record("E2", ts(2026, 5, 5, 9, 0))
                # 5月7日 只有 1 次打卡 -> 缺卡 missing_days=1，work_days 不变
                s.add_record("E2", ts(2026, 5, 7, 9, 5))
                r = s.summarize_month("E2", "2026-05")
                assert r["work_days"] == 1
                assert r["missing_days"] == 1
                # 5月5日归属组中 first 为 09:00（不迟到），last 为次日 01:30（加班 7.5 小时 -> 判断 >= 7）
                assert r["late_count"] == 0


            def test_month_isolation():
                s = AttendanceService()
                s.add_record("X", ts(2026, 4, 30, 9, 0))
                s.add_record("X", ts(2026, 4, 30, 18, 0))
                assert s.summarize_month("X", "2026-05")["work_days"] == 0
                assert s.summarize_month("X", "2026-04")["work_days"] == 1
            '''
        ).strip(),
        "reference": {
            "solution.py": dedent(
                '''
                from collections import defaultdict
                from datetime import datetime, timedelta, timezone


                def _hm(s: str) -> int:
                    h, m = s.split(":")
                    return int(h) * 60 + int(m)


                class AttendanceService:
                    def __init__(self, work_start: str = "09:00", work_end: str = "18:00", flex_minutes: int = 15):
                        self.start_min = _hm(work_start)
                        self.end_min = _hm(work_end)
                        self.flex = int(flex_minutes)
                        self._records: dict[str, list[float]] = defaultdict(list)

                    def add_record(self, emp_id: str, ts: float) -> None:
                        self._records[emp_id].append(float(ts))

                    def summarize_month(self, emp_id: str, year_month: str) -> dict:
                        groups: dict = defaultdict(list)
                        for t in self._records.get(emp_id, []):
                            dt = datetime.fromtimestamp(t, tz=timezone.utc)
                            d = dt.date()
                            if dt.hour < 6:
                                d = d - timedelta(days=1)
                            groups[d].append(t)
                        work_days = late = early = missing = 0
                        overtime = 0.0
                        for d, ts_list in groups.items():
                            if d.strftime("%Y-%m") != year_month:
                                continue
                            ts_sorted = sorted(ts_list)
                            if len(ts_sorted) < 2:
                                missing += 1
                                continue
                            work_days += 1
                            first, last = ts_sorted[0], ts_sorted[-1]
                            fdt = datetime.fromtimestamp(first, tz=timezone.utc)
                            ldt = datetime.fromtimestamp(last, tz=timezone.utc)
                            fmin = fdt.hour * 60 + fdt.minute
                            lmin = ldt.hour * 60 + ldt.minute
                            if fmin > self.start_min + self.flex:
                                late += 1
                            if lmin < self.end_min:
                                early += 1
                            wh, wm = divmod(self.end_min, 60)
                            work_end_ts = datetime(d.year, d.month, d.day, wh, wm, tzinfo=timezone.utc).timestamp()
                            overtime += max(0.0, (last - work_end_ts) / 3600.0)
                        return {
                            "work_days": work_days,
                            "late_count": late,
                            "early_leave_count": early,
                            "missing_days": missing,
                            "overtime_hours": round(overtime, 2),
                        }
                '''
            ).strip(),
            "README.md": "# 员工考勤\n\n## 快速开始\nAttendanceService 提供打卡与月度汇总。\n",
        },
        "acceptance": [
            {"type": "entry_file", "path": "solution.py", "min_bytes": 250},
            {"type": "schema_tokens", "tokens": ["add_record", "summarize_month", "overtime_hours"]},
        ],
    },
    # ------------------------------------------------------------------ M10
    {
        "id": "M10",
        "title": "银行账户转账事务",
        "level": "medium",
        "kind": "module",
        "requirement": "实现开户、存款、取款与双账户转账接口，转账需满足事务原子性（一方失败另一方回滚）且记录流水",
        "preferred_role_hints": ["python", "database", "coding"],
        "contract": (
            "交付 solution.py，顶层定义类 BankService(db_path: str = ':memory:')（标准库 sqlite3，使用 BEGIN IMMEDIATE 事务保证原子性，"
            "check_same_thread=False 配合锁）。方法签名与规则：\n"
            "- open_account(name: str, initial_balance: float = 0.0) -> int：开户返回整数 account_id，initial_balance < 0 抛 ValueError。\n"
            "- get_balance(account_id: int) -> float：返回当前余额，账户不存在抛 ValueError。\n"
            "- deposit(account_id: int, amount: float) -> float：存入正数金额返回最新余额；amount <= 0 或账户不存在抛 ValueError 且余额不变。\n"
            "- withdraw(account_id: int, amount: float) -> float：取出正数金额返回最新余额；余额不足、amount <= 0 或账户不存在抛 ValueError 且余额不变。\n"
            "- transfer(from_id: int, to_id: int, amount: float) -> int：从 from_id 转 amount 到 to_id，成功在一个数据库事务内同时完成扣款、入账与流水写入，返回整数流水 tx_id。"
            "若 from_id==to_id、amount<=0、账户不存在或余额不足：必须整体回滚（两账户余额均不变、流水表不新增任何记录）并抛 ValueError。\n"
            "- query_transactions(account_id: int) -> list[dict]：返回与该账户相关（转出或转入）的流水列表（每条含 id/from_id/to_id/amount），只含已提交成功的流水。"
        ),
        "test_code": dedent(
            '''
            import pytest
            from solution import BankService


            def test_deposit_withdraw_and_transfer():
                b = BankService(":memory:")
                a = b.open_account("A", 100.0)
                c = b.open_account("B", 50.0)
                assert b.deposit(a, 20.0) == 120.0
                assert b.withdraw(a, 30.0) == 90.0
                tx = b.transfer(a, c, 40.0)
                assert isinstance(tx, int)
                assert b.get_balance(a) == 50.0 and b.get_balance(c) == 90.0
                rows = b.query_transactions(a)
                assert any(r["amount"] == 40.0 or abs(r["amount"] - 40.0) < 1e-6 for r in rows)


            def test_insufficient_transfer_full_rollback_no_partial_log():
                b = BankService(":memory:")
                a = b.open_account("A", 100.0)
                c = b.open_account("B", 10.0)
                tx_before = len(b.query_transactions(a))
                for bad_from, bad_to, amt in [(a, c, 500.0), (a, c, 0), (c, a, -10), (999999, a, 10), (a, a, 20)]:
                    with pytest.raises(ValueError):
                        b.transfer(bad_from, bad_to, amt)
                    assert b.get_balance(a) == 100.0
                    assert b.get_balance(c) == 10.0
                    assert len(b.query_transactions(a)) == tx_before
                    assert len(b.query_transactions(c)) == 0


            def test_concurrent_transfers_non_negative():
                from concurrent.futures import ThreadPoolExecutor
                b = BankService(":memory:")
                a = b.open_account("A", 100.0)
                c = b.open_account("B", 100.0)

                def go(i):
                    try:
                        if i % 2 == 0:
                            b.transfer(a, c, 15.0)
                        else:
                            b.transfer(c, a, 15.0)
                    except ValueError:
                        pass

                with ThreadPoolExecutor(max_workers=8) as ex:
                    list(ex.map(go, range(80)))
                assert b.get_balance(a) >= 0 and b.get_balance(c) >= 0
                assert abs((b.get_balance(a) + b.get_balance(c)) - 200.0) < 1e-6
            '''
        ).strip(),
        "reference": {
            "solution.py": dedent(
                '''
                import sqlite3
                import threading


                class BankService:
                    def __init__(self, db_path: str = ":memory:"):
                        self._lock = threading.Lock()
                        self._conn = sqlite3.connect(db_path, check_same_thread=False)
                        self._conn.row_factory = sqlite3.Row
                        with self._lock, self._conn:
                            self._conn.execute("CREATE TABLE IF NOT EXISTS accounts (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, balance REAL)")
                            self._conn.execute("CREATE TABLE IF NOT EXISTS transactions (id INTEGER PRIMARY KEY AUTOINCREMENT, from_id INTEGER, to_id INTEGER, amount REAL)")

                    def open_account(self, name: str, initial_balance: float = 0.0) -> int:
                        if initial_balance < 0:
                            raise ValueError("negative initial balance")
                        with self._lock, self._conn:
                            cur = self._conn.execute("INSERT INTO accounts (name, balance) VALUES (?, ?)", (name, float(initial_balance)))
                            return int(cur.lastrowid)

                    def get_balance(self, account_id: int) -> float:
                        with self._lock:
                            r = self._conn.execute("SELECT balance FROM accounts WHERE id = ?", (account_id,)).fetchone()
                        if r is None:
                            raise ValueError("account not found")
                        return float(r["balance"])

                    def _change(self, account_id: int, delta: float) -> float:
                        with self._lock:
                            try:
                                self._conn.execute("BEGIN IMMEDIATE")
                                r = self._conn.execute("SELECT balance FROM accounts WHERE id = ?", (account_id,)).fetchone()
                                if r is None or r["balance"] + delta < -1e-9:
                                    raise ValueError("insufficient or missing account")
                                nb = round(r["balance"] + delta, 2)
                                self._conn.execute("UPDATE accounts SET balance = ? WHERE id = ?", (nb, account_id))
                                self._conn.commit()
                                return nb
                            except Exception:
                                self._conn.rollback()
                                raise

                    def deposit(self, account_id: int, amount: float) -> float:
                        if amount <= 0:
                            raise ValueError("deposit amount must be positive")
                        return self._change(account_id, float(amount))

                    def withdraw(self, account_id: int, amount: float) -> float:
                        if amount <= 0:
                            raise ValueError("withdraw amount must be positive")
                        return self._change(account_id, -float(amount))

                    def transfer(self, from_id: int, to_id: int, amount: float) -> int:
                        if from_id == to_id or amount <= 0:
                            raise ValueError("invalid transfer parameters")
                        with self._lock:
                            try:
                                self._conn.execute("BEGIN IMMEDIATE")
                                src = self._conn.execute("SELECT balance FROM accounts WHERE id = ?", (from_id,)).fetchone()
                                dst = self._conn.execute("SELECT balance FROM accounts WHERE id = ?", (to_id,)).fetchone()
                                if src is None or dst is None or src["balance"] < amount:
                                    raise ValueError("account missing or insufficient balance")
                                self._conn.execute("UPDATE accounts SET balance = ROUND(balance - ?, 2) WHERE id = ?", (amount, from_id))
                                self._conn.execute("UPDATE accounts SET balance = ROUND(balance + ?, 2) WHERE id = ?", (amount, to_id))
                                cur = self._conn.execute("INSERT INTO transactions (from_id, to_id, amount) VALUES (?, ?, ?)", (from_id, to_id, float(amount)))
                                self._conn.commit()
                                return int(cur.lastrowid)
                            except Exception:
                                self._conn.rollback()
                                raise

                    def query_transactions(self, account_id: int) -> list[dict]:
                        with self._lock:
                            rows = self._conn.execute("SELECT id, from_id, to_id, amount FROM transactions WHERE from_id = ? OR to_id = ? ORDER BY id", (account_id, account_id)).fetchall()
                        return [dict(r) for r in rows]
                '''
            ).strip(),
            "README.md": "# 银行转账事务\n\n## 快速开始\nBankService 提供开户、存取款与原子转账。\n",
        },
        "acceptance": [
            {"type": "entry_file", "path": "solution.py", "min_bytes": 250},
            {"type": "schema_tokens", "name": "账户与流水表定义及事务关键字", "tokens": ["accounts", "transactions", "transfer", "balance"]},
        ],
    },
]
