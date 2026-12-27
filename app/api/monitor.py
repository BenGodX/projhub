import json
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from app.config import BASE
from app.db import connect
from app.engines.trash import batches
from app.scanners.toolchain import disk_status
from app.store import project, recommendations, records, scan

router = APIRouter(prefix="/api")


JOB_SELECT = """SELECT j.*,p.name AS project_name FROM jobs AS j
                LEFT JOIN projects AS p ON p.id=j.target_project_id"""


def classified(c, cfg, status="open"):
    rows = recommendations(c, status)
    for row in rows:
        row["priority"] = row["severity"] in {"critical", "high"} or (
            (row["est_reclaim_bytes"] or 0) >= cfg.thresholds["clean_mb"] * 1024**2
        )
        if row["rule_code"] == "BACKUP_TO_EXTERNAL_ONLY":
            row["title"] = f"备份至 {cfg.archive_label}"
    return rows


class ScanParams(BaseModel):
    project_id: int | None = None


@router.get("/overview")
def overview(request: Request):
    s = request.app.state
    with connect(s.cfg.db) as c:
        kpi = dict(
            c.execute(
                """SELECT count(*) projects,coalesce(sum(has_git),0) git_count,
          coalesce(sum(CASE WHEN path=? THEN 0 ELSE cleanable_bytes END),0) cleanable_bytes
          FROM projects WHERE present=1""",
                (str(BASE),),
            ).fetchone()
        )
        recs = classified(c, s.cfg)
        urgent = {r["project_id"] for r in recs if r["priority"] and r["project_id"]}
        all_suggestions = {r["project_id"] for r in recs if r["project_id"]}
        kpi.update(alerts=len(urgent), improvements=len(all_suggestions - urgent))
        trash = batches(s.cfg)
        stamp = c.execute("SELECT max(captured_at) FROM toolchain_snapshots").fetchone()[0]
        errors = [f"目录不可用 {p}" for p in s.cfg.roots.values() if not p.is_dir()]
        failed = c.execute(
            "SELECT status,log_text FROM jobs WHERE job_type='scan' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if failed and failed["status"] == "failed":
            errors.append(failed["log_text"][-300:])
        return dict(
            disk=disk_status(s.cfg),
            kpi=kpi,
            recommendations=recs,
            archive_label=s.cfg.archive_label,
            archive_configured=s.cfg.mount is not None,
            needs_setup=s.cfg.needs_setup,
            clean_threshold=s.cfg.thresholds["clean_mb"] * 1024**2,
            trash_bytes=sum(x["bytes"] for x in trash),
            trash_count=len(trash),
            last_scan=stamp,
            errors=errors,
            github=s.github,
        )


@router.get("/projects")
def projects(
    request: Request,
    root_group: str | None = None,
    has_git: bool | None = None,
    has_remote: bool | None = None,
    dirty: bool | None = None,
    min_cleanable: int = Query(0, ge=0),
    sort: Literal[
        "total_bytes", "cleanable_bytes", "name", "last_modified_at", "source_est_bytes"
    ] = "total_bytes",
    order: Literal["asc", "desc"] = "desc",
):
    filters = ["present=1", "cleanable_bytes>=?"]
    params = [min_cleanable]
    for cond, val in (
        ("root_group", root_group),
        ("has_git", has_git),
        ("(git_remote_url IS NOT NULL)", has_remote),
        ("(git_dirty_count+git_untracked_count>0)", dirty),
    ):
        if val is not None:
            filters.append(cond + "=?")
            params.append(val)
    with connect(request.app.state.cfg.db) as c:
        data = records(
            c,
            "SELECT * FROM projects WHERE " + " AND ".join(filters) + f" ORDER BY {sort} {order},id",
            params,
        )
        urgent = {r["project_id"] for r in classified(c, request.app.state.cfg) if r["priority"]}
        for row in data:
            row["priority"] = row["id"] in urgent
            extra = json.loads(row.pop("details_json"))
            path = Path(row["path"])
            row["protected"] = BASE.is_relative_to(path) or path.is_relative_to(BASE)
            row["artifact_bytes"] = extra.get("artifact_bytes", 0)
            row["errors"] = extra.get("errors", [])
        return data


@router.get("/projects/{pid}")
def detail(request: Request, pid: int):
    with connect(request.app.state.cfg.db) as c:
        try:
            row = project(c, pid)
            path = Path(row["path"])
            return dict(
                **row,
                is_scan_root=path in request.app.state.cfg.roots.values(),
                protected=BASE.is_relative_to(path) or path.is_relative_to(BASE),
            )
        except ValueError as e:
            raise HTTPException(404, str(e)) from e


@router.get("/recommendations")
def recs(request: Request, status: Literal["open", "dismissed", "done"] = "open"):
    with connect(request.app.state.cfg.db) as c:
        return classified(c, request.app.state.cfg, status)


@router.post("/recommendations/{rid}/dismiss")
def dismiss(request: Request, rid: int):
    with connect(request.app.state.cfg.db) as c:
        result = c.execute(
            """UPDATE recommendations SET status=CASE status WHEN 'open' THEN 'dismissed' ELSE 'open' END
                    WHERE id=? AND status!='done' RETURNING status""",
            (rid,),
        ).fetchone()
        if not result:
            raise HTTPException(404, "建议已失效")
        return dict(result)


@router.get("/toolchains")
def toolchains(request: Request):
    with connect(request.app.state.cfg.db) as c:
        row = c.execute(
            "SELECT toolchains_json FROM toolchain_snapshots ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return json.loads(row[0]) if row else []


@router.get("/toolchains/history")
def history(request: Request):
    with connect(request.app.state.cfg.db) as c:
        return records(
            c,
            """SELECT captured_at,ssd_total_bytes,ssd_free_bytes,ssd_used_bytes,vm_swap_bytes,external_mounted,external_free_bytes
                FROM toolchain_snapshots ORDER BY id DESC LIMIT 90""",
        )[::-1]


@router.get("/backups")
def backups(request: Request):
    with connect(request.app.state.cfg.db) as c:
        return records(c, "SELECT * FROM backup_records ORDER BY id DESC")


@router.get("/jobs")
def jobs(request: Request, limit: int = Query(100, ge=1, le=500), before: int | None = None):
    with connect(request.app.state.cfg.db) as c:
        return records(
            c,
            JOB_SELECT + " WHERE (? IS NULL OR j.id<?) ORDER BY j.id DESC LIMIT ?",
            (before, before, limit),
        )


@router.get("/jobs/{jid}")
def job(request: Request, jid: int):
    with connect(request.app.state.cfg.db) as c:
        row = c.execute(JOB_SELECT + " WHERE j.id=?", (jid,)).fetchone()
        if not row:
            raise HTTPException(404, "找不到任务")
        return dict(row)


@router.post("/scan")
def start_scan(request: Request, params: ScanParams = ScanParams()):
    s = request.app.state
    if s.cfg.needs_setup:
        raise HTTPException(409, "请先运行 projhub init")
    if params.project_id is not None:
        detail(request, params.project_id)
    return {
        "job_id": s.runner.submit(
            "scan", params.project_id, {}, lambda log: scan(s.cfg, params.project_id, log)
        )
    }
