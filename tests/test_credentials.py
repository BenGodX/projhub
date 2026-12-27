import os

import pytest
from keyring.errors import NoKeyringError

from app.platform import credentials as cred


def test_keyring_first(tmp_path, monkeypatch):
    def fetch(service, account):
        assert (service, account) == ("projhub-github-pat", "github")
        return "  native-test-value "

    monkeypatch.setattr(cred.keyring, "get_password", fetch)
    (tmp_path / ".env").write_text("GITHUB_TOKEN=unused")
    assert cred.read_token(tmp_path) == "native-test-value"


def test_env_fallback(tmp_path, monkeypatch):
    def fail(*_):
        raise NoKeyringError()

    monkeypatch.setattr(cred.keyring, "get_password", fail)
    env = tmp_path / ".env"
    env.write_bytes(b"GITHUB_TOKEN=sample-only")
    if os.name != "nt":
        env.chmod(0o644)
        assert cred.read_env(tmp_path) == {}
        with pytest.raises(ValueError, match="0600"):
            cred.read_token(tmp_path)
        env.chmod(0o600)
        assert cred.read_token(tmp_path) == "sample-only"
    else:
        with pytest.warns(UserWarning, match="Windows"):
            assert cred.read_token(tmp_path) == "sample-only"
    with pytest.warns(UserWarning, match="Windows"):
        assert cred.read_env(tmp_path, windows=True)["GITHUB_TOKEN"] == "sample-only"


def test_reject_link_and_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(cred.keyring, "get_password", lambda *_: None)
    with pytest.raises(ValueError, match="系统凭据"):
        cred.read_token(tmp_path)
    env = tmp_path / ".env"
    env.mkdir()
    with pytest.raises(ValueError, match="常规文件"):
        cred.read_env(tmp_path, windows=True, strict=True)
    env.rmdir()
    env.write_bytes(b"test")
    monkeypatch.setattr(cred.fs, "is_link", lambda path: True)
    with pytest.raises(ValueError, match="常规文件"):
        cred.read_env(tmp_path, windows=True, strict=True)
