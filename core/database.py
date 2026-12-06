import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "core.db"


def get_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


def init_db():
    from core.auth import hash_password

    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = get_db()
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
    CREATE TABLE IF NOT EXISTS logs (
      id INTEGER PRIMARY KEY AUTOINCREMENT, module TEXT, action TEXT, status TEXT,
      output TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS users (
      id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL,
      password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'user',
      theme TEXT NOT NULL DEFAULT 'dark', lang TEXT NOT NULL DEFAULT 'bs',
      allowed_modules TEXT NOT NULL DEFAULT '["ai_agent"]',
      must_change_password INTEGER NOT NULL DEFAULT 1,
      created_at DATETIME DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS sessions (
      token TEXT PRIMARY KEY, user_id INTEGER NOT NULL, expires_at DATETIME NOT NULL,
      FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
    );
    """)

    try:
        conn.execute(
            "ALTER TABLE users ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0"
        )
    except Exception:
        pass

    for statement in (
        "ALTER TABLE logs ADD COLUMN username TEXT DEFAULT 'system'",
        "ALTER TABLE logs ADD COLUMN device TEXT DEFAULT 'local'",
    ):
        try:
            conn.execute(statement)
        except Exception:
            pass

    conn.executescript("""
    CREATE TABLE IF NOT EXISTS vault_sources (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      name TEXT NOT NULL,
      path TEXT UNIQUE NOT NULL,
      access_mode TEXT NOT NULL DEFAULT 'all',
      allowed_users TEXT NOT NULL DEFAULT '[]',
      created_at DATETIME DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS vault_files (
      path TEXT PRIMARY KEY,
      source_id INTEGER NOT NULL,
      mtime REAL,
      ext TEXT
    );
    CREATE TABLE IF NOT EXISTS vault_trash (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      source_id INTEGER NOT NULL,
      item_type TEXT NOT NULL CHECK(item_type IN ('file', 'folder')),
      name TEXT NOT NULL,
      original_rel_path TEXT NOT NULL,
      trash_rel_path TEXT NOT NULL,
      deleted_by TEXT NOT NULL,
      deleted_at DATETIME DEFAULT CURRENT_TIMESTAMP,
      expires_at DATETIME NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_vault_trash_source_expiry ON vault_trash(source_id, expires_at);
    CREATE VIRTUAL TABLE IF NOT EXISTS vault_fts
      USING fts5(path UNINDEXED, source_id UNINDEXED, title, content);
    """)

    vault_file_columns = {row["name"] for row in conn.execute("PRAGMA table_info(vault_files)").fetchall()}
    if "transcript_segments" not in vault_file_columns:
        conn.execute("ALTER TABLE vault_files ADD COLUMN transcript_segments TEXT")

    vault_root = Path(__file__).resolve().parent.parent / "data" / "storage" / "vault"
    vault_root.mkdir(parents=True, exist_ok=True)
    if conn.execute("SELECT COUNT(*) FROM vault_sources").fetchone()[0] == 0:
        conn.execute(
            """INSERT INTO vault_sources (name,path,access_mode,allowed_users)
               VALUES (?,?,?,?)""",
            ("Glavni Vault", str(vault_root), "all", "[]"),
        )

    if conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
        conn.execute(
            """INSERT INTO users
               (username,password_hash,role,theme,lang,allowed_modules,must_change_password)
               VALUES (?,?,?,?,?,?,?)""",
            ("admin", hash_password("admin123"), "admin", "dark", "bs", "[]", 1),
        )
    conn.commit()
    conn.close()
