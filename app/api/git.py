import json
from functools import partial
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

from app.api.actions import Confirm, guarded
from app.db import connect
from app.engines.github_sync import check_all, connection, execute_github, plan_github
from app.engines.local_git import execute_git, plan_git

router = APIRouter(prefix="/api")


class Local(Confirm):
    message: str = Field(default="", max_length=2000)
    author_name: str = Field(default="", max_length=100)
    author_email: str = Field(default="", max_length=254)


class Remote(Confirm):
    repo_name: str = Field(default="", max_length=140)


@router.post("/projects/{pid}/git/{operation}")
def local(
    request: Request, pid: int, operation: Literal["ignore", "init", "commit"], params: Local = Local()
):
    kind = "git/" + operation
    return guarded(
        request, pid, kind, params, partial(plan_git, kind=kind), partial(execute_git, kind=kind)
    )


@router.post("/projects/{pid}/github/{operation}")
def github(
    request: Request, pid: int, operation: Literal["publish", "link", "push"], params: Remote = Remote()
):
    kind = "github/" + operation
    return guarded(
        request, pid, kind, params, partial(plan_github, kind=kind), partial(execute_github, kind=kind)
    )


@router.post("/github/test")
def test_connection(request: Request):
    state = request.app.state
    state.github = {"connected": False, "login": None, "remaining": None}
    try:
        state.github = connection()
    except (OSError, ValueError) as e:
        raise HTTPException(409, str(e) if isinstance(e, ValueError) else "无法读取凭据") from e
    return state.github


@router.post("/github/check")
def check(request: Request):
    state = request.app.state
    return {"job_id": state.runner.submit("github/check", None, {}, lambda log: check_all(state, log))}


@router.get("/github/status")
def status(request: Request):
    with connect(request.app.state.cfg.db) as c:
        return [
            json.loads(row[0])
            for row in c.execute("""SELECT g.result_json FROM github_checks g
            JOIN projects p ON p.id=g.project_id WHERE p.present=1
            AND p.github_repo_full_name=json_extract(g.result_json,'$.repo')
            AND json_extract(p.details_json,'$.git_head') IS json_extract(g.result_json,'$.head')""")
        ]
