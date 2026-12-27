"""Batch previews and executions share the same one-time approval store as cleanup."""

from typing import Literal

from fastapi import APIRouter, HTTPException, Request

from app.api.actions import Confirm, signature
from app.db import connect, encode, now
from app.engines import trash
from app.store import scan

router = APIRouter(prefix="/api/trash")


@router.get("")
def list_batches(request: Request):
    return trash.batches(request.app.state.cfg)


@router.post("/{batch_id}/{action}")
def change(
    request: Request, batch_id: str, action: Literal["restore", "purge"], params: Confirm = Confirm()
):
    state = request.app.state
    cfg = state.cfg
    kind = f"trash/{action}"
    binding = signature((kind, batch_id))
    audit = dict(batch_id=batch_id)
    if not params.dry_run:
        expected = state.approvals.consume(params.confirmation, binding)
    started = now()
    pid = None
    summary = {}
    try:
        plan, _ = trash.prepare(cfg, batch_id, action)
        pid = plan["project_id"]
        if not params.dry_run and signature(plan) != expected:
            raise ValueError("批次在预览后发生变化，请重新预览")
        summary.update(bytes=plan["bytes"], file_count=len(plan["files"]))
        status = "succeeded"
        message = f"预览 {batch_id} · {summary['file_count']} 个文件，{plan['bytes']} 字节"
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        status = "failed"
        message = str(exc) if isinstance(exc, ValueError) else "无法核实回收批次"
    if params.dry_run or status == "failed":
        with connect(cfg.db) as c:
            c.execute(
                """INSERT INTO jobs(job_type,target_project_id,dry_run,params_json,status,
                         started_at,finished_at,log_text,result_json) VALUES(?,?,?,?,?,?,?,?,?)""",
                (
                    kind,
                    pid,
                    int(params.dry_run),
                    encode(audit),
                    status,
                    started,
                    now(),
                    message,
                    encode(summary),
                ),
            )
        if status == "failed":
            raise HTTPException(409, message)
        return {**plan, "confirmation": state.approvals.issue(binding, plan)}

    def execute(log):
        current, context = trash.prepare(cfg, batch_id, action)
        if signature(current) != expected:
            raise ValueError("回收内容已变化，操作已停止")
        result = trash.execute(current, context, action, log)
        if action == "restore":
            try:
                scan(cfg, None if current["archive"] else pid, log)
            except Exception:
                log("已完成还原，请手动刷新项目清单")
        return result

    return {"job_id": state.runner.submit(kind, pid, audit, execute)}
