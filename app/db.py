import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime

from app.platform import fs


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def encode(value):
    return json.dumps(value, ensure_ascii=False, default=str)


@contextmanager
def connect(db):
    con = sqlite3.connect(db, timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    try:
        with con:
            yield con
    finally:
        con.close()


def initialize(db):
    fs.assert_safe(db)
    fs.mkdir(db.parent, parents=True, exist_ok=True)
    for filename in (db, db.with_name(db.name + "-wal"), db.with_name(db.name + "-shm")):
        fs.assert_safe(filename)
        if filename.exists() and (not filename.is_file() or filename.stat().st_nlink != 1):
            raise ValueError("数据库路径必须为独立的常规文件")
    with connect(db) as c:
        c.execute("PRAGMA journal_mode=WAL")
        version = c.execute("PRAGMA user_version").fetchone()[0]
        if version > 2:
            raise RuntimeError("数据库版本过新")
        c.executescript("""
        CREATE TABLE IF NOT EXISTS projects(
          id INTEGER PRIMARY KEY, name TEXT NOT NULL, path TEXT UNIQUE NOT NULL, root_group TEXT NOT NULL,
          parent_project_id INTEGER REFERENCES projects(id), project_type TEXT, has_git INT, is_nested_git INT,
          git_branch TEXT, git_remote_url TEXT, github_repo_full_name TEXT, github_visibility TEXT DEFAULT 'none',
          git_dirty_count INT, git_untracked_count INT, git_ahead INT, git_behind INT,
          last_commit_at TEXT, last_modified_at TEXT, total_bytes INT, git_dir_bytes INT, cleanable_bytes INT,
          source_est_bytes INT, large_file_count INT, over_github_limit_count INT, secret_risk_count INT,
          lifecycle_status TEXT DEFAULT 'active', last_backup_at TEXT, last_backup_path TEXT,
          last_backup_status TEXT, last_scanned_at TEXT, details_json TEXT DEFAULT '{}', present INT DEFAULT 1);
        CREATE TABLE IF NOT EXISTS project_cleanable_items(
          id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INT REFERENCES projects(id), rel_path TEXT,
          category TEXT, bytes INT, risk_level TEXT, description TEXT, UNIQUE(project_id,rel_path));
        CREATE TABLE IF NOT EXISTS recommendations(
          id INTEGER PRIMARY KEY, project_id INT REFERENCES projects(id), rule_code TEXT, severity TEXT,
          category TEXT, title TEXT, reason TEXT, est_reclaim_bytes INT DEFAULT 0, action_type TEXT,
          action_payload_json TEXT DEFAULT '{}', status TEXT DEFAULT 'open', UNIQUE(project_id,rule_code));
        CREATE TABLE IF NOT EXISTS backup_records(
          id INTEGER PRIMARY KEY, project_id INT REFERENCES projects(id), mode TEXT, source_path TEXT,
          dest_path TEXT UNIQUE, volume_name TEXT, volume_uuid TEXT, item_count INT, total_bytes INT,
          manifest_path TEXT, verified INT, created_at TEXT);
        CREATE TABLE IF NOT EXISTS jobs(
          id INTEGER PRIMARY KEY, job_type TEXT, target_project_id INT REFERENCES projects(id), dry_run INT,
          status TEXT, params_json TEXT, result_json TEXT, log_text TEXT DEFAULT '', started_at TEXT, finished_at TEXT);
        CREATE TABLE IF NOT EXISTS toolchain_snapshots(
          id INTEGER PRIMARY KEY, captured_at TEXT, ssd_total_bytes INT, ssd_used_bytes INT, ssd_free_bytes INT,
          vm_swap_bytes INT, external_mounted INT, external_free_bytes INT, toolchains_json TEXT);
        CREATE TABLE IF NOT EXISTS github_checks(
          project_id INTEGER PRIMARY KEY REFERENCES projects(id), result_json TEXT);
        CREATE TABLE IF NOT EXISTS backup_seals(
          backup_id INTEGER PRIMARY KEY REFERENCES backup_records(id), inode INTEGER, sha256 TEXT);
        """)
        if version < 2:
            c.execute("PRAGMA user_version=2")
    if not fs.WIN and db.stat().st_mode & 0o077:
        db.chmod(0o600)
