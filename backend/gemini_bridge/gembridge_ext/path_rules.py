"""Shared path-filtering baselines: ignored directories and sensitive credential patterns."""
from __future__ import annotations

from fnmatch import fnmatch

IGNORED_DIRS: frozenset[str] = frozenset({
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".env",
    "dist",
    "build",
    "out",
    ".next",
    ".nuxt",
    ".cache",
    "target",
    ".idea",
    ".vscode",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "coverage",
    ".tox",
    "eggs",
})

REPO_MAP_EXTRA_SKIP_DIRS: frozenset[str] = frozenset({
    "env",
    "vendor",
    "third_party",
    "Pods",
    "pods",
    "reference_projects",
})

SENSITIVE_CREDENTIAL_GLOBS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "credentials.json",
    "secret.json",
    "secrets.json",
    "secret.yaml",
    "secrets.yaml",
    "secret.yml",
    "secrets.yml",
    "secret.toml",
    "secrets.toml",
    "secret.txt",
    "secrets.txt",
    ".npmrc",
    ".pypirc",
    "*.pem",
    "*.key",
    "id_rsa*",
    "id_dsa*",
    "id_ecdsa*",
    "id_ed25519*",
)


def is_sensitive_credential_name(name: str) -> bool:
    """Return True if a filename matches any known credential/secret glob."""
    lowered = str(name or "").strip().casefold()
    if not lowered:
        return False
    return any(fnmatch(lowered, pattern) for pattern in SENSITIVE_CREDENTIAL_GLOBS)
