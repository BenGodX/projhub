from concurrent.futures import ThreadPoolExecutor
from threading import RLock

from app.db import connect, encode, now


class Runner:
    def __init__(self, cfg):
        self.db = cfg.db
        # One writer also serializes parent/child projects. Preview locks prevent
        # observing a half-finished operation on the same project.
        self.locks = [RLock() for _ in range(64)]
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="projhub")
        with connect(self.db) as c:
            c.execute(
                """UPDATE jobs SET status='cancelled',finished_at=?,log_text=log_text||'服务重启，任务已中断'
                         WHERE status IN ('queued','running')""",
                (now(),),
            )

    def lock_for(self, pid):
        return self.locks[(pid or 0) % len(self.locks)]

    def submit(self, kind, pid, params, fn):
        with connect(self.db) as c:
            jid = c.execute(
                """INSERT INTO jobs(job_type,target_project_id,dry_run,params_json,status,started_at)
                VALUES(?,?,?,?,?,?)""",
                (kind, pid, 0, encode(params), "queued", now()),
            ).lastrowid
        self.pool.submit(self.run, jid, pid, fn)
        return jid

    def run(self, jid, pid, fn):
        def log(message):
            with connect(self.db) as c:
                c.execute(
                    "UPDATE jobs SET log_text=substr(log_text||?,-64000) WHERE id=?",
                    (f"[{now()}] {message}\n", jid),
                )

        with connect(self.db) as c:
            c.execute("UPDATE jobs SET status='running',started_at=? WHERE id=?", (now(), jid))
        try:
            with self.lock_for(pid):
                data = fn(log)
            status = "succeeded"
            log("任务完成")
        except Exception as exc:
            status = "failed"
            data = {"error": str(exc) if isinstance(exc, ValueError) else type(exc).__name__}
            log("失败 · " + data["error"])
        with connect(self.db) as c:
            c.execute(
                "UPDATE jobs SET status=?,finished_at=?,result_json=? WHERE id=?",
                (status, now(), encode(data), jid),
            )

    def close(self):
        self.pool.shutdown(wait=True)
