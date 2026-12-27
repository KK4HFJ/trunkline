"""Port and token for AI access: ~/.trunkline/ai.json, readable only by you."""
import json
import os
import secrets
import sys
from pathlib import Path

from . import core

PORT = 47321


def load():
    try:
        return json.loads((core.APP_DIR / "ai.json").read_text("utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def save(**change):
    cfg = {"port": PORT, "token": secrets.token_urlsafe(32), "on": False, **load(), **change}
    core.APP_DIR.mkdir(mode=0o700, exist_ok=True)
    tmp = core.APP_DIR / f"ai.{secrets.token_hex(4)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(cfg, f)
    os.replace(tmp, core.APP_DIR / "ai.json")
    return cfg


def helper():
    """The command that starts the helper, from this same install. Always a full path: it goes into other
    programs' settings. (On Windows, shutil.which looks in the current folder first and answers '.\\trunkline-mcp.EXE'.)"""
    here = Path(sys.executable).absolute().parent
    for name in ("trunkline-mcp.exe", "trunkline-mcp"):
        if (here / name).is_file():
            return [str(here / name)]
    return [sys.executable, "-m", "trunkline.aibridge"]
