import re
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app.config import load_settings
from app.main import create_app


@pytest.fixture
def config(tmp_path):
    root = tmp_path / "work"
    project = root / "sample"
    project.mkdir(parents=True)
    (project / "pyproject.toml").touch()
    (project / "build").mkdir()
    (project / "build/demo.bin").write_bytes(b"1234")
    return replace(
        load_settings(tmp_path),
        uuid="ABCD1234",
        needs_setup=False,
        db=tmp_path / "data/test.db",
        roots={"test": root},
        toolchains={},
        mount=tmp_path / "detached",
    )


@pytest.fixture
def client(config, monkeypatch):
    monkeypatch.setattr("app.store.inspect_tools", lambda cfg: [])
    with TestClient(create_app(config), base_url="http://127.0.0.1:8788") as cl:
        html = cl.get("/").text
        token = re.search(r'name="projhub-token" content="([^"]+)"', html)[1]
        cl.headers.update({"Origin": "http://127.0.0.1:8788", "X-ProjHub-Token": token})
        yield cl
