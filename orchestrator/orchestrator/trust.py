"""Folder trust for Codex and Antigravity, which ask per folder (Claude inherits trust from a parent folder).

Saving an entry here is exactly what their own "Trust this folder" prompt saves. The orchestrator asks
you once in its own pane instead of each agent pane asking separately.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

CODEX_CONFIG = Path.home() / ".codex" / "config.toml"
AGY_SETTINGS = Path.home() / ".gemini" / "antigravity-cli" / "settings.json"
NAMES = {"codex": "Codex", "agy": "Antigravity"}


def _codex_trusted(folder: str, config: Path) -> bool:
    text = config.read_text() if config.exists() else ""
    for m in re.finditer(r'^\[projects\."([^"]+)"\]\s*\n\s*trust_level\s*=\s*"trusted"', text, re.MULTILINE):
        if m.group(1).lower() == folder.lower():  # macOS paths are case-insensitive
            return True
    return False


def _agy_trusted(folder: str, settings: Path) -> bool:
    # Exact match: Antigravity itself compares case-sensitively (a saved ".../Github/x" doesn't cover ".../GitHub/x")
    data = json.loads(settings.read_text()) if settings.exists() else {}
    return folder in data.get("trustedWorkspaces", [])


def untrusted(clis: set[str], folder: Path, codex_config: Path = CODEX_CONFIG, agy_settings: Path = AGY_SETTINGS) -> list[str]:
    f = str(folder)
    out = []
    if "codex" in clis and not _codex_trusted(f, codex_config):
        out.append("codex")
    if "agy" in clis and not _agy_trusted(f, agy_settings):
        out.append("agy")
    return out


def trust(clis: list[str], folder: Path, codex_config: Path = CODEX_CONFIG, agy_settings: Path = AGY_SETTINGS) -> None:
    f = str(folder)
    if "codex" in clis:
        with codex_config.open("a") as fh:
            fh.write(f'\n[projects."{f}"]\ntrust_level = "trusted"\n')
    if "agy" in clis:
        data = json.loads(agy_settings.read_text()) if agy_settings.exists() else {}
        data.setdefault("trustedWorkspaces", []).append(f)
        agy_settings.parent.mkdir(parents=True, exist_ok=True)
        agy_settings.write_text(json.dumps(data, indent=2) + "\n")
