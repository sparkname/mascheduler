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
