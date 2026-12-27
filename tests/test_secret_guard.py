import pytest

from app.scanners.secret_guard import sensitive_name, suspected_token


@pytest.mark.parametrize(
    "name",
    [
        "PauseToken.cs",
        "AuthToken.ts",
        "CancellationToken.ts",
        "SecretKey.java",
        "Credentials.kt",
        "secret_guard.py",
        "docs/credentials.md",
        "Token.swift",
        "api_tokens.rs",
        ".env.template",
        ".env.example",
        ".env.sample",
    ],
)
def test_ordinary_source(name):
    assert not sensitive_name(name)


@pytest.mark.parametrize(
    "name",
    [
        ".env",
        ".env.local",
        "prod.key",
        "id_ed25519.pub",
        "id_rsa",
        "id_ecdsa.pub",
        "id_dsa",
        "private.pfx",
        "prod.p12",
        "host.pem",
        "signing.jks",
        "signing.keystore",
        "credentials.json",
        "service-account-prod.json",
    ],
)
def test_strong_names(name):
    assert sensitive_name(name)
    assert sensitive_name(name, [name])


@pytest.mark.parametrize(
    "ext", ["json", "yaml", "yml", "toml", "ini", "conf", "txt", "env", "properties", "xml"]
)
def test_ignore_exact_only(tmp_path, ext):
    name = f"settings/api_token.{ext}"
    assert sensitive_name(name)
    assert not sensitive_name(name, [name])
    assert not sensitive_name(name, [(tmp_path / name).as_posix()], tmp_path)
    assert sensitive_name(name, ["other/" + name])
    assert sensitive_name(name, ["settings/*"])


def test_source_contents():
    assert suspected_token(b"ghp_" + b"x" * 36)
    assert suspected_token(b"api_key" + b' = "fixturevalue"')
    assert not suspected_token(b"var cancellationToken = getToken();")
    assert not suspected_token(b"api_key = read_token()")
