"""Credential checks without retaining matched contents."""

import re
from pathlib import Path

_STRONG = re.compile(
    r"(?:\.env(?:\..*)?|id_(?:rsa|dsa|ed25519|ecdsa).*|.*\.(?:pem|key|p12|pfx|keystore|jks)|credentials\.json|service-account.*\.json)",
    re.IGNORECASE,
)
_EXAMPLES = {".env.example", ".env.sample", ".env.template"}
_CONFIG = re.compile(
    r".*(?:secret|credential|token).*\.(?:json|ya?ml|toml|ini|conf|txt|env|properties|xml)",
    re.IGNORECASE,
)
_BARE = re.compile(
    r"(?:(?:access|api|auth|refresh|github)[_-])?(?:tokens?|secrets?|credentials?)", re.IGNORECASE
)
_TOKEN = re.compile(
    rb"(?:\b(?:gh[pousr]_[a-zA-Z0-9]{30,}|github_pat_[a-zA-Z0-9_]{40,}|AKIA[A-Z0-9]{16})\b|"
    rb"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----)"
)
ASSIGNMENT = re.compile(
    rb"""(?i)\b(?:password|passwd|access[_-]?token|api[_-]?key|client[_-]?secret)["']?\s*[:=]\s*["']?[a-zA-Z0-9_./+~-]{8,}(?![a-zA-Z0-9_./+~(\-])"""
)


def sensitive_name(path: str, ignore_paths=(), root=None) -> bool:
    """Only soft configuration matches can be excepted. The caller always scans contents."""
    entry = Path(str(path).replace("\\", "/"))
    name = entry.name
    if name.lower() in _EXAMPLES:
        return False
    if _STRONG.fullmatch(name):
        return True
    if not (_CONFIG.fullmatch(name) or _BARE.fullmatch(name)):
        return False
    for raw in ignore_paths:
        rule = Path(str(raw).replace("\\", "/"))
        if ".." in rule.parts:
            continue
        if rule == entry or (root is not None and Path(root) / rule == Path(root) / entry):
            return False
    return True


def suspected_token(data: bytes) -> bool:
    return bool(_TOKEN.search(data) or ASSIGNMENT.search(data))
