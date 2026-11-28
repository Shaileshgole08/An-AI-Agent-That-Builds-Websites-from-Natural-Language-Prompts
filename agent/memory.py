"""
agent/memory.py — SQLite persistence for WebCraft AI
=====================================================
AGENT CONCEPT — MEMORY:
  Agents need memory to avoid repeating questions, to allow undo/redo,
  and to carry user preferences across runs.

  Tables:
    projects    — one row per project (id, goal, spec JSON, state, timestamps)
    pages       — one row per page per project (slug, title, current HTML)
    versions    — snapshots of all pages (versioned, restorable)
    runs        — one row per agent execution (project, state, iteration count)
    tool_calls  — log of every tool call per run (for trace persistence)
    preferences — user-level key-value store (colour palette, style, etc.)

  All DB operations go through module-level helpers so the controller
  never touches SQL directly.
"""

import json
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

BASE_DIR = Path(__file__).parent.parent
DB_PATH  = BASE_DIR / "webcraft.db"

# ── Schema ─────────────────────────────────────────────────────────────────
SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS projects (
    id          TEXT PRIMARY KEY,
    goal        TEXT NOT NULL,
    spec        TEXT DEFAULT '{}',          -- JSON site spec
    state       TEXT DEFAULT 'idle',        -- agent state machine label
    approved    INTEGER DEFAULT 0,          -- 1 when user clicks Approve
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS pages (
    id          TEXT PRIMARY KEY,
    project_id  TEXT NOT NULL REFERENCES projects(id),
    slug        TEXT NOT NULL,
    title       TEXT NOT NULL DEFAULT '',
    html        TEXT DEFAULT '',
    updated_at  REAL NOT NULL,
    UNIQUE(project_id, slug)
);

CREATE TABLE IF NOT EXISTS versions (
    id          TEXT PRIMARY KEY,
    project_id  TEXT NOT NULL REFERENCES projects(id),
    version_num INTEGER NOT NULL,
    note        TEXT DEFAULT '',
    snapshot    TEXT NOT NULL,              -- JSON: {slug: html, ...}
    assets_css  TEXT DEFAULT '',
    created_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    id              TEXT PRIMARY KEY,
    project_id      TEXT NOT NULL REFERENCES projects(id),
    goal            TEXT NOT NULL,
    state           TEXT DEFAULT 'idle',
    iteration       INTEGER DEFAULT 0,
    fix_cycles      INTEGER DEFAULT 0,
    tokens_used     INTEGER DEFAULT 0,
    started_at      REAL NOT NULL,
    finished_at     REAL,
    error           TEXT
);

CREATE TABLE IF NOT EXISTS tool_calls (
    id          TEXT PRIMARY KEY,
    run_id      TEXT NOT NULL REFERENCES runs(id),
    iteration   INTEGER NOT NULL,
    tool        TEXT NOT NULL,
    args        TEXT DEFAULT '{}',
    result      TEXT DEFAULT '{}',
    ok          INTEGER DEFAULT 1,
    ts          REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS preferences (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL,
    updated_at  REAL NOT NULL
);
"""

# ── Connection helper ──────────────────────────────────────────────────────
@contextmanager
def _conn():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def init_db():
    """Create all tables if they don't exist. Safe to call multiple times."""
    with _conn() as con:
        con.executescript(SCHEMA)


# ── Projects ───────────────────────────────────────────────────────────────
def create_project(goal: str) -> str:
    pid = uuid.uuid4().hex
    now = time.time()
    with _conn() as con:
        con.execute(
            "INSERT INTO projects(id,goal,spec,state,created_at,updated_at) VALUES(?,?,?,?,?,?)",
            (pid, goal, "{}", "idle", now, now)
        )
    return pid


def get_project(project_id: str) -> dict | None:
    with _conn() as con:
        row = con.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
    if row is None:
        return None
    d = dict(row)
    d["spec"] = json.loads(d["spec"] or "{}")
    return d


def update_project(project_id: str, **kwargs):
    """Update any columns of projects. Pass spec as a dict — it's auto-serialised."""
    if "spec" in kwargs and isinstance(kwargs["spec"], dict):
        kwargs["spec"] = json.dumps(kwargs["spec"])
    kwargs["updated_at"] = time.time()
    sets = ", ".join(f"{k}=?" for k in kwargs)
    vals = list(kwargs.values()) + [project_id]
    with _conn() as con:
        con.execute(f"UPDATE projects SET {sets} WHERE id=?", vals)


def approve_project(project_id: str):
    update_project(project_id, approved=1)


def list_projects() -> list[dict]:
    with _conn() as con:
        rows = con.execute("SELECT * FROM projects ORDER BY created_at DESC").fetchall()
    return [dict(r) for r in rows]


# ── Pages ──────────────────────────────────────────────────────────────────
def upsert_page(project_id: str, slug: str, title: str, html: str):
    pid = uuid.uuid4().hex
    now = time.time()
    with _conn() as con:
        con.execute("""
            INSERT INTO pages(id,project_id,slug,title,html,updated_at)
            VALUES(?,?,?,?,?,?)
            ON CONFLICT(project_id,slug) DO UPDATE SET
                title=excluded.title, html=excluded.html, updated_at=excluded.updated_at
        """, (pid, project_id, slug, title, html, now))


def get_page(project_id: str, slug: str) -> dict | None:
    with _conn() as con:
        row = con.execute(
            "SELECT * FROM pages WHERE project_id=? AND slug=?", (project_id, slug)
        ).fetchone()
    return dict(row) if row else None


def list_pages(project_id: str) -> list[dict]:
    with _conn() as con:
        rows = con.execute(
            "SELECT * FROM pages WHERE project_id=? ORDER BY updated_at", (project_id,)
        ).fetchall()
    return [dict(r) for r in rows]


# ── Versions ───────────────────────────────────────────────────────────────
def save_version(project_id: str, note: str = "") -> int:
    """Snapshot all current pages into a version. Returns the version number."""
    pages = list_pages(project_id)
    snapshot = {p["slug"]: p["html"] for p in pages}

    # Read assets.css from disk
    assets_path = BASE_DIR / "sites" / project_id / "assets.css"
    assets_css = assets_path.read_text(encoding="utf-8") if assets_path.exists() else ""

    with _conn() as con:
        row = con.execute(
            "SELECT MAX(version_num) as mx FROM versions WHERE project_id=?",
            (project_id,)
        ).fetchone()
        next_v = (row["mx"] or 0) + 1
        con.execute(
            "INSERT INTO versions(id,project_id,version_num,note,snapshot,assets_css,created_at) VALUES(?,?,?,?,?,?,?)",
            (uuid.uuid4().hex, project_id, next_v, note, json.dumps(snapshot), assets_css, time.time())
        )
    return next_v


def list_versions(project_id: str) -> list[dict]:
    with _conn() as con:
        rows = con.execute(
            "SELECT id,version_num,note,created_at FROM versions WHERE project_id=? ORDER BY version_num DESC",
            (project_id,)
        ).fetchall()
    return [dict(r) for r in rows]


def restore_version(project_id: str, version_num: int) -> bool:
    """Restore all pages to a previous snapshot."""
    with _conn() as con:
        row = con.execute(
            "SELECT * FROM versions WHERE project_id=? AND version_num=?",
            (project_id, version_num)
        ).fetchone()
    if not row:
        return False

    snapshot: dict = json.loads(row["snapshot"])
    spec = (get_project(project_id) or {}).get("spec", {})

    # Restore pages in DB
    for slug, html in snapshot.items():
        pages_spec = spec.get("pages", [])
        title = next((p["title"] for p in pages_spec if p["slug"] == slug), slug)
        upsert_page(project_id, slug, title, html)

    # Restore assets.css on disk
    build_dir = BASE_DIR / "sites" / project_id
    build_dir.mkdir(parents=True, exist_ok=True)
    (build_dir / "assets.css").write_text(row["assets_css"] or "", encoding="utf-8")

    return True


# ── Runs ───────────────────────────────────────────────────────────────────
def create_run(project_id: str, goal: str) -> str:
    rid = uuid.uuid4().hex
    with _conn() as con:
        con.execute(
            "INSERT INTO runs(id,project_id,goal,state,started_at) VALUES(?,?,?,?,?)",
            (rid, project_id, goal, "idle", time.time())
        )
    return rid


def update_run(run_id: str, **kwargs):
    kwargs["finished_at"] = kwargs.get("finished_at", None) or None
    # Only include non-None overrides
    kwargs = {k: v for k, v in kwargs.items() if v is not None or k == "error"}
    sets = ", ".join(f"{k}=?" for k in kwargs)
    vals = list(kwargs.values()) + [run_id]
    with _conn() as con:
        con.execute(f"UPDATE runs SET {sets} WHERE id=?", vals)


def get_run(run_id: str) -> dict | None:
    with _conn() as con:
        row = con.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    return dict(row) if row else None


# ── Tool calls ─────────────────────────────────────────────────────────────
def log_tool_call(run_id: str, iteration: int, tool: str,
                  args: dict, result: dict, ok: bool):
    with _conn() as con:
        con.execute(
            "INSERT INTO tool_calls(id,run_id,iteration,tool,args,result,ok,ts) VALUES(?,?,?,?,?,?,?,?)",
            (uuid.uuid4().hex, run_id, iteration, tool,
             json.dumps(args), json.dumps(result), int(ok), time.time())
        )


def get_tool_calls(run_id: str) -> list[dict]:
    with _conn() as con:
        rows = con.execute(
            "SELECT * FROM tool_calls WHERE run_id=? ORDER BY ts", (run_id,)
        ).fetchall()
    return [dict(r) for r in rows]


# ── Preferences ────────────────────────────────────────────────────────────
def set_pref(key: str, value):
    now = time.time()
    with _conn() as con:
        con.execute(
            "INSERT INTO preferences(key,value,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (key, json.dumps(value), now)
        )


def get_pref(key: str, default=None):
    with _conn() as con:
        row = con.execute("SELECT value FROM preferences WHERE key=?", (key,)).fetchone()
    if row is None:
        return default
    return json.loads(row["value"])


# ── Init on import ─────────────────────────────────────────────────────────
init_db()
