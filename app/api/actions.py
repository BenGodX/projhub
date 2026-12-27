"""Bind each one-time approval to the request, project and current file inventory."""

import asyncio
import hashlib
import json
import secrets
import time
from threading import Lock
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from app.api.monitor import job
from app.db import connect, encode, now
from app.engines import cleaner
from app.store import project, scan

router = APIRouter(prefix="/api")


class Confirm(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    dry_run: bool = True
    confirmation: str = Field(default="", max_length=128)


class Clean(Confirm):
    item_ids: list[int] = Field(min_length=1, max_length=5000)


class Backup(Confirm):
    mode: Literal["snapshot_backup", "mirror_backup", "cold_archive", "artifacts_only"] = (
        "snapshot_backup"
    )


class Release(Confirm):
    backup_id: int = Field(gt=0)


def signature(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).digest()


class Approvals:
    def __init__(self):
        self.lock = Lock()
        self.tickets = {}

    def issue(self, binding, plan):
        token = secrets.token_urlsafe()
        with self.lock:
            self.tickets = {k: v for k, v in self.tickets.items() if v[0] > time.monotonic()}
            if len(self.tickets) >= 256:
                self.tickets.pop(next(iter(self.tickets)))
            self.tickets[token] = (time.monotonic() + 600, binding, signature(plan))
        return token

    def consume(self, token, binding):
        with self.lock:
            old = self.tickets.pop(token, None)
        if not old or old[0] < time.monotonic() or old[1] != binding:
            raise HTTPException(409, "预览已失效或参数不符，请重新预览")
        return old[2]


def guarded(request, pid, kind, params, plan_fn, execute_fn):
    s = request.app.state
    cfg = s.cfg
    inputs = params.model_dump(exclude={"dry_run", "confirmation"})
    binding = signature((pid, kind, inputs))
    audit = {
        k: v
        for k, v in inputs.items()
        if k not in ("message", "email", "author_email", "author_name", "repo_name")
    }

    def prepare():
        with connect(cfg.db) as c:
            p = project(c, pid)
        cleaner.checked_project(cfg, p)
        return p, plan_fn(cfg, p, **inputs)

    if params.dry_run:
        started = now()
        try:
            with s.runner.lock_for(pid):
                p, plan = prepare()
            token = s.approvals.issue(binding, plan)
            status = "succeeded"
            summary = dict(bytes=plan["bytes"], file_count=len(plan["files"]))
            message = f"预览 {summary['file_count']} 个文件，{summary['bytes']} 字节"
        except (ValueError, RuntimeError, OSError, KeyError) as exc:
            message = str(exc) if isinstance(exc, ValueError) else "无法核对项目和文件状态，请重新扫描"
            summary = {}
            status = "failed"
        with connect(cfg.db) as c:
            if c.execute("SELECT 1 FROM projects WHERE id=?", (pid,)).fetchone():
                c.execute(
                    """INSERT INTO jobs(job_type,target_project_id,dry_run,params_json,status,started_at,finished_at,log_text,result_json)
                VALUES(?,?,1,?,?,?,?,?,?)""",
                    (kind, pid, encode(audit), status, started, now(), message, encode(summary)),
                )
        if status == "failed":
            raise HTTPException(409, message)
        return {**plan, "confirmation": token}
    expected = s.approvals.consume(params.confirmation, binding)

    def execute(log):
        log("核对预览与当前文件状态")
        p, plan = prepare()
        if signature(plan) != expected:
            raise ValueError("文件或仓库在预览后发生变化，操作已停止，请重新预览")
        try:
            return execute_fn(cfg, p, plan, log, **inputs)
        finally:
            # A failed push may still have created an origin. Refresh even on partial failures.
            if kind != "archive/release":
                try:
                    scan(cfg, pid, log)
                except Exception:
                    log("刷新项目失败，请重新扫描")

    return {"job_id": s.runner.submit(kind, pid, audit, execute)}


@router.post("/projects/{pid}/clean")
def clean(request: Request, pid: int, params: Clean):
    return guarded(
        request,
        pid,
        "clean",
        params,
        lambda cfg, p, item_ids: cleaner.plan_clean(cfg, p, item_ids),
        lambda cfg, p, plan, log, item_ids: cleaner.execute_clean(cfg, p, plan, log),
    )


@router.post("/projects/{pid}/backup")
def backup(request: Request, pid: int, params: Backup = Backup()):
    from app.engines.backup_archive import execute_backup, plan_backup

    return guarded(
        request,
        pid,
        "backup",
        params,
        plan_backup,
        lambda cfg, p, plan, log, mode: execute_backup(cfg, p, mode, plan, log),
    )


@router.post("/projects/{pid}/archive/release")
def release(request: Request, pid: int, params: Release):
    return guarded(
        request,
        pid,
        "archive/release",
        params,
        cleaner.plan_release,
        lambda cfg, p, plan, log, backup_id: cleaner.execute_release(cfg, p, plan, log),
    )


@router.get("/jobs/{jid}/stream")
async def stream(request: Request, jid: int):
    row = await asyncio.to_thread(job, request, jid)

    async def events(current):
        previous = None
        while not await request.is_disconnected():
            if previous != current:
                yield "data: " + encode(current) + "\n\n"
                previous = current
            if current["status"] not in ("queued", "running"):
                break
            await asyncio.sleep(0.5)
            current = await asyncio.to_thread(job, request, jid)

    return StreamingResponse(
        events(row), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
    )
