"""Crash-safe replacement of small local state files."""
import hashlib
import json
import os
from pathlib import Path
import tempfile


def atomic_json(path, value):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as f:
        try:
            json.dump(value, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


def local(root, name):
    if not isinstance(name, str) or not name.strip() or Path(name).is_absolute():
        raise ValueError(f"expected a relative filename: {name!r}")
    path = (root / name).resolve()
    if not path.is_relative_to(root) or path == root or path.is_relative_to(root / ".orchestrate"):
        raise ValueError(f"invalid project artifact: {name}")
    return path


def fingerprints(root, names):
    result = {}
    for name in names:
        path = local(root, name)
        if not path.is_file() or not path.stat().st_size:
            raise ValueError(f"missing or empty artifact: {name}")
        with path.open("rb") as stream:
            result[name] = hashlib.file_digest(stream, "sha256").hexdigest()
    return result
