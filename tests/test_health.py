from dataclasses import replace

from fastapi.testclient import TestClient

from app.config import load_settings
from app.main import create_app


def test_health(tmp_path):
    cfg = replace(load_settings(), db=tmp_path / "data/test.db", roots={}, toolchains={})
    with TestClient(create_app(cfg), base_url="http://127.0.0.1:8788") as client:
        assert client.get("/api/health").json() == {"status": "ok", "database": "wal"}


def test_unconfigured_home(tmp_path):
    cfg = load_settings(tmp_path)
    with TestClient(create_app(cfg, scheduled=True), base_url=f"http://127.0.0.1:{cfg.port}") as client:
        assert client.get("/api/health").json()["status"] == "ok"
        overview = client.get("/api/overview").json()
        assert overview["needs_setup"] and not overview["archive_configured"]
        assert overview["archive_label"] == "外置归档盘"
        assert client.get("/api/jobs").json() == []
        assert client.get("/api/trash").json() == []
        assert not (tmp_path / "config.yaml").exists()
