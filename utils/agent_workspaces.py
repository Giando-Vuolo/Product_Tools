"""Persistent, versioned workspaces for local API clients."""
import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path


MAX_WORKSPACE_BYTES = 10 * 1024 * 1024


class WorkspaceTooLarge(ValueError):
    pass


class WorkspaceConflict(Exception):
    pass


@contextmanager
def _connect():
    path = Path(os.getenv("AGENT_WORKSPACE_DB", "data/agent_workspaces.sqlite3")).absolute()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        db.execute("""CREATE TABLE IF NOT EXISTS workspaces (
            id TEXT PRIMARY KEY, revision INTEGER NOT NULL, document TEXT NOT NULL
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS quarterly_progress_workspaces (
            id TEXT PRIMARY KEY, revision INTEGER NOT NULL, document TEXT NOT NULL
        )""")
        db.commit()
        with db:
            yield db
    finally:
        db.close()


def _encode(document):
    data = json.dumps(document, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    if len(data.encode("utf-8")) > MAX_WORKSPACE_BYTES:
        raise WorkspaceTooLarge("Workspace exceeds the 10 MiB limit.")
    return data


def _record(row):
    return {"id": row["id"], "revision": row["revision"], "document": json.loads(row["document"])}


def _table(kind):
    if kind == "sprint_review":
        return "workspaces"
    if kind == "quarterly_progress":
        return "quarterly_progress_workspaces"
    raise ValueError("Unknown workspace kind.")


def create(document, kind="sprint_review"):
    encoded = _encode(document)
    workspace_id = uuid.uuid4().hex
    table = _table(kind)
    with _connect() as db:
        db.execute(f"INSERT INTO {table} VALUES (?, 1, ?)", (workspace_id, encoded))
    return {"id": workspace_id, "revision": 1, "document": document}


def get(workspace_id, kind="sprint_review"):
    table = _table(kind)
    with _connect() as db:
        row = db.execute(f"SELECT id, revision, document FROM {table} WHERE id = ?", (workspace_id,)).fetchone()
    return _record(row) if row else None


def update(workspace_id, revision, document, kind="sprint_review"):
    encoded = _encode(document)
    table = _table(kind)
    with _connect() as db:
        cursor = db.execute(f"UPDATE {table} SET document = ?, revision = revision + 1 "
                            "WHERE id = ? AND revision = ?", (encoded, workspace_id, revision))
        if cursor.rowcount:
            return {"id": workspace_id, "revision": revision + 1, "document": document}
        if db.execute(f"SELECT 1 FROM {table} WHERE id = ?", (workspace_id,)).fetchone():
            raise WorkspaceConflict()
    return None


def delete(workspace_id, revision, kind="sprint_review"):
    table = _table(kind)
    with _connect() as db:
        cursor = db.execute(f"DELETE FROM {table} WHERE id = ? AND revision = ?", (workspace_id, revision))
        if cursor.rowcount:
            return True
        if db.execute(f"SELECT 1 FROM {table} WHERE id = ?", (workspace_id,)).fetchone():
            raise WorkspaceConflict()
    return False
