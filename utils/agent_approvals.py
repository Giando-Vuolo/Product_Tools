"""Local, single-use queue for agent requests requiring human approval."""
import json
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path


TTL_SECONDS = 30 * 60
MAX_PAYLOAD_BYTES = 10 * 1024 * 1024


@contextmanager
def _connect():
    path = Path(os.getenv("AGENT_APPROVAL_DB", "data/agent_approvals.sqlite3")).absolute()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        db.execute("""CREATE TABLE IF NOT EXISTS approvals (
            id TEXT PRIMARY KEY, action TEXT NOT NULL, payload TEXT NOT NULL,
            status TEXT NOT NULL, created_at REAL NOT NULL, expires_at REAL NOT NULL,
            result TEXT, error TEXT
        )""")
        db.commit()
        with db:
            yield db
    finally:
        db.close()


def _expire(db):
    db.execute("UPDATE approvals SET status = 'expired', payload = '' WHERE status = 'pending' AND expires_at <= ?",
               (time.time(),))


def submit(action, payload):
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    if len(encoded.encode("utf-8")) > MAX_PAYLOAD_BYTES:
        raise ValueError("Approval request exceeds the 10 MiB limit.")
    now = time.time()
    request_id = uuid.uuid4().hex
    with _connect() as db:
        _expire(db)
        db.execute("INSERT INTO approvals (id, action, payload, status, created_at, expires_at) "
                   "VALUES (?, ?, ?, 'pending', ?, ?)", (request_id, action, encoded, now, now + TTL_SECONDS))
    return get(request_id)


def get(request_id):
    with _connect() as db:
        _expire(db)
        row = db.execute("SELECT id, action, status, created_at, expires_at, result, error "
                         "FROM approvals WHERE id = ?", (request_id,)).fetchone()
    if not row:
        return None
    result = dict(row)
    result["result"] = json.loads(result["result"]) if result["result"] else None
    return result


def pending():
    with _connect() as db:
        _expire(db)
        rows = db.execute("SELECT id, action, payload, created_at, expires_at FROM approvals "
                          "WHERE status = 'pending' ORDER BY created_at").fetchall()
    return [{**dict(row), "payload": json.loads(row["payload"])} for row in rows]


def reject(request_id):
    with _connect() as db:
        _expire(db)
        cursor = db.execute("UPDATE approvals SET status = 'rejected', payload = '' "
                            "WHERE id = ? AND status = 'pending'", (request_id,))
        return cursor.rowcount == 1


def claim(request_id):
    with _connect() as db:
        _expire(db)
        cursor = db.execute("UPDATE approvals SET status = 'executing' WHERE id = ? AND status = 'pending'",
                            (request_id,))
        if cursor.rowcount != 1:
            return None
        row = db.execute("SELECT action, payload FROM approvals WHERE id = ?", (request_id,)).fetchone()
    return row["action"], json.loads(row["payload"])


def finish(request_id, result=None, error=None):
    with _connect() as db:
        cursor = db.execute("UPDATE approvals SET status = ?, result = ?, error = ?, payload = '' "
                            "WHERE id = ? AND status = 'executing'",
                            ("failed" if error else "completed",
                             json.dumps(result, ensure_ascii=False) if result is not None else None,
                             error, request_id))
        if cursor.rowcount != 1:
            raise RuntimeError("Approval request is not executing.")
