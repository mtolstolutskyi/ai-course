import datetime
import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path

DEMO_SUBJECTS = [
    ("ai", "Розробка застосунків зі ШІ"), ("db", "Бази даних"), ("net", "Комп'ютерні мережі"),
    ("os", "Операційні системи"), ("web", "Веб-технології"), ("iot", "Технології IoT"),
    ("nm", "Чисельні методи"), ("course", "Курсовий проєкт"),
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS subjects (
    owner TEXT NOT NULL, id TEXT NOT NULL, name TEXT NOT NULL, PRIMARY KEY (owner, id));
CREATE TABLE IF NOT EXISTS analyses (
    id TEXT PRIMARY KEY, owner TEXT NOT NULL, request_id TEXT, subject TEXT NOT NULL, posted TEXT NOT NULL,
    text TEXT NOT NULL, status TEXT NOT NULL, stage TEXT, origin TEXT, result TEXT, error TEXT,
    idem_key TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS analyses_idem ON analyses(owner, idem_key) WHERE idem_key IS NOT NULL;
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY, owner TEXT NOT NULL, subject TEXT NOT NULL, title TEXT NOT NULL,
    work_numbers TEXT NOT NULL, deadline_date TEXT, deliverables TEXT NOT NULL, requirements TEXT NOT NULL,
    deadline_quote TEXT, analysis_id TEXT NOT NULL, card INTEGER NOT NULL, edited INTEGER NOT NULL,
    original TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0, idem_key TEXT NOT NULL,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS tasks_idem ON tasks(owner, idem_key);
CREATE INDEX IF NOT EXISTS tasks_owner ON tasks(owner, done, deadline_date);
CREATE TABLE IF NOT EXISTS vectors (
    task_id TEXT PRIMARY KEY, owner TEXT NOT NULL, model TEXT NOT NULL, text_hash TEXT NOT NULL,
    vector TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS llm_cache (
    key TEXT PRIMARY KEY, owner TEXT NOT NULL, model TEXT NOT NULL, value TEXT NOT NULL, created REAL NOT NULL);
"""

JSON_FIELDS = {"result", "error", "work_numbers", "deliverables", "requirements", "original"}


def now() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


class Storage:
    def __init__(self, path: Path) -> None:
        self.path = path
        if str(path) != ":memory:":
            path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._db.executescript(SCHEMA)
            self._db.commit()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def ping(self) -> bool:
        try:
            with self._lock:
                self._db.execute("SELECT 1").fetchone()
            return True
        except sqlite3.Error:
            return False

    def _row(self, row: sqlite3.Row | None) -> dict | None:
        if row is None:
            return None
        data = dict(row)
        for key in JSON_FIELDS & data.keys():
            if data[key] is not None:
                data[key] = json.loads(data[key])
        return data

    def _exec(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            cursor = self._db.execute(sql, params)
            self._db.commit()
            return cursor

    def seed_subjects(self, owners: list[str]) -> int:
        added = 0
        with self._lock:
            for owner in owners:
                for sid, name in DEMO_SUBJECTS:
                    cur = self._db.execute("INSERT OR IGNORE INTO subjects VALUES (?, ?, ?)", (owner, sid, name))
                    added += cur.rowcount
            self._db.commit()
        return added

    def subjects(self, owner: str) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT id, name FROM subjects WHERE owner = ? ORDER BY name", (owner,)).fetchall()
        return [dict(r) for r in rows]

    def create_analysis(self, owner: str, request_id: str, subject: str, posted: str, text: str,
                        idem_key: str | None) -> tuple[dict, bool]:
        with self._lock:
            if idem_key:
                existing = self._db.execute("SELECT * FROM analyses WHERE owner = ? AND idem_key = ?",
                                            (owner, idem_key)).fetchone()
                if existing:
                    return self._row(existing), False
            stamp = now()
            aid = new_id("an")
            self._db.execute(
                "INSERT INTO analyses (id, owner, request_id, subject, posted, text, status, idem_key, created_at,"
                " updated_at) VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?)",
                (aid, owner, request_id, subject, posted, text, idem_key, stamp, stamp))
            self._db.commit()
            return self.get_analysis(owner, aid), True

    def get_analysis(self, owner: str, analysis_id: str) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM analyses WHERE id = ? AND owner = ?", (analysis_id, owner)).fetchone()
        return self._row(row)

    def list_analyses(self, owner: str, limit: int = 20) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM analyses WHERE owner = ? ORDER BY created_at DESC, rowid DESC"
                                    " LIMIT ?", (owner, limit)).fetchall()
        return [self._row(r) for r in rows]

    def update_analysis(self, analysis_id: str, **fields) -> None:
        if not fields:
            return
        for key in JSON_FIELDS & fields.keys():
            if fields[key] is not None:
                fields[key] = json.dumps(fields[key], ensure_ascii=False, default=str)
        fields["updated_at"] = now()
        assignments = ", ".join(f"{k} = ?" for k in fields)
        self._exec(f"UPDATE analyses SET {assignments} WHERE id = ?", (*fields.values(), analysis_id))

    def interrupt_unfinished(self, error: dict) -> int:
        with self._lock:
            rows = self._db.execute("SELECT id, request_id FROM analyses WHERE status IN ('queued', 'running')"
                                    ).fetchall()
            for row in rows:
                body = json.dumps({**error, "request_id": row["request_id"]}, ensure_ascii=False)
                self._db.execute("UPDATE analyses SET status = 'failed', stage = NULL, error = ?, updated_at = ?"
                                 " WHERE id = ?", (body, now(), row["id"]))
            self._db.commit()
        return len(rows)

    def task_by_idem(self, owner: str, idem_key: str) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM tasks WHERE owner = ? AND idem_key = ?", (owner, idem_key)).fetchone()
        return self._row(row)

    def get_task(self, owner: str, task_id: str) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM tasks WHERE id = ? AND owner = ?", (task_id, owner)).fetchone()
        return self._row(row)

    def list_tasks(self, owner: str, subject: str | None = None) -> list[dict]:
        sql = "SELECT * FROM tasks WHERE owner = ?"
        params: tuple = (owner,)
        if subject:
            sql += " AND subject = ?"
            params += (subject,)
        sql += " ORDER BY done, deadline_date IS NULL, deadline_date, created_at"
        with self._lock:
            rows = self._db.execute(sql, params).fetchall()
        return [self._row(r) for r in rows]

    def save_task(self, owner: str, task: dict, idem_key: str, replace_id: str | None) -> tuple[dict, bool]:
        columns = ("subject", "title", "work_numbers", "deadline_date", "deliverables", "requirements",
                   "deadline_quote", "analysis_id", "card", "edited", "original")
        values = [json.dumps(task[c], ensure_ascii=False, default=str) if c in JSON_FIELDS else task[c]
                  for c in columns]
        with self._lock:
            existing = self._db.execute("SELECT * FROM tasks WHERE owner = ? AND idem_key = ?",
                                        (owner, idem_key)).fetchone()
            if existing:
                return self._row(existing), False
            stamp = now()
            if replace_id:
                assignments = ", ".join(f"{c} = ?" for c in columns)
                self._db.execute(f"UPDATE tasks SET {assignments}, idem_key = ?, updated_at = ? WHERE id = ? AND owner = ?",
                                 (*values, idem_key, stamp, replace_id, owner))
                tid = replace_id
            else:
                tid = new_id("t")
                self._db.execute(f"INSERT INTO tasks (id, owner, {', '.join(columns)}, idem_key, created_at, updated_at)"
                                 f" VALUES (?, ?, {', '.join('?' * len(columns))}, ?, ?, ?)",
                                 (tid, owner, *values, idem_key, stamp, stamp))
            self._db.commit()
        return self.get_task(owner, tid), True

    def set_done(self, owner: str, task_id: str, done: bool) -> dict | None:
        self._exec("UPDATE tasks SET done = ?, updated_at = ? WHERE id = ? AND owner = ?",
                   (int(done), now(), task_id, owner))
        return self.get_task(owner, task_id)

    def tasks_with_vectors(self, owner: str, model: str) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT t.*, v.vector AS vector, v.text_hash AS text_hash FROM tasks t LEFT JOIN vectors v"
                " ON v.task_id = t.id AND v.model = ? WHERE t.owner = ? AND t.done = 0", (model, owner)).fetchall()
        result = []
        for row in rows:
            data = self._row(row)
            data["vector"] = json.loads(data["vector"]) if data.get("vector") else None
            result.append(data)
        return result

    def save_vector(self, owner: str, task_id: str, model: str, text_hash: str, vector: list[float]) -> None:
        self._exec("INSERT OR REPLACE INTO vectors VALUES (?, ?, ?, ?, ?, ?)",
                   (task_id, owner, model, text_hash, json.dumps(vector), now()))

    def count_vectors(self) -> int:
        with self._lock:
            return self._db.execute("SELECT COUNT(*) FROM vectors").fetchone()[0]

    def cache_get(self, key: str, ttl_s: float) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT value, created FROM llm_cache WHERE key = ?", (key,)).fetchone()
        if row is None:
            return None
        if time.time() - row["created"] > ttl_s:
            self._exec("DELETE FROM llm_cache WHERE key = ?", (key,))
            return None
        return json.loads(row["value"])

    def cache_put(self, key: str, owner: str, model: str, value: dict) -> None:
        self._exec("INSERT OR REPLACE INTO llm_cache VALUES (?, ?, ?, ?, ?)",
                   (key, owner, model, json.dumps(value, ensure_ascii=False), time.time()))

    def cache_clear(self, owner: str | None = None) -> int:
        if owner is None:
            return self._exec("DELETE FROM llm_cache").rowcount
        return self._exec("DELETE FROM llm_cache WHERE owner = ?", (owner,)).rowcount

    def cache_count(self) -> int:
        with self._lock:
            return self._db.execute("SELECT COUNT(*) FROM llm_cache").fetchone()[0]
