import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from app.config import BASE
from app.db import connect, encode, now
from app.engines.advisor import project_rules, tool_rules
from app.scanners.toolchain import disk_status, inspect_tools


def save_rules(c, pid, rules):
    c.execute("UPDATE recommendations SET status='done' WHERE project_id IS ? AND status='open'", (pid,))
    for rule in rules:
        prev = c.execute(
            "SELECT id FROM recommendations WHERE project_id IS ? AND rule_code=?",
            (pid, rule["rule_code"]),
        ).fetchone()
        if prev:
            c.execute(
                """UPDATE recommendations SET severity=:severity,category=:category,title=:title,
            reason=:reason,est_reclaim_bytes=:est_reclaim_bytes,action_type=:action_type,
            status=CASE WHEN status='dismissed' THEN 'dismissed' ELSE 'open' END WHERE id=:id""",
                dict(**rule, id=prev[0]),
            )
        else:
            c.execute(
                """INSERT INTO recommendations(project_id,rule_code,severity,category,title,reason,est_reclaim_bytes,action_type)
            VALUES(:pid,:rule_code,:severity,:category,:title,:reason,:est_reclaim_bytes,:action_type)""",
                dict(**rule, pid=pid),
            )


def persist(cfg, projects, tools, disk, single=None):
    stamp = now()
    with connect(cfg.db) as c:
        cols = {r[1] for r in c.execute("PRAGMA table_info(projects)")} - {
            "id",
            "parent_project_id",
            "github_visibility",
            "last_backup_at",
            "last_backup_path",
            "last_backup_status",
        }
        if not single:
            c.execute("UPDATE projects SET present=0")
        for p in sorted(projects, key=lambda p: len(p["path"])):
            old = c.execute("SELECT * FROM projects WHERE path=?", (p["path"],)).fetchone()
            data = {k: v for k, v in p.items() if k in cols}
            parent = c.execute(
                "SELECT id FROM projects WHERE path=?", (p.get("parent_path"),)
            ).fetchone()
            details = {k: v for k, v in p.items() if k not in cols and k != "cleanable_items"}
            data.update(
                parent_project_id=parent[0] if parent else None,
                present=1,
                last_scanned_at=stamp,
                details_json=encode(details),
            )
            modified = p.get("last_modified_at")
            idle = (
                modified
                and (datetime.now(UTC) - datetime.fromisoformat(modified).astimezone(UTC)).days
                > cfg.thresholds["idle_days"]
            )
            status = old["lifecycle_status"] if old else None
            data["lifecycle_status"] = status if status == "ignored" else ("idle" if idle else "active")
            if old and p.get("github_repo_full_name") != old["github_repo_full_name"]:
                data["github_visibility"] = "none"
            if old:
                pid = old["id"]
                c.execute(
                    "UPDATE projects SET " + ",".join(f"{k}=?" for k in data) + " WHERE id=?",
                    (*data.values(), pid),
                )
            else:
                pid = c.execute(
                    f"INSERT INTO projects ({','.join(data)}) VALUES ({','.join('?' for _ in data)})",
                    tuple(data.values()),
                ).lastrowid
            c.execute("DELETE FROM project_cleanable_items WHERE project_id=?", (pid,))
            c.executemany(
                """INSERT INTO project_cleanable_items(project_id,rel_path,category,bytes,risk_level,description)
            VALUES(:pid,:rel_path,:category,:bytes,:risk_level,:description)""",
                [dict(item, pid=pid) for item in p["cleanable_items"]],
            )
            rules = project_rules({**(dict(old) if old else {}), **p}, cfg.thresholds, cfg.archive_label)
            if p["path"] == str(BASE):
                rules = [rule for rule in rules if rule["action_type"] == "review"]
            save_rules(c, pid, rules)
        if tools is not None:
            save_rules(c, None, tool_rules(tools, cfg.thresholds))
            c.execute(
                """INSERT INTO toolchain_snapshots(captured_at,ssd_total_bytes,ssd_used_bytes,ssd_free_bytes,vm_swap_bytes,external_mounted,external_free_bytes,toolchains_json)
            VALUES(:captured_at,:ssd_total_bytes,:ssd_used_bytes,:ssd_free_bytes,:vm_swap_bytes,:external_mounted,:external_free_bytes,:tools)""",
                dict(**disk, captured_at=stamp, tools=encode(tools)),
            )
        c.execute(
            "DELETE FROM toolchain_snapshots WHERE id<=(SELECT MAX(id)-720 FROM toolchain_snapshots)"
        )
    return dict(
        projects=len(projects), git_count=sum(int(p["has_git"]) for p in projects), last_scan=stamp
    )


def scan(cfg, pid=None, log=lambda msg: None):
    from app.scanners.discovery import scan_projects

    log("读取项目和 Git 状态")
    with ThreadPoolExecutor(max_workers=2) as pool:
        tools = pool.submit(inspect_tools, cfg) if not pid else None
        disk = pool.submit(disk_status, cfg)
        if pid:
            with connect(cfg.db) as c:
                p = project(c, pid)
            from dataclasses import replace
            from pathlib import Path

            path = Path(p["path"])
            if not path.is_relative_to(cfg.roots[p["root_group"]]) or path.resolve() != path:
                raise ValueError("项目路径异常")
            rows = [
                i
                for i in scan_projects(replace(cfg, roots={p["root_group"]: path}))
                if i["path"] == str(path)
            ]
            if not rows:
                raise ValueError("未识别到原项目，请全量扫描")
            rows[0].update(parent_path=p.get("parent_path"), is_nested_git=p["is_nested_git"])
        else:
            rows = scan_projects(cfg)
        log(f"已识别 {len(rows)} 个项目，生成建议")
        return persist(cfg, rows, tools.result() if tools else None, disk.result(), pid)


def records(c, sql, params=()):
    return [dict(row) for row in c.execute(sql, params)]


def recommendations(c, status="open", pid=None):
    return records(
        c,
        """SELECT r.*,p.name FROM recommendations r LEFT JOIN projects p ON r.project_id=p.id
        WHERE r.status=? AND (r.project_id IS NULL OR p.present=1) AND (? IS NULL OR r.project_id=?)
        ORDER BY CASE severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END,est_reclaim_bytes DESC,r.id""",
        (status, pid, pid),
    )


def project(c, pid):
    item = c.execute("SELECT * FROM projects WHERE id=? AND present=1", (pid,)).fetchone()
    if not item:
        raise ValueError("项目不存在，请重新扫描")
    data = dict(item)
    data.update(json.loads(data.pop("details_json")))
    data.update(
        cleanable_items=records(
            c, "SELECT * FROM project_cleanable_items WHERE project_id=? ORDER BY bytes DESC", (pid,)
        ),
        recommendations=recommendations(c, pid=pid),
        backups=records(c, "SELECT * FROM backup_records WHERE project_id=? ORDER BY id DESC", (pid,)),
    )
    return data
